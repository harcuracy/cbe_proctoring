"""Check private VLM configuration; --live sends synthetic frames to the provider."""
import argparse
import asyncio
import base64
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import settings as service_settings
from app.services.vlm_config import settings


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Make one billable call using three synthetic blank images, without real exam data")
    args = parser.parse_args()
    config = settings()
    print(json.dumps({"provider": config.provider, "model": config.model, "enabled": config.enabled, "configured": not config.missing, "review_mode": "admin_requested", "automatic_reviews_enabled": False, "vlm_required": False, "missing": config.missing, "visual_verification_required": True, "human_decision_required": True}))
    if not args.live:
        return 0
    if config.missing:
        print("Configure the missing private environment values before the live check.")
        return 1
    import cv2
    import numpy as np
    from app.services.vlm_graph import run_graph
    from app.services.vlm_provider import ProviderError
    _, image = cv2.imencode(".jpg", np.full((240, 320, 3), 128, dtype=np.uint8))
    now = datetime.utcnow()
    packet = {
        "frames": [{"timestamp": (now + timedelta(seconds=3 * i)).isoformat() + "Z", "image_base64": base64.b64encode(image.tobytes()).decode()} for i in range(3)],
        "policy": {"shared_exam_room": True, "allow_scratch_paper": True, "allow_books": False},
        "signals": ["synthetic_connectivity_check"],
    }
    try:
        result = await run_graph(config, packet)
        print(json.dumps({"live_call_completed": True, "result": result}))
        return 0
    except ProviderError as error:
        print(json.dumps({"live_call_completed": False, "error_code": error.code}))
        return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
