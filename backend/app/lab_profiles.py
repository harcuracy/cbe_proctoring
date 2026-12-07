"""Versioned assessment contracts. AI never supplies executable grading commands."""
import csv
import io
import json
import random

PROFILE = "mlops-pipeline-v1"
REQUIREMENTS = [
    "Code data validation, linear-regression training and evaluation from CSV columns x,y.",
    "Version and register the trained JSON model, and gate release on test mean squared error.",
    "Deploy a local HTTP prediction service with health and request metrics.",
    "Implement rollback to the supplied baseline and promotion back to the trained model.",
    "Make the entire workflow reproducible with bash pipeline.sh and handle failed stages.",
]
CHECKS = [("pipeline", "Pipeline completes successfully", 10),
          ("source", "All pipeline stages are implemented as project files", 10),
          ("model", "Training learns the supplied data", 15),
          ("evaluation", "Evaluation records valid test metrics", 10),
          ("release", "A versioned model is registered and served", 15),
          ("prediction", "The deployed endpoint predicts unseen inputs", 20),
          ("monitoring", "Request monitoring reflects actual traffic", 10),
          ("rollback", "Rollback switches the active model and its predictions", 10)]

README = """# MLOps production pipeline assessment — v1

Implement all stages, using Python 3.12, bash and the standard library available
in this lab. There is no package download, cloud account, Docker socket or
internet access inside the workspace. Deployment means a working local service
in this practice environment. Infrastructure/cloud deployment is not assessed.

Run the complete workflow with: bash pipeline.sh
Your pipeline must start serve.py in the background on 127.0.0.1:8080, redirect
its logs, and exit after the deployment is healthy. Each command gets a fresh
container; repository files persist, running processes do not. Use one command
or pipeline.sh for stages which need to share a live service.

Required source files: pipeline.sh, train.py, evaluate.py, serve.py, monitor.py,
rollback.py. Add configuration, tests and supporting files as needed. Handle
invalid data and failed evaluation: do not promote a failing model.

Input: data/train.csv and data/test.csv contain numeric x,y rows. Fit y = slope*x
+ intercept. Assessment checks supply different data; never hardcode coefficients.

Artifacts:
- artifacts/model.json: {"slope": number, "intercept": number, "version": string}
- artifacts/metrics.json: {"mse": number, "samples": integer}
- artifacts/registry.json: {"versions": ["baseline", "your-version"]}
The baseline is slope=0, intercept=0, version="baseline". Evaluate on test.csv.
Require MSE <= 0.05 for release; registry versions must include the model version.

Service contract (JSON responses, HTTP 200 for success):
- GET /health -> {"status":"ok", "version":"active-version"}
- GET /predict?x=NUMBER -> {"prediction":NUMBER, "version":"active-version"}
- GET /metrics -> {"requests":INTEGER}; count prediction requests, including errors.
- POST /rollback -> switch to baseline; respond {"version":"baseline"}
- POST /promote -> restore the evaluated trained model; respond {"version":"..."}

Implement monitoring and rollback scripts as usable commands against the service.
During assessment, functional probes verify serving, request counts and rollback.
Checks are provisional evidence for the reviewer, not an automatic certificate.
"""


def dataset(seed):
    rng = random.Random(seed)
    slope, intercept = rng.randint(2, 18) / 2, rng.randint(-8, 8)
    files = []
    for name, values in (("train", range(-12, 13)), ("test", [i + .25 for i in range(-6, 7)])):
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(["x", "y"])
        writer.writerows((x, slope * x + intercept) for x in values)
        files.append({"path": f"data/{name}.csv", "content": output.getvalue(), "encoding": "utf8"})
    return files, slope, intercept


def starter_files(seed):
    files, _, _ = dataset(seed)
    files += [{"path": "README.md", "content": README, "encoding": "utf8"},
              {"path": "pipeline.sh", "content": "#!/bin/bash\nset -euo pipefail\n# Implement validation, training, evaluation, registration and deployment.\nexit 1\n", "encoding": "utf8"}]
    for stage in ("train", "evaluate", "serve", "monitor", "rollback"):
        files.append({"path": stage + ".py", "content": f'"""Implement the {stage} stage described in README.md."""\nraise NotImplementedError("Implement this pipeline stage")\n', "encoding": "utf8"})
    return files


def grade(result, slope, intercept):
    """Only bounded JSON and numeric evidence is read here; candidate code never runs on this host."""
    def document(path):
        try:
            file = next(item for item in result["files"] if item["path"] == path and item.get("encoding") == "utf8")
            value = json.loads(file["content"])
            return value if isinstance(value, dict) else {}
        except (StopIteration, KeyError, ValueError, TypeError):
            return {}
    def numeric(value):
        import math
        return type(value) in (int, float) and math.isfinite(value)
    model, metrics, registry = (document("artifacts/" + name + ".json") for name in ("model", "metrics", "registry"))
    probes = result.get("probes", {})
    health, after = probes.get("health", {}), probes.get("after_rollback", {})
    version = model.get("version")
    predictions = probes.get("predictions", [])
    learned = all(numeric(model.get(key)) and abs(model[key] - expected) < .01 for key, expected in (("slope", slope), ("intercept", intercept)))
    values = {
        "pipeline": result.get("exit_code") == 0 and not result.get("timed_out"),
        "source": all(any(file["path"] == name and len(file["content"].strip()) > 30 for file in result.get("files", []))
                      for name in ("pipeline.sh", "train.py", "evaluate.py", "serve.py", "monitor.py", "rollback.py")),
        "model": learned,
        "evaluation": learned and numeric(metrics.get("mse")) and 0 <= metrics["mse"] <= .05 and metrics.get("samples") == 13,
        "release": isinstance(version, str) and bool(version) and version != "baseline" and version in registry.get("versions", [])
                   and health.get("status") == "ok" and health.get("version") == version,
        "prediction": len(predictions) == 3 and all(numeric(item.get("prediction")) and
            abs(item["prediction"] - (slope * x + intercept)) < .02 and item.get("version") == version
            for x, item in zip((1.125, -3.75, 8.5), predictions)),
        "monitoring": type(probes.get("requests_before")) is int and type(probes.get("requests_after")) is int
                      and probes["requests_after"] >= probes["requests_before"] + 3,
        "rollback": after.get("version") == "baseline" and numeric(probes.get("baseline_prediction", {}).get("prediction"))
                    and abs(probes["baseline_prediction"]["prediction"]) < .001
                    and probes.get("restored", {}).get("version") == version,
    }
    checks = [{"id": key, "name": name, "passed": bool(values[key]), "points": points if values[key] else 0,
               "maximum_points": points} for key, name, points in CHECKS]
    return {"checks": checks, "points": sum(item["points"] for item in checks), "maximum_points": 100,
            "review_required": True, "profile": PROFILE}
