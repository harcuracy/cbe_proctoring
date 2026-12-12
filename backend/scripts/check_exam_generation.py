"""Check exam AI settings; --live generates two questions from synthetic course content."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import settings as service_settings  # Load the private environment first.
from app.services.exam_generation import ExamRequest, InvalidGeneratedExam, generate_exam, settings
from app.services.vlm_provider import ProviderError


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Make one billable provider call using synthetic course material only")
    args = parser.parse_args()
    config = settings()
    print(json.dumps({"provider": config.provider, "model": config.model,
                      "enabled": config.enabled, "configured": not config.missing,
                      "missing": config.missing}))
    if not args.live:
        return 0
    if not config.enabled or config.missing:
        print("Enable exam generation and configure the private provider before the live check.")
        return 1
    request = ExamRequest(candidate_id="synthetic-connectivity-check", completed_courses=[{
        "course_id": "python-intro", "title": "Introduction to Python",
        "content": "A Python list is an ordered, mutable collection. Lists can contain duplicate values. "
                   "List indexes start at zero. The append method adds an item to the end of a list. "
                   "The len function returns the number of items in a list.",
    }], question_count=2, difficulty="easy", duration_minutes=10)
    try:
        result = await generate_exam(config, request)
    except (ProviderError, InvalidGeneratedExam) as error:
        code = error.code if isinstance(error, ProviderError) else "invalid_generated_exam"
        print(json.dumps({"live_call_completed": False, "error_code": code,
                          "provider_http_status": error.status_code if isinstance(error, ProviderError) else None}))
        return 1
    print(json.dumps({"live_call_completed": True, "question_count": len(result.exam.questions),
                      "course_ids": sorted({entry.course_id for entry in result.answer_key}),
                      "answer_key_separate": all("correct_option_index" not in question.model_dump()
                                                 for question in result.exam.questions)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
