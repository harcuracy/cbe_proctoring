"""Evaluate labelled frames; writes aggregates only, never source photos or names."""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.ml.face_analysis import analyze_session_frame, extract_enrollment_embedding
from app.api.session_api import _decode_uploaded_image

BINARY = ("camera_obstructed", "phone_detected", "book_detected", "identity_verified")
CATEGORICAL = ("face_count", "head_status", "eye_status", "mouth_status")


def summarize(counts):
    tp, fp, tn, fn = (counts[name] for name in ("tp", "fp", "tn", "fn"))
    def ratio(a, b):
        return round(a / b, 5) if b else None
    return {**counts, "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn), "false_positive_rate": ratio(fp, fp + tn), "false_negative_rate": ratio(fn, fn + tp), "accuracy": ratio(tp + tn, tp + tn + fp + fn)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    base = args.manifest.resolve().parent
    raw = args.manifest.read_bytes()
    manifest = json.loads(raw)
    samples = manifest.get("samples", [])
    if not samples:
        parser.error("A non-empty samples list with ground-truth labels is required")
    if len(samples) > 100000:
        parser.error("Split datasets larger than 100000 samples into batches")
    binary = defaultdict(lambda: {"tp": 0, "fp": 0, "tn": 0, "fn": 0})
    categorical = defaultdict(lambda: {"correct": 0, "total": 0})
    durations = []
    fingerprint = hashlib.sha256(raw)

    def read_image(relative):
        path = (base / relative).resolve()
        if not path.is_relative_to(base):
            raise ValueError("Dataset images must remain inside the manifest directory")
        data = path.read_bytes()
        fingerprint.update(hashlib.sha256(data).digest())
        return _decode_uploaded_image(data)

    for sample in samples:
        labels = sample.get("labels", {})
        if not labels or set(labels) - set(BINARY + CATEGORICAL):
            raise ValueError("Each sample needs labels using supported detector field names")
        if any(not isinstance(labels[key], bool) for key in set(labels) & set(BINARY)):
            raise ValueError("Binary ground-truth labels must be JSON booleans")
        frame = read_image(sample["image"])
        reference = extract_enrollment_embedding(read_image(sample["reference_image"])) if sample.get("reference_image") else None
        if "identity_verified" in labels and reference is None:
            raise ValueError("Identity evaluation requires an independently verified reference_image")
        started = time.perf_counter()
        result = analyze_session_frame(frame, reference, None, {}, datetime.utcnow())
        durations.append(time.perf_counter() - started)
        cohort = str(sample.get("cohort", "unspecified"))
        for label, expected in labels.items():
            for scope in ("all", "cohort:" + cohort):
                key = scope + "/" + label
                if label in BINARY:
                    observed = bool(result[label])
                    binary[key]["tp" if observed and expected else "fp" if observed else "fn" if expected else "tn"] += 1
                else:
                    categorical[key]["total"] += 1
                    categorical[key]["correct"] += int(result[label] == expected)
    durations.sort()
    report = {"samples": len(samples), "dataset_fingerprint": fingerprint.hexdigest(), "binary_metrics": {key: summarize(value) for key, value in binary.items()}, "categorical_metrics": {key: {**value, "accuracy": value["correct"] / value["total"]} for key, value in categorical.items()}, "latency_seconds": {"p50": durations[int((len(durations) - 1) * 0.50)], "p95": durations[int((len(durations) - 1) * 0.95)], "maximum": max(durations)}, "limits": ["No liveness or anti-spoofing evaluation", "Single-frame tests do not validate sustained gaze, concurrency, or browser telemetry", "No production acceptance thresholds are implied", "Review per-cohort sample sizes and confidence intervals before drawing conclusions"]}
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Evaluated {len(samples)} labelled frames. Aggregate report: {args.output}")


if __name__ == "__main__":
    main()
