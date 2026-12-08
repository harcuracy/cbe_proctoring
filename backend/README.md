# CBE backend

FastAPI service for course-grounded exam generation and AI proctoring.

The admin UI now uses persistent Qdrant-based generation, trusted study scope and
learner question history. See [course knowledge setup](../docs/COURSE_KNOWLEDGE.md)
for external collection settings, payload mappings, PDF ingestion and retake checks.

```text
app/             API routes, schemas, generation, proctoring and persistence
alembic/         Versioned database migrations
scripts/         Local setup, evaluation and operational checks
tests/           Isolated API, security and model behavior regressions
openapi.json     Exported API contract
requirements*    Python requirements and reproducible dependency locks
Dockerfile       Backend-only Linux CPU image
```

Local `.env`, `.venv`, database, evidence, backups and logs are private runtime
files, excluded from Git. They were preserved when the service moved here.
Model weights and their checksum remain beside the service configuration.

Windows uses the existing MediaPipe 0.10.14 lock. The Linux CPU lock uses
MediaPipe 0.10.21, which provides a Python 3.12 Linux wheel with the FaceMesh
API required by this service. Regenerate Linux locks for glibc 2.28 or later;
the Debian-based image satisfies that platform requirement.

See the root [README](../README.md) for setup and start commands,
[operations guide](../docs/OPERATIONS.md) for configuration/deployment,
and [integration guide](../docs/INTEGRATION.md) for the API contract.

From this folder, run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The browser interface is maintained in `../frontend/`. Development asset routes
serve an explicit allowlist from that folder; secrets and runtime data are never
served. Production images contain the backend only.
