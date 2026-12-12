"""Per-session temporal reminders; movement never admits misconduct points."""
from datetime import timezone
import json
from app.schemas.api_models import effective_scoring_config

MIN_SAMPLE_SECONDS = 2
MAX_FRAME_GAP_SECONDS = 8
SIDES = {"Looking Left", "Looking Right"}


def update_movement_warning(session, analysis, now, scoring_config=None):
    config = effective_scoring_config(scoring_config)
    if not config["movement_reminder_enabled"]:
        session.movement_warning_state = None
        return None
    window = config["movement_reminder_window_seconds"]
    required = config["movement_reminder_observations"]
    cooldown = config["movement_reminder_cooldown_seconds"]
    state = json.loads(session.movement_warning_state or "{}")
    fingerprint = [required, window, cooldown]
    if state.get("config") != fingerprint:
        # Policy changes start a new observation window, preserving any cooldown.
        state = {"last_warning": state.get("last_warning")}
    timestamp = now.replace(tzinfo=timezone.utc).timestamp()
    previous = state.get("last_frame")
    if previous is not None and timestamp <= previous:
        return None
    turns = [turn for turn in state.get("turns", []) if 0 <= timestamp - turn[0] <= window]
    if previous is not None and timestamp - previous > MAX_FRAME_GAP_SECONDS:
        turns = []
    # Do not attach another foreground person's movement to this candidate.
    if analysis["face_count"] != 1 or analysis.get("camera_obstructed"):
        turns = []
    elif analysis["head_status"] in SIDES:
        side = analysis["head_status"]
        if not turns or (turns[-1][1] != side and timestamp - turns[-1][0] >= MIN_SAMPLE_SECONDS):
            turns.append([timestamp, side])
    elif analysis["head_status"] != "Straight":
        # Writing/downward movement and other orientations are separate behaviour.
        turns = []
    warning = None
    last_warning = state.get("last_warning")
    if len(turns) >= required and (last_warning is None or timestamp - last_warning >= cooldown):
        name = (session.candidate_name or session.candidate_id or "Candidate").strip() or "Candidate"
        warning = f"{name}, you have been repeatedly looking left and right. Please keep your attention on your exam and your face within the camera view."
        last_warning = timestamp
        turns = []
    session.movement_warning_state = json.dumps({"config": fingerprint, "turns": turns, "last_frame": timestamp, "last_warning": last_warning})
    return warning
