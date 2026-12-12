import math
import hashlib
import os
from pathlib import Path
import threading

from ultralytics import YOLO

from app.core.config import OBJECT_CONFIG

PERSON_CLASS_ID = 0
PHONE_CLASS_ID = 67
BOOK_CLASS_ID = 73
PERSON_CONF_THRESHOLD = OBJECT_CONFIG.person_conf_threshold
MIN_PHONE_TO_FACE_AREA_RATIO = OBJECT_CONFIG.min_phone_to_face_area_ratio
MIN_PHONE_TO_FACE_WIDTH_RATIO = OBJECT_CONFIG.min_phone_to_face_width_ratio
MAX_HORIZONTAL_REACH_FACTOR = OBJECT_CONFIG.max_horizontal_reach_factor
MIN_FOREGROUND_FRAME_AREA_RATIO = OBJECT_CONFIG.min_foreground_frame_area_ratio

_MODEL_DIR = Path(__file__).resolve().parents[2]
_DEFAULT_MODEL = OBJECT_CONFIG.default_model
_model = None
_yolo_lock = threading.Lock()


def _resolve_model_source() -> str:
    """Resolve an approved local model inside the AI service directory."""
    model_name = os.getenv("YOLO_MODEL", _DEFAULT_MODEL).strip() or _DEFAULT_MODEL
    model_path = Path(model_name)
    if not model_path.is_absolute():
        model_path = _MODEL_DIR / model_path
    if not model_path.is_file():
        raise RuntimeError("Configured YOLO model must exist locally; runtime model downloads are disabled")
    expected = os.getenv("YOLO_SHA256", "").strip().lower()
    if expected and hashlib.sha256(model_path.read_bytes()).hexdigest() != expected:
        raise RuntimeError("YOLO model checksum does not match the approved artifact")
    return str(model_path)


def _get_model() -> YOLO:
    """Lazy-load the YOLO26 model weights (yolo26n.pt) on first inference call."""
    global _model
    if _model is None:
        _model = YOLO(_resolve_model_source())
    return _model


def warmup() -> None:
    """Load YOLO weights and run one dummy inference pass so the first request has no cold delay."""
    import numpy as np

    dummy = np.zeros((360, 480, 3), dtype=np.uint8)
    with _yolo_lock:
        model = _get_model()
        model(dummy, verbose=False)


def _box_center(box: tuple[int, int, int, int]) -> tuple[float, float]:
    """Return the (cx, cy) center coordinates of an (x1, y1, x2, y2) box."""
    x1, y1, x2, y2 = box
    return (x1 + x2) / 2.0, (y1 + y2) / 2.0


def _box_area(box: tuple[int, int, int, int]) -> int:
    """Return the non-negative pixel area of an (x1, y1, x2, y2) box."""
    x1, y1, x2, y2 = box
    return max(0, x2 - x1) * max(0, y2 - y1)


def _point_in_box(
    px: float,
    py: float,
    box: tuple[int, int, int, int],
    pad_x: float = 0.0,
    pad_y: float = 0.0,
) -> bool:
    """Return True if (px, py) lies inside box expanded by pad_x and pad_y pixels."""
    x1, y1, x2, y2 = box
    return (x1 - pad_x) <= px <= (x2 + pad_x) and (y1 - pad_y) <= py <= (y2 + pad_y)


def _overlap_ratio_on_first(
    box_a: tuple[int, int, int, int], box_b: tuple[int, int, int, int]
) -> float:
    """Return the fraction of box_a's area overlapped by box_b."""
    area_a = _box_area(box_a)
    if area_a <= 0:
        return 0.0
    ix1 = max(box_a[0], box_b[0])
    iy1 = max(box_a[1], box_b[1])
    ix2 = min(box_a[2], box_b[2])
    iy2 = min(box_a[3], box_b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    return inter / float(area_a)


def _classify_person_boxes(
    person_boxes: list[tuple[int, int, int, int]],
    student_face_bbox: tuple[int, int, int, int] | None,
    other_face_bboxes: list[tuple[int, int, int, int]],
) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """Partition detected YOLO person boxes into student vs. non-student boxes."""
    if student_face_bbox is None:
        return [], list(person_boxes)

    scx, scy = _box_center(student_face_bbox)
    student_boxes: list[tuple[int, int, int, int]] = []
    other_boxes: list[tuple[int, int, int, int]] = []

    for pbox in person_boxes:
        pw = max(0, pbox[2] - pbox[0])
        ph = max(0, pbox[3] - pbox[1])
        if _point_in_box(scx, scy, pbox, pad_x=0.1 * pw, pad_y=0.1 * ph):
            student_boxes.append(pbox)
        else:
            other_boxes.append(pbox)

    return student_boxes, other_boxes


def _is_student_object(
    object_box: tuple[int, int, int, int],
    frame_shape: tuple[int, ...],
    student_face_bbox: tuple[int, int, int, int] | None,
    other_face_bboxes: list[tuple[int, int, int, int]],
    student_person_boxes: list[tuple[int, int, int, int]],
    other_person_boxes: list[tuple[int, int, int, int]],
) -> bool:
    """Attribute a detected prohibited object to the foreground student, ignoring background."""
    ocx_obj, ocy_obj = _box_center(object_box)
    obj_area = _box_area(object_box)

    # 1. Exclude objects overlapping or owned by a non-student person box (e.g., lecturer).
    max_student_overlap = max(
        (_overlap_ratio_on_first(object_box, sb) for sb in student_person_boxes),
        default=0.0,
    )
    for ob in other_person_boxes:
        other_overlap = _overlap_ratio_on_first(object_box, ob)
        if other_overlap >= 0.5 or _point_in_box(ocx_obj, ocy_obj, ob):
            if max_student_overlap <= other_overlap:
                return False
            if student_face_bbox is not None:
                ob_cx, ob_cy = _box_center(ob)
                scx, scy = _box_center(student_face_bbox)
                if math.hypot(ocx_obj - ob_cx, ocy_obj - ob_cy) < math.hypot(
                    ocx_obj - scx, ocy_obj - scy
                ):
                    return False

    # 2. Exclude objects within reach of and closer to another detected face.
    for oface in other_face_bboxes:
        ox1, oy1, ox2, oy2 = oface
        ofw = max(1, ox2 - ox1)
        ofh = max(1, oy2 - oy1)
        ocx, ocy = _box_center(oface)
        if abs(ocx_obj - ocx) <= MAX_HORIZONTAL_REACH_FACTOR * ofw and ocy_obj >= oy1 - 0.5 * ofh:
            if student_face_bbox is None:
                return False
            sfw = max(1, student_face_bbox[2] - student_face_bbox[0])
            scx, scy = _box_center(student_face_bbox)
            norm_dist_other = math.hypot(ocx_obj - ocx, ocy_obj - ocy) / float(ofw)
            norm_dist_student = math.hypot(ocx_obj - scx, ocy_obj - scy) / float(sfw)
            if norm_dist_other < norm_dist_student:
                return False

    # 3. Foreground student scale & workspace ROI check when student face is visible.
    if student_face_bbox is not None:
        sx1, sy1, sx2, sy2 = student_face_bbox
        sfw = max(1, sx2 - sx1)
        sfh = max(1, sy2 - sy1)
        s_area = max(1, sfw * sfh)
        ow = max(0, object_box[2] - object_box[0])
        oh = max(0, object_box[3] - object_box[1])

        if (
            max(ow, oh) < MIN_PHONE_TO_FACE_WIDTH_RATIO * sfw
            or obj_area < MIN_PHONE_TO_FACE_AREA_RATIO * s_area
        ):
            return False

        for sb in student_person_boxes:
            person_w = max(1, sb[2] - sb[0])
            if _overlap_ratio_on_first(object_box, sb) >= 0.3 or _point_in_box(
                ocx_obj, ocy_obj, sb, pad_x=0.25 * person_w
            ):
                return True

        scx, _ = _box_center(student_face_bbox)
        return abs(ocx_obj - scx) <= MAX_HORIZONTAL_REACH_FACTOR * sfw and ocy_obj >= sy1 - 0.5 * sfh

    # 4. Fallback when student face is temporarily out of view: ignore tiny background objects.
    frame_h, frame_w = frame_shape[:2]
    frame_area = max(1, frame_h * frame_w)
    return obj_area >= MIN_FOREGROUND_FRAME_AREA_RATIO * frame_area


_is_student_phone = _is_student_object


def detect_prohibited_objects(
    frame,
    confidence_threshold: float = 0.5,
    student_face_bbox: tuple[int, int, int, int] | None = None,
    other_face_bboxes: list[tuple[int, int, int, int]] | None = None,
) -> dict[str, bool]:
    """Detect phones and books attributed to the foreground student."""
    with _yolo_lock:
        model = _get_model()
        results = model(frame, verbose=False)

    person_boxes: list[tuple[int, int, int, int]] = []
    prohibited_boxes: dict[str, list[tuple[int, int, int, int]]] = {
        "phone_detected": [],
        "book_detected": [],
    }
    class_to_key = {
        PHONE_CLASS_ID: "phone_detected",
        BOOK_CLASS_ID: "book_detected",
    }

    for result in results:
        for box in result.boxes:
            cls = int(box.cls[0])
            conf = float(box.conf[0])
            xyxy = tuple(int(v) for v in box.xyxy[0].tolist())
            if cls == PERSON_CLASS_ID and conf >= PERSON_CONF_THRESHOLD:
                person_boxes.append(xyxy)
            elif cls in class_to_key and conf >= confidence_threshold:
                prohibited_boxes[class_to_key[cls]].append(xyxy)

    if not any(prohibited_boxes.values()):
        return {key: False for key in prohibited_boxes}

    other_faces = other_face_bboxes or []
    student_person_boxes, other_person_boxes = _classify_person_boxes(
        person_boxes, student_face_bbox, other_faces
    )

    detected = {
        key: any(
            _is_student_object(
                object_box=obj_box,
                frame_shape=frame.shape,
                student_face_bbox=student_face_bbox,
                other_face_bboxes=other_faces,
                student_person_boxes=student_person_boxes,
                other_person_boxes=other_person_boxes,
            )
            for obj_box in boxes
        )
        for key, boxes in prohibited_boxes.items()
    }
    return detected


def detect_second_camera_objects(frame, confidence_threshold: float = 0.5) -> dict[str, bool | int]:
    """Detect foreground phones, books, and people in side/desk-view second-camera frames."""
    with _yolo_lock:
        model = _get_model()
        results = model(frame, verbose=False)

    frame_h, frame_w = frame.shape[:2]
    frame_area = max(1, frame_h * frame_w)
    phone_detected = False
    book_detected = False
    person_count = 0

    for result in results:
        for box in result.boxes:
            cls = int(box.cls[0])
            conf = float(box.conf[0])
            xyxy = tuple(int(v) for v in box.xyxy[0].tolist())
            area = _box_area(xyxy)
            if cls == PERSON_CLASS_ID and conf >= PERSON_CONF_THRESHOLD and area >= 0.015 * frame_area:
                person_count += 1
            elif cls == PHONE_CLASS_ID and conf >= confidence_threshold and area >= MIN_FOREGROUND_FRAME_AREA_RATIO * frame_area:
                phone_detected = True
            elif cls == BOOK_CLASS_ID and conf >= confidence_threshold and area >= MIN_FOREGROUND_FRAME_AREA_RATIO * frame_area:
                book_detected = True

    return {
        "phone_detected": phone_detected,
        "book_detected": book_detected,
        "person_count": person_count,
    }


def detect_phone(
    frame,
    confidence_threshold: float = 0.5,
    student_face_bbox: tuple[int, int, int, int] | None = None,
    other_face_bboxes: list[tuple[int, int, int, int]] | None = None,
) -> bool:
    """Return True if a mobile phone attributed to the foreground student is detected."""
    return detect_prohibited_objects(
        frame=frame,
        confidence_threshold=confidence_threshold,
        student_face_bbox=student_face_bbox,
        other_face_bboxes=other_face_bboxes,
    )["phone_detected"]
