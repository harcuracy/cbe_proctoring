from datetime import datetime
import math
import os
import threading

import cv2
import mediapipe as mp
import numpy as np

from app.schemas.api_models import effective_scoring_config
from app.core.config import FACE_CONFIG

COOLDOWN_SECONDS = FACE_CONFIG.cooldown_seconds
OBSERVATION_COOLDOWN_SECONDS = FACE_CONFIG.observation_cooldown_seconds
YAW_THRESHOLD_DEG = FACE_CONFIG.yaw_threshold_deg
PITCH_THRESHOLD_DEG = FACE_CONFIG.pitch_threshold_deg
ROLL_THRESHOLD_DEG = FACE_CONFIG.roll_threshold_deg
GAZE_MIN_RATIO = FACE_CONFIG.gaze_min_ratio
GAZE_MAX_RATIO = FACE_CONFIG.gaze_max_ratio
SUBTLE_DOWN_PITCH_DEG = FACE_CONFIG.subtle_down_pitch_deg
VERTICAL_GAZE_DOWN_RATIO = FACE_CONFIG.vertical_gaze_down_ratio
SILENT_READING_MAR_MIN = FACE_CONFIG.silent_reading_mar_min
IDENTITY_SIMILARITY_THRESHOLD = FACE_CONFIG.identity_similarity_threshold
FOREGROUND_FACE_AREA_RATIO = FACE_CONFIG.foreground_face_area_ratio

# Canonical 3D facial model points matching image coordinates (x right, y down, z away).
_MODEL_POINTS_3D = np.array(
    [
        (0.0, 0.0, 0.0),  # Nose tip (1)
        (0.0, 330.0, 65.0),  # Chin (152)
        (-225.0, -170.0, 135.0),  # Left eye outer corner (33)
        (225.0, -170.0, 135.0),  # Right eye outer corner (263)
        (-150.0, 150.0, 125.0),  # Left mouth corner (61)
        (150.0, 150.0, 125.0),  # Right mouth corner (291)
    ],
    dtype=np.float64,
)
_POSE_LANDMARK_IDS = (1, 152, 33, 263, 61, 291)
_GEOM_PAIRS = (
    (33, 133),  # Left eye width
    (362, 263),  # Right eye width
    (133, 362),  # Inner eye distance
    (159, 145),  # Left eye height
    (386, 374),  # Right eye height
    (168, 1),  # Nose bridge length
    (98, 327),  # Nostril width
    (61, 291),  # Mouth width
    (13, 14),  # Mouth opening
    (2, 0),  # Philtrum length
    (1, 152),  # Nose to chin
    (10, 152),  # Face height
    (234, 454),  # Cheek width
    (70, 159),  # Left brow to eye
    (300, 386),  # Right brow to eye
    (50, 280),  # Cheekbone width
)

# static_image_mode=True avoids cross-session temporal state leakage across HTTP uploads.
_face_mesh = mp.solutions.face_mesh.FaceMesh(
    static_image_mode=True,
    max_num_faces=4,
    refine_landmarks=True,
    min_detection_confidence=0.5,
)
_mesh_lock = threading.Lock()


def warmup() -> None:
    """Run one dummy FaceMesh pass so TFLite/XNNPACK delegates initialize before traffic."""
    dummy = np.zeros((360, 480, 3), dtype=np.uint8)
    with _mesh_lock:
        _face_mesh.process(dummy)


def _should_trigger(
    event_key: str, last_event_times: dict[str, datetime], now: datetime
) -> bool:
    """Bound repeated review signals and sample neutral observations separately."""
    last_time = last_event_times.get(event_key)
    cooldown = OBSERVATION_COOLDOWN_SECONDS if event_key.startswith("observation_") else COOLDOWN_SECONDS
    if last_time is None or (now - last_time).total_seconds() >= cooldown:
        last_event_times[event_key] = now
        return True
    return False


def _estimate_head_pose(
    landmarks, width: int, height: int
) -> tuple[float, float, float, str]:
    """Estimate pitch, yaw, and head roll angles (degrees) and classify head direction."""
    image_points = np.array(
        [
            (landmarks[idx].x * width, landmarks[idx].y * height)
            for idx in _POSE_LANDMARK_IDS
        ],
        dtype=np.float64,
    )
    focal_length = float(width)
    camera_matrix = np.array(
        [
            [focal_length, 0.0, width / 2.0],
            [0.0, focal_length, height / 2.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    dist_coeffs = np.zeros((4, 1), dtype=np.float64)

    success, rot_vec, _ = cv2.solvePnP(
        _MODEL_POINTS_3D,
        image_points,
        camera_matrix,
        dist_coeffs,
        flags=cv2.SOLVEPNP_ITERATIVE,
    )

    if success:
        rot_mat, _ = cv2.Rodrigues(rot_vec)
        angles, *_ = cv2.RQDecomp3x3(rot_mat)
        pitch_deg = float(angles[0])
        yaw_deg = float(angles[1])
    else:
        nose = landmarks[1]
        yaw_deg = float((nose.x - 0.5) * 90.0)
        pitch_deg = float((nose.y - 0.5) * 90.0)

    dx_eye = (landmarks[263].x - landmarks[33].x) * width
    dy_eye = (landmarks[263].y - landmarks[33].y) * height
    roll_deg = math.degrees(math.atan2(dy_eye, max(abs(dx_eye), 1e-6)))

    if yaw_deg < -YAW_THRESHOLD_DEG:
        head_status = "Looking Left"
    elif yaw_deg > YAW_THRESHOLD_DEG:
        head_status = "Looking Right"
    elif pitch_deg < -PITCH_THRESHOLD_DEG:
        head_status = "Looking Up"
    elif pitch_deg > PITCH_THRESHOLD_DEG:
        head_status = "Looking Down"
    elif roll_deg < -ROLL_THRESHOLD_DEG:
        head_status = "Head Tilted Left"
    elif roll_deg > ROLL_THRESHOLD_DEG:
        head_status = "Head Tilted Right"
    else:
        head_status = "Straight"

    return round(pitch_deg, 2), round(yaw_deg, 2), round(roll_deg, 2), head_status


def _eye_iris_ratio(
    landmarks, left_idx: int, right_idx: int, iris_idx: int, axis: str = "x"
) -> float:
    """Compute normalized iris position along an axis ('x' or 'y') between two bounds."""
    coord_a = getattr(landmarks[left_idx], axis)
    coord_b = getattr(landmarks[right_idx], axis)
    iris_coord = getattr(landmarks[iris_idx], axis)
    low = min(coord_a, coord_b)
    high = max(coord_a, coord_b)
    span = high - low
    if span < 1e-6:
        return 0.5
    ratio = (iris_coord - low) / span
    return float(max(0.0, min(1.0, ratio)))


def _estimate_gaze(landmarks) -> float:
    """Average horizontal iris gaze ratio across left (468) and right (473) eyes."""
    if len(landmarks) <= 473:
        return 0.5
    left_ratio = _eye_iris_ratio(landmarks, 33, 133, 468, axis="x")
    right_ratio = _eye_iris_ratio(landmarks, 362, 263, 473, axis="x")
    return round((left_ratio + right_ratio) / 2.0, 3)


def _estimate_vertical_gaze(landmarks) -> float:
    """Average vertical iris gaze ratio relative to upper (159, 386) and lower (145, 374) eyelids."""
    if len(landmarks) <= 473:
        return 0.5
    left_ratio = _eye_iris_ratio(landmarks, 159, 145, 468, axis="y")
    right_ratio = _eye_iris_ratio(landmarks, 386, 374, 473, axis="y")
    return round((left_ratio + right_ratio) / 2.0, 3)


def _landmark_dist(landmarks, idx_a: int, idx_b: int) -> float:
    """Return 2D Euclidean distance between two normalized landmarks."""
    dx = landmarks[idx_a].x - landmarks[idx_b].x
    dy = landmarks[idx_a].y - landmarks[idx_b].y
    return math.hypot(dx, dy)


def _estimate_mar(landmarks) -> float:
    """Compute normalized Mouth Aspect Ratio (MAR) from inner lip landmarks."""
    if len(landmarks) <= 402:
        return 0.0
    mouth_width = max(_landmark_dist(landmarks, 61, 291), 1e-6)
    vertical = (
        _landmark_dist(landmarks, 13, 14)
        + _landmark_dist(landmarks, 81, 178)
        + _landmark_dist(landmarks, 311, 402)
    ) / 3.0
    return round(vertical / mouth_width, 3)


def _is_camera_obstructed(frame: np.ndarray) -> bool:
    """Detect covered, blocked, or pitch-dark camera feeds via brightness and edge variance."""
    if frame is None or frame.size == 0:
        return True
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    mean_luma = float(np.mean(gray))
    std_luma = float(np.std(gray))
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return (
        mean_luma < 18.0
        or std_luma < 8.0
        or (std_luma < 14.0 and lap_var < 6.0)
    )


def _build_spoken_warning(candidate_name, face_count, camera_obstructed):
    """Give technical camera guidance; ordinary movement never triggers warnings."""
    name = (candidate_name or "Candidate").strip() or "Candidate"
    if camera_obstructed:
        return f"{name}, the camera image is too dark or obstructed. Please check your camera and lighting."
    if face_count == 0:
        return f"{name}, your face is not visible in this frame. Please check the camera view."
    return None


def _face_bbox(landmarks, width: int, height: int) -> tuple[int, int, int, int]:
    """Compute a clamped (x1, y1, x2, y2) pixel bounding box from face landmarks."""
    xs = [lm.x * width for lm in landmarks]
    ys = [lm.y * height for lm in landmarks]
    x1 = max(0, int(min(xs)))
    y1 = max(0, int(min(ys)))
    x2 = min(width, int(max(xs)))
    y2 = min(height, int(max(ys)))
    return x1, y1, x2, y2


def _bbox_area(bbox: tuple[int, int, int, int]) -> int:
    """Return non-negative pixel area of an (x1, y1, x2, y2) bounding box."""
    return max(0, bbox[2] - bbox[0]) * max(0, bbox[3] - bbox[1])


def _partition_faces(
    faces, width: int, height: int
) -> tuple[
    list[tuple[object, tuple[int, int, int, int]]],
    list[tuple[object, tuple[int, int, int, int]]],
]:
    """Rank faces by area and separate foreground candidates from distant background faces."""
    if not faces:
        return [], []
    ranked = sorted(
        ((face, _face_bbox(face.landmark, width, height)) for face in faces),
        key=lambda item: _bbox_area(item[1]),
        reverse=True,
    )
    largest_area = max(_bbox_area(ranked[0][1]), 1)
    min_foreground_area = FOREGROUND_FACE_AREA_RATIO * largest_area
    foreground = [
        item for item in ranked if _bbox_area(item[1]) >= min_foreground_area
    ]
    background = [
        item for item in ranked if _bbox_area(item[1]) < min_foreground_area
    ]
    return foreground, background


def extract_face_embedding(frame: np.ndarray, landmarks) -> list[float]:
    """Compute a 272-d hybrid geometric + CLAHE-normalized face descriptor."""
    inter_ocular = max(_landmark_dist(landmarks, 33, 263), 1e-6)
    geom = np.array(
        [_landmark_dist(landmarks, a, b) / inter_ocular for a, b in _GEOM_PAIRS],
        dtype=np.float32,
    )
    geom_norm = float(np.linalg.norm(geom))
    if geom_norm > 1e-6:
        geom = geom / geom_norm

    height, width = frame.shape[:2]
    x1, y1, x2, y2 = _face_bbox(landmarks, width, height)

    if x2 > x1 + 4 and y2 > y1 + 4:
        crop = frame[y1:y2, x1:x2]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        enhanced = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4)).apply(gray)
        resized = cv2.resize(enhanced, (16, 16), interpolation=cv2.INTER_AREA)
        patch = resized.astype(np.float32).flatten()
        patch = patch - float(patch.mean())
        patch_norm = float(np.linalg.norm(patch))
        if patch_norm > 1e-6:
            patch = patch / patch_norm
    else:
        patch = np.zeros(256, dtype=np.float32)

    return np.concatenate([geom, patch]).tolist()


def compare_embeddings(ref_embedding: list[float], cur_embedding: list[float]) -> float:
    """Compute weighted cosine similarity in [0.0, 1.0] between two face descriptors."""
    ref = np.asarray(ref_embedding, dtype=np.float32)
    cur = np.asarray(cur_embedding, dtype=np.float32)
    geom_sim = float(np.dot(ref[:16], cur[:16]))
    patch_sim = float(np.dot(ref[16:], cur[16:]))
    score = 0.5 * max(0.0, geom_sim) + 0.5 * max(0.0, patch_sim)
    return round(float(max(0.0, min(1.0, score))), 4)


def extract_enrollment_embedding(frame: np.ndarray) -> list[float]:
    """Extract a reference face embedding from a single-face enrollment image."""
    height, width = frame.shape[:2]
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    with _mesh_lock:
        mesh_result = _face_mesh.process(rgb)
    faces = mesh_result.multi_face_landmarks or []
    foreground_faces, _ = _partition_faces(faces, width, height)
    if len(foreground_faces) == 0:
        raise ValueError("No face detected in frame")
    if len(foreground_faces) > 1:
        raise ValueError("Multiple faces detected; enrollment requires a single face")
    return extract_face_embedding(frame, foreground_faces[0][0].landmark)


def analyze_session_frame(
    frame: np.ndarray,
    ref_embedding: list[float] | None,
    look_away_since: datetime | None,
    last_event_times: dict[str, datetime],
    now: datetime,
    candidate_name: str | None = None,
    scoring_config: dict[str, int] | None = None,
) -> dict:
    """Report visible observations separately from policy-dependent review signals."""
    scoring = effective_scoring_config(scoring_config)
    shared_room = bool(scoring["shared_exam_room"])
    height, width = frame.shape[:2]
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    with _mesh_lock:
        mesh_result = _face_mesh.process(rgb)
    faces = mesh_result.multi_face_landmarks or []
    foreground_faces, background_faces = _partition_faces(faces, width, height)
    face_count = len(foreground_faces)
    student_face_bbox = None
    other_face_bboxes = [bbox for _, bbox in background_faces]
    triggered_events = []
    observations = []
    observation_events = []

    def observe(kind, description):
        event_type = "observation_" + kind
        observations.append({"event_type": event_type, "description": description})
        if _should_trigger(event_type, last_event_times, now):
            observation_events.append((event_type, description, 0))

    def review_signal(kind, description, points_key):
        # Preserve detected signals even when the institution assigns zero points.
        if _should_trigger(kind, last_event_times, now):
            triggered_events.append((kind, description, scoring[points_key]))

    pitch_deg = yaw_deg = roll_deg = mar = 0.0
    gaze_ratio = 0.5
    head_status = "Straight"
    eye_status = mouth_status = "Normal"
    camera_obstructed = False
    new_look_away_since = None
    identity_verified = False
    identity_similarity = None
    additional_people = max(0, len(faces) - 1) if face_count else len(faces)

    if face_count == 0:
        camera_obstructed = _is_camera_obstructed(frame)
        head_status = eye_status = mouth_status = "Camera Obstructed" if camera_obstructed else "No Face"
        if camera_obstructed:
            review_signal("camera_obstructed", "Camera Image Dark or Obstructed", "camera_obstructed_points")
        else:
            review_signal("no_face", "No Face Detected in Frame", "no_face_points")
    else:
        primary_idx = 0
        embeddings = []
        if ref_embedding is not None and face_count > 1:
            embeddings = [extract_face_embedding(frame, face.landmark) for face, _ in foreground_faces]
            similarities = [compare_embeddings(ref_embedding, emb) for emb in embeddings]
            best_idx = max(range(face_count), key=lambda idx: similarities[idx])
            if similarities[best_idx] >= IDENTITY_SIMILARITY_THRESHOLD:
                primary_idx = best_idx

        primary_landmarks = foreground_faces[primary_idx][0].landmark
        student_face_bbox = foreground_faces[primary_idx][1]
        other_face_bboxes.extend(bbox for idx, (_, bbox) in enumerate(foreground_faces) if idx != primary_idx)
        if additional_people:
            description = f"{additional_people} additional person(s) visible; roles and activity are unconfirmed"
            if shared_room:
                observe("additional_people", description)
            else:
                review_signal("multiple_faces", description, "multiple_faces_points")

        pitch_deg, yaw_deg, roll_deg, head_status = _estimate_head_pose(primary_landmarks, width, height)
        gaze_ratio = _estimate_gaze(primary_landmarks)
        vertical_gaze = _estimate_vertical_gaze(primary_landmarks)
        if head_status == "Straight" and pitch_deg >= SUBTLE_DOWN_PITCH_DEG and vertical_gaze >= VERTICAL_GAZE_DOWN_RATIO:
            head_status = "Looking Down"
        mar = _estimate_mar(primary_landmarks)

        cur_embedding = embeddings[primary_idx] if embeddings else extract_face_embedding(frame, primary_landmarks)
        if ref_embedding is not None:
            identity_similarity = compare_embeddings(ref_embedding, cur_embedding)
            identity_verified = identity_similarity >= IDENTITY_SIMILARITY_THRESHOLD
            if not identity_verified:
                review_signal("identity_mismatch", "Identity Similarity Below Threshold; Review Required", "identity_mismatch_points")

        looking_away = gaze_ratio < GAZE_MIN_RATIO or gaze_ratio > GAZE_MAX_RATIO or head_status != "Straight"
        if looking_away:
            eye_status = "Looking Away"
            new_look_away_since = look_away_since or now
        # Head pose and gaze describe one orientation observation, never two offenses.
        if head_status != "Straight":
            observe("head_orientation", f"Head orientation: {head_status}; intent cannot be inferred")
        elif looking_away:
            observe("gaze_direction", "Estimated gaze away from camera; intent cannot be inferred")
        if mar >= SILENT_READING_MAR_MIN:
            mouth_status = "Mouth Movement Observed"
            observe("mouth_movement", "Mouth movement observed; speech and interaction partner are unconfirmed")

    from app.ml.glasses_detection import detect_glasses, result as glasses_result
    glasses = (detect_glasses(frame, student_face_bbox) if scoring["glasses_monitoring_enabled"] else glasses_result("disabled"))
    if glasses["glasses_detected"]:
        if scoring["allow_glasses"]:
            observe("glasses", "Glasses detected; permitted by exam rules")
        else:
            review_signal("glasses_detected", "Glasses Detected; Human Review of Exam Rules Required", "glasses_detected_points")

    phone_detected = book_detected = False
    if os.getenv("ENABLE_PHONE_DETECTION", "true").lower() == "true":
        from app.ml.object_detection import detect_prohibited_objects
        detected = detect_prohibited_objects(frame, student_face_bbox=student_face_bbox, other_face_bboxes=other_face_bboxes)
        phone_detected = detected["phone_detected"]
        book_detected = detected["book_detected"]
        if phone_detected:
            review_signal("phone_detected", "Phone Detected Near Candidate; Review Attribution and Use", "phone_detected_points")
        if book_detected:
            if scoring["allow_books"]:
                observe("permitted_book", "Book detected; books are permitted for this exam")
            else:
                review_signal("book_detected", "Book Detected Near Candidate; Check Exam Rules", "book_detected_points")

    return {
        "face_count": face_count,
        "eye_status": eye_status,
        "head_status": head_status,
        "mouth_status": mouth_status,
        "concentration_status": "Not Assessed",
        "spoken_warning": _build_spoken_warning(candidate_name, face_count, camera_obstructed),
        "supervisor_present": False,
        "background_person_count": len(background_faces),
        "additional_person_count": additional_people,
        "shared_exam_room": shared_room,
        "writing_permitted": bool(scoring["allow_scratch_paper"]),
        "observations": observations,
        "observation_events": observation_events,
        "phone_detected": phone_detected,
        "camera_obstructed": camera_obstructed,
        "book_detected": book_detected,
        **glasses,
        "yaw_deg": yaw_deg,
        "pitch_deg": pitch_deg,
        "roll_deg": roll_deg,
        "gaze_ratio": gaze_ratio,
        "mar": mar,
        "look_away_since": new_look_away_since,
        "auto_enrolled_embedding": None,
        "identity_verified": identity_verified,
        "identity_similarity": identity_similarity,
        "triggered_events": triggered_events,
    }
