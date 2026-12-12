def _score_percentage(points: int, max_score_threshold: int = 100) -> float:
    """Express suspicious points as a percentage of the configured termination threshold."""
    threshold = max(int(max_score_threshold or 100), 1)
    return (int(points or 0) / threshold) * 100.0


def calculate_risk(points: int, max_score_threshold: int = 100) -> str:
    """Map total suspicious points to a standardized risk level scaled to max_score_threshold."""
    pct = _score_percentage(points, max_score_threshold)
    if pct >= 100:
        return "Critical"
    if pct >= 80:
        return "High"
    if pct >= 50:
        return "Medium"
    if pct >= 30:
        return "Warning"
    return "Low"


def calculate_warning_level(
    points: int, terminated: bool = False, max_score_threshold: int = 100
) -> str:
    """Map suspicious score and termination state to a scaled client warning tier."""
    pct = _score_percentage(points, max_score_threshold)
    if terminated:
        return "terminate"
    if pct >= 100:
        return "review_required"
    if pct >= 80:
        return "critical"
    if pct >= 50:
        return "strong_warning"
    if pct >= 30:
        return "warning"
    return "normal"
