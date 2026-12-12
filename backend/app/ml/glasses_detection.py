"""Local eyewear classification on the selected foreground face; no hosted calls."""
import hashlib
import logging
import os
from pathlib import Path
import threading

import cv2
import numpy as np
from PIL import Image
import torch
from torchvision.models import shufflenet_v2_x1_0

from app.core.config import GLASSES_CONFIG

MODEL_NAME = GLASSES_CONFIG.default_model
MODEL_SHA256 = "d85091542fec29cb8a36596f4aaea62a6a1e4084720310ee3ffd2ce93de2d7ab"
ROOT = Path(__file__).resolve().parents[2]
_model = None
_lock = threading.RLock()
logger = logging.getLogger(__name__)


def enabled():
    value = os.getenv("ENABLE_GLASSES_DETECTION", "true").lower()
    if value not in ("true", "false"):
        raise ValueError("ENABLE_GLASSES_DETECTION must be true or false")
    return value == "true"


def parameters():
    threshold = float(os.getenv("GLASSES_SCORE_THRESHOLD", str(GLASSES_CONFIG.default_score_threshold)))
    minimum = int(os.getenv("GLASSES_MIN_FACE_PIXELS", str(GLASSES_CONFIG.default_min_face_pixels)))
    if not 0.5 < threshold <= 0.99 or not 32 <= minimum <= 256:
        raise ValueError("Invalid glasses detector threshold or minimum face size")
    return threshold, minimum


def model_path():
    path = (ROOT / os.getenv("GLASSES_MODEL", MODEL_NAME)).resolve()
    if not path.is_relative_to(ROOT.resolve()) or not path.is_file():
        raise RuntimeError("Glasses weights must be a local file inside the backend; runtime downloads are disabled")
    expected = os.getenv("GLASSES_SHA256", MODEL_SHA256).lower()
    if len(expected) != 64 or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise RuntimeError("Glasses model checksum does not match the approved artifact")
    return path


def _get_model():
    global _model
    with _lock:
        if _model is None:
            parameters()
            path = model_path()
            classifier = shufflenet_v2_x1_0(weights=None)
            classifier.fc = torch.nn.Linear(1024, 1)
            classifier.load_state_dict(torch.load(path, map_location="cpu", weights_only=True), strict=True)
            _model = classifier.eval().to("cpu")
        return _model


def warmup() -> None:
    """Load glasses classifier weights and run one dummy 256x256 forward pass at startup."""
    dummy = torch.zeros((1, 3, 256, 256))
    with _lock, torch.inference_mode():
        _get_model()(dummy)


def result(status, detected=None, score=None):
    return {"glasses_detection_status": status, "glasses_detected": detected, "glasses_score": score}


def _tensor(crop):
    # Match the upstream RGB, PIL 256x256 resize and ImageNet normalization.
    rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
    image = np.array(Image.fromarray(rgb).resize((256, 256)), copy=True)
    tensor = torch.from_numpy(image).permute(2, 0, 1).float() / 255.0
    mean = torch.tensor([0.485, 0.456, 0.406])[:, None, None]
    std = torch.tensor([0.229, 0.224, 0.225])[:, None, None]
    return ((tensor - mean) / std).unsqueeze(0)


def detect_glasses(frame, face_bbox):
    if not enabled():
        return result("disabled")
    if face_bbox is None:
        return result("no_face")
    threshold, minimum = parameters()
    height, width = frame.shape[:2]
    x1, y1, x2, y2 = (int(value) for value in face_bbox)
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(width, x2), min(height, y2)
    if x2 - x1 < minimum or y2 - y1 < minimum:
        return result("insufficient_face")
    try:
        tensor = _tensor(frame[y1:y2, x1:x2])
        with _lock, torch.inference_mode():
            logits = _get_model()(tensor)
            if logits.numel() != 1 or not torch.isfinite(logits).all():
                raise ValueError("Invalid glasses classifier output")
            score = float(logits.sigmoid().item())
    except Exception:
        logger.warning("Glasses classifier unavailable; primary frame analysis continues")
        return result("unavailable")
    if score >= threshold:
        return result("detected", True, score)
    if score <= 1 - threshold:
        return result("not_detected", False, score)
    return result("uncertain", None, score)
