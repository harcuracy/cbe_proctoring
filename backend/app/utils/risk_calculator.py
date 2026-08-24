def calculate_risk(points: int) -> str:
    if points >= 15:
        return "High"
    elif points >= 8:
        return "Medium"
    else:
        return "Low"