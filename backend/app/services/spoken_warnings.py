"""Personalized spoken warnings addressing candidates by name across rule violations."""

VIOLATION_REASONS: dict[str, str] = {
    "phone_detected": "a mobile phone was detected",
    "book_detected": "a book or unauthorized study material was detected",
    "multiple_faces": "another person was detected in the camera view",
    "no_face": "your face is no longer visible in the camera view",
    "camera_obstructed": "your camera view is blocked or covered",
    "identity_mismatch": "your face could not be matched to the enrolled candidate",
    "glasses_detected": "eyewear was detected where exam rules forbid it",
    "background_audio": "speaking or background noise was detected",
    "voice": "speaking activity was detected",
    "focus": "you left the exam window or fullscreen view",
    "head_turn": "a sustained sideways head turn was detected",
    "gaze_away": "sustained gaze away from your exam screen was detected",
    "tab_switch": "you switched away from the exam tab",
    "window_minimized": "the exam window was minimized",
    "fullscreen_exit": "you exited fullscreen mode",
    "focus_lost": "the exam window lost focus",
    "clipboard_attempt": "a clipboard copy or paste attempt was detected",
    "multiple_monitors": "multiple monitors were detected",
    "split_screen": "split-screen viewing was detected",
    "devtools_attempt": "developer tools access was attempted",
}


def candidate_display_name(session) -> str:
    return (session.candidate_name or session.candidate_id or "Candidate").strip() or "Candidate"


def build_spoken_warning(session, event_type: str, *, final_warning: bool = False) -> str:
    """Build a personalized audio warning naming the candidate and warning of attempt submission."""
    name = candidate_display_name(session)
    reason = VIOLATION_REASONS.get(event_type, "a rule violation was detected")
    if final_warning:
        return (
            f"Final warning, {name}. {reason[0].upper() + reason[1:]}. "
            "Stop violating the exam rules now, or the exam engine will immediately submit your attempt on the next violation."
        )
    return (
        f"{name}, {reason}. "
        "Please stop violating the exam rules, or the exam engine will submit your attempt if you violate a rule again."
    )
