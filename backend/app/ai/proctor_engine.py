from datetime import datetime
import math
import os
import threading

import cv2
import mediapipe as mp
import numpy as np

from app.schemas.proctor import DEFAULT_SCORING_CONFIG

COOLDOWN_SECONDS = 3.0
LOOK_AWAY_SECONDS = 1.5
YAW_THRESHOLD_DEG = 20.0
PITCH_THRESHOLD_DEG = 18.0
ROLL_THRESHOLD_DEG = 18.0
SEVERE_YAW_DEG = 35.0
SEVERE_PITCH_DEG = 28.0
SEVERE_ROLL_DEG = 28.0
GAZE_MIN_RATIO = 0.32
GAZE_MAX_RATIO = 0.68
SUBTLE_DOWN_PITCH_DEG = 12.0
VERTICAL_GAZE_DOWN_RATIO = 0.65
SILENT_READING_MAR_MIN = 0.12
TALKING_AWAY_MAR_MIN = 0.16
ACTIVE_TALKING_MAR_MIN = 0.24
IDENTITY_SIMILARITY_THRESHOLD = 0.75
FOREGROUND_FACE_AREA_RATIO = 0.25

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
_clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))


def _should_trigger(
    event_key: str, last_event_times: dict[str, datetime], now: datetime
) -> bool:
    """Enforce per-session database-backed cooldown for a violation type."""
    last_time = last_event_times.get(event_key)
    if last_time is None or (now - last_time).total_seconds() >= COOLDOWN_SECONDS:
        last_event_times[event_key] = now
        return True
    return False


def _estimate_head_pose(
    landmarks, width: int, height: int
) -> tuple[float, float, float, str]:
    """Estimate pitch, yaw, and neck roll angles (degrees) and classify head direction."""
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
        head_status = "Neck Tilted Left"
    elif roll_deg > ROLL_THRESHOLD_DEG:
        head_status = "Neck Tilted Right"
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


def _classify_secondary_faces(
    student_bbox: tuple[int, int, int, int],
    secondary_bboxes: list[tuple[int, int, int, int]],
) -> tuple[int, bool]:
    """Separate standing elevated supervisors from seated desk-level peers."""
    scy = (student_bbox[1] + student_bbox[3]) / 2.0
    sfh = max(1, student_bbox[3] - student_bbox[1])
    s_area = max(1, _bbox_area(student_bbox))
    seated_peer_count = 0
    supervisor_present = False

    for ob in secondary_bboxes:
        ocy = (ob[1] + ob[3]) / 2.0
        o_area = _bbox_area(ob)
        if ocy < scy - 0.40 * sfh or o_area < 0.40 * s_area:
            supervisor_present = True
        else:
            seated_peer_count += 1

    return seated_peer_count, supervisor_present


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


def _build_spoken_warning(
    candidate_name: str,
    concentration_status: str,
    face_count: int,
    head_status: str,
    eye_status: str,
    mouth_status: str,
    phone_detected: bool,
    identity_verified: bool,
    seated_peer_count: int,
    camera_obstructed: bool = False,
    book_detected: bool = False,
    second_laptop_detected: bool = False,
) -> str | None:
    """Build a personalized warning addressing the candidate by name when not concentrating."""
    if concentration_status == "Concentrating" and identity_verified:
        return None
    name = (candidate_name or "Candidate").strip() or "Candidate"
    if camera_obstructed or head_status == "Camera Obstructed":
        return (
            f"{name}, your camera appears to be covered or too dark. "
            "Please uncover your camera and sit in a well-lit area."
        )
    if phone_detected:
        return (
            f"{name}, a mobile phone was detected. "
            "Please put the phone away immediately and concentrate on your exam."
        )
    if second_laptop_detected:
        return (
            f"{name}, a secondary laptop or screen was detected. "
            "Please remove extra devices and concentrate on your exam."
        )
    if book_detected:
        return (
            f"{name}, an unauthorized book or study material was detected. "
            "Please keep only permitted items on your desk."
        )
    if not identity_verified:
        return f"{name}, face identity mismatch detected. Please face the camera clearly."
    if face_count == 0:
        return (
            f"{name}, you are not visible on camera. "
            "Please stay in front of the screen and concentrate on your exam."
        )
    if seated_peer_count > 0:
        return (
            f"{name}, another person was detected at your desk. "
            "Please work independently and concentrate on your exam."
        )
    if mouth_status == "Talking":
        return f"{name}, you are not concentrating. Please stop talking and focus on your exam."
    if head_status != "Straight":
        return (
            f"{name}, you are not concentrating ({head_status}). "
            "Please face your exam screen directly."
        )
    if eye_status == "Looking Away":
        return (
            f"{name}, you are not concentrating (Looking Away). "
            "Please keep your eyes on your exam screen."
        )
    return f"{name}, please concentrate on your exam."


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
        enhanced = _clahe.apply(gray)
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
    """Run stateless FaceMesh pose/neck/gaze/mouth/identity analysis and optional phone detection."""
    scoring = dict(DEFAULT_SCORING_CONFIG)
    if scoring_config:
        scoring.update({k: int(v) for k, v in scoring_config.items() if v is not None})

    height, width = frame.shape[:2]
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    with _mesh_lock:
        mesh_result = _face_mesh.process(rgb)
    faces = mesh_result.multi_face_landmarks or []
    foreground_faces, background_faces = _partition_faces(faces, width, height)
    face_count = len(foreground_faces)
    student_face_bbox: tuple[int, int, int, int] | None = None
    other_face_bboxes: list[tuple[int, int, int, int]] = [
        bbox for _, bbox in background_faces
    ]

    triggered_events: list[tuple[str, str, int]] = []
    pitch_deg = 0.0
    yaw_deg = 0.0
    roll_deg = 0.0
    gaze_ratio = 0.5
    mar = 0.0
    head_status = "Straight"
    eye_status = "Normal"
    mouth_status = "Normal"
    supervisor_present = False
    seated_peer_count = 0
    in_scratch_paper_grace = False
    camera_obstructed = False
    new_look_away_since = look_away_since
    auto_enrolled_embedding: list[float] | None = None
    identity_verified = True
    identity_similarity: float | None = None

    if face_count == 0:
        new_look_away_since = None
        camera_obstructed = _is_camera_obstructed(frame)
        if camera_obstructed:
            head_status = "Camera Obstructed"
            eye_status = "Camera Obstructed"
            mouth_status = "Camera Obstructed"
            if scoring["camera_obstructed_points"] > 0 and _should_trigger(
                "camera_obstructed", last_event_times, now
            ):
                triggered_events.append(
                    (
                        "camera_obstructed",
                        "Camera Covered or Obstructed",
                        scoring["camera_obstructed_points"],
                    )
                )
        else:
            head_status = "No Face"
            eye_status = "No Face"
            mouth_status = "No Face"
            if scoring["no_face_points"] > 0 and _should_trigger(
                "no_face", last_event_times, now
            ):
                triggered_events.append(
                    ("no_face", "No Face Detected", scoring["no_face_points"])
                )
    else:
        primary_idx = 0
        embeddings: list[list[float]] = []
        if ref_embedding is not None and face_count > 1:
            embeddings = [
                extract_face_embedding(frame, face.landmark)
                for face, _ in foreground_faces
            ]
            similarities = [
                compare_embeddings(ref_embedding, emb) for emb in embeddings
            ]
            best_idx = max(range(face_count), key=lambda idx: similarities[idx])
            if similarities[best_idx] >= IDENTITY_SIMILARITY_THRESHOLD:
                primary_idx = best_idx

        primary_landmarks = foreground_faces[primary_idx][0].landmark
        student_face_bbox = foreground_faces[primary_idx][1]
        secondary_foreground_bboxes = [
            bbox
            for idx, (_, bbox) in enumerate(foreground_faces)
            if idx != primary_idx
        ]
        other_face_bboxes.extend(secondary_foreground_bboxes)
        seated_peer_count, supervisor_present = _classify_secondary_faces(
            student_face_bbox, secondary_foreground_bboxes
        )

        if (
            seated_peer_count >= 1
            and scoring["multiple_faces_points"] > 0
            and _should_trigger("multiple_faces", last_event_times, now)
        ):
            triggered_events.append(
                (
                    "multiple_faces",
                    "Multiple Faces Detected",
                    scoring["multiple_faces_points"],
                )
            )

        pitch_deg, yaw_deg, roll_deg, head_status = _estimate_head_pose(
            primary_landmarks, width, height
        )
        gaze_ratio = _estimate_gaze(primary_landmarks)
        vertical_gaze = _estimate_vertical_gaze(primary_landmarks)
        if (
            head_status == "Straight"
            and pitch_deg >= SUBTLE_DOWN_PITCH_DEG
            and vertical_gaze >= VERTICAL_GAZE_DOWN_RATIO
        ):
            head_status = "Looking Down"
        mar = _estimate_mar(primary_landmarks)

        cur_embedding = (
            embeddings[primary_idx]
            if embeddings
            else extract_face_embedding(frame, primary_landmarks)
        )
        if ref_embedding is None:
            if face_count == 1 and head_status == "Straight":
                auto_enrolled_embedding = cur_embedding
                identity_similarity = 1.0
        else:
            identity_similarity = compare_embeddings(ref_embedding, cur_embedding)
            if identity_similarity < IDENTITY_SIMILARITY_THRESHOLD:
                identity_verified = False
                if scoring["identity_mismatch_points"] > 0 and _should_trigger(
                    "identity_mismatch", last_event_times, now
                ):
                    triggered_events.append(
                        (
                            "identity_mismatch",
                            "Face Identity Mismatch Detected",
                            scoring["identity_mismatch_points"],
                        )
                    )

        looking_away = (
            gaze_ratio < GAZE_MIN_RATIO
            or gaze_ratio > GAZE_MAX_RATIO
            or head_status != "Straight"
        )

        if supervisor_present:
            mouth_status = (
                "Supervisor Interaction"
                if mar >= SILENT_READING_MAR_MIN
                else "Normal"
            )
            new_look_away_since = None
            if (
                (mar >= SILENT_READING_MAR_MIN or head_status != "Straight")
                and scoring["supervisor_interaction_points"] > 0
                and _should_trigger("supervisor_interaction", last_event_times, now)
            ):
                triggered_events.append(
                    (
                        "supervisor_interaction",
                        "Supervisor Interaction",
                        scoring["supervisor_interaction_points"],
                    )
                )
        else:
            severe_head = (
                abs(yaw_deg) >= SEVERE_YAW_DEG
                or abs(pitch_deg) >= SEVERE_PITCH_DEG
                or abs(roll_deg) >= SEVERE_ROLL_DEG
            )

            if looking_away:
                eye_status = "Looking Away"
                if new_look_away_since is None:
                    new_look_away_since = now
            else:
                new_look_away_since = None

            allow_scratch = bool(scoring.get("allow_scratch_paper", 0))
            grace_seconds = float(scoring.get("scratch_paper_grace_seconds", 12))
            look_away_elapsed = (
                (now - new_look_away_since).total_seconds()
                if new_look_away_since is not None
                else 0.0
            )
            in_scratch_paper_grace = (
                allow_scratch
                and not severe_head
                and head_status in ("Looking Down", "Looking Left", "Looking Right")
                and look_away_elapsed < grace_seconds
            )

            if head_status != "Straight" and not in_scratch_paper_grace:
                head_points = (
                    scoring["severe_head_pose_points"]
                    if severe_head
                    else scoring["head_pose_points"]
                )
                if head_points > 0 and _should_trigger(
                    "head_pose", last_event_times, now
                ):
                    head_desc = f"Severe {head_status}" if severe_head else head_status
                    triggered_events.append(("head_pose", head_desc, head_points))

            if looking_away and not in_scratch_paper_grace:
                sustained = look_away_elapsed >= LOOK_AWAY_SECONDS
                extreme_gaze = gaze_ratio < 0.25 or gaze_ratio > 0.75
                if (
                    (sustained or extreme_gaze)
                    and scoring["looking_away_points"] > 0
                    and _should_trigger("looking_away", last_event_times, now)
                ):
                    triggered_events.append(
                        (
                            "looking_away",
                            "Looking Away",
                            scoring["looking_away_points"],
                        )
                    )

            if seated_peer_count >= 1 and mar >= TALKING_AWAY_MAR_MIN:
                mouth_status = "Talking"
                if scoring["talking_with_person_points"] > 0 and _should_trigger(
                    "talking_with_person", last_event_times, now
                ):
                    triggered_events.append(
                        (
                            "talking_with_person",
                            "Talking with Another Person",
                            scoring["talking_with_person_points"],
                        )
                    )
            elif mar >= TALKING_AWAY_MAR_MIN and (
                head_status != "Straight" or eye_status == "Looking Away"
            ):
                mouth_status = "Talking"
                if scoring["talking_points"] > 0 and _should_trigger(
                    "talking", last_event_times, now
                ):
                    triggered_events.append(
                        (
                            "talking",
                            "Talking While Looking Away",
                            scoring["talking_points"],
                        )
                    )
            elif mar >= ACTIVE_TALKING_MAR_MIN:
                mouth_status = "Talking"
                if scoring["talking_points"] > 0 and _should_trigger(
                    "talking", last_event_times, now
                ):
                    triggered_events.append(
                        ("talking", "Talking Detected", scoring["talking_points"])
                    )
            elif mar >= SILENT_READING_MAR_MIN:
                mouth_status = "Silent Reading"
                if scoring["silent_reading_points"] > 0 and _should_trigger(
                    "silent_reading", last_event_times, now
                ):
                    triggered_events.append(
                        (
                            "silent_reading",
                            "Silent Reading Mouth Movement",
                            scoring["silent_reading_points"],
                        )
                    )

    phone_detected = False
    book_detected = False
    second_laptop_detected = False
    if os.getenv("ENABLE_PHONE_DETECTION", "true").lower() == "true":
        from app.ai.object_detector import detect_prohibited_objects

        detected_objects = detect_prohibited_objects(
            frame,
            student_face_bbox=student_face_bbox,
            other_face_bboxes=other_face_bboxes,
        )
        phone_detected = detected_objects["phone_detected"]
        book_detected = detected_objects["book_detected"]
        second_laptop_detected = detected_objects["second_laptop_detected"]
        object_rules = (
            ("phone_detected", "phone_detected_points", "Mobile Phone Detected"),
            ("book_detected", "book_detected_points", "Unauthorized Book or Notes Detected"),
            ("second_laptop_detected", "second_laptop_points", "Secondary Laptop or Screen Detected"),
        )
        for event_key, points_key, description in object_rules:
            if (
                detected_objects[event_key]
                and scoring[points_key] > 0
                and _should_trigger(event_key, last_event_times, now)
            ):
                triggered_events.append((event_key, description, scoring[points_key]))

    not_concentrating = (
        face_count == 0
        or camera_obstructed
        or not identity_verified
        or phone_detected
        or book_detected
        or second_laptop_detected
        or seated_peer_count >= 1
        or (
            not supervisor_present
            and (
                mouth_status == "Talking"
                or (
                    not in_scratch_paper_grace
                    and (head_status != "Straight" or eye_status == "Looking Away")
                )
            )
        )
    )
    concentration_status = (
        "Not Concentrating" if not_concentrating else "Concentrating"
    )
    spoken_warning = _build_spoken_warning(
        candidate_name=candidate_name or "Candidate",
        concentration_status=concentration_status,
        face_count=face_count,
        head_status=head_status,
        eye_status=eye_status,
        mouth_status=mouth_status,
        phone_detected=phone_detected,
        identity_verified=identity_verified,
        seated_peer_count=seated_peer_count,
        camera_obstructed=camera_obstructed,
        book_detected=book_detected,
        second_laptop_detected=second_laptop_detected,
    )

    return {
        "face_count": face_count,
        "eye_status": eye_status,
        "head_status": head_status,
        "mouth_status": mouth_status,
        "concentration_status": concentration_status,
        "spoken_warning": spoken_warning,
        "supervisor_present": supervisor_present,
        "phone_detected": phone_detected,
        "camera_obstructed": camera_obstructed,
        "book_detected": book_detected,
        "second_laptop_detected": second_laptop_detected,
        "yaw_deg": yaw_deg,
        "pitch_deg": pitch_deg,
        "roll_deg": roll_deg,
        "gaze_ratio": gaze_ratio,
        "mar": mar,
        "look_away_since": new_look_away_since,
        "auto_enrolled_embedding": auto_enrolled_embedding,
        "identity_verified": identity_verified,
        "identity_similarity": identity_similarity,
        "triggered_events": triggered_events,
    }
