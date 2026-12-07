"""Run repeatable service security regressions, without claiming field certification."""
import argparse
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))


class AuditResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.checks = []
    def addSuccess(self, test):
        super().addSuccess(test)
        self.checks.append({"id": test.id(), "passed": True})
    def addFailure(self, test, error):
        super().addFailure(test, error)
        self.checks.append({"id": test.id(), "passed": False})
    def addError(self, test, error):
        super().addError(test, error)
        self.checks.append({"id": test.id(), "passed": False})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parents[1] / "tests"))
    result = unittest.TextTestRunner(verbosity=1, resultclass=AuditResult).run(suite)
    report = {"automated_checks_passed": result.wasSuccessful(), "production_ready": False, "checks": result.testsRun, "failed": len(result.failures) + len(result.errors), "scope": "isolated SQLite AI-service regressions; no frontend, LMS, real-world accuracy, PostgreSQL/Redis capacity, or compliance certification", "remaining_release_gates": ["Representative labelled detection and identity evaluation", "Approved identity/liveness process; image uploads cannot establish camera authenticity", "Institution privacy, retention, lawful-basis and international-transfer review", "Model licensing approval", "PostgreSQL/Redis deployment, concurrent load and recovery validation"], "results": result.checks}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
