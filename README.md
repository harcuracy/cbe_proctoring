# cbe_proctoring

Floor9 - Computer-Based Examination

A white and sky-blue admin workspace backed by a FastAPI AI service. Set a separate
exam for each learner from the course material they have studied. Choose
objective, theory, coding lab or fill-in-the-gap questions, review and edit the
questions, save an encrypted private draft, and export the learner-facing exam.
The backend also provides camera analysis, proctoring sessions and human review APIs.

## Project structure

```text
frontend/       Browser interface, styles, API helpers and JavaScript tests
backend/        FastAPI application, migrations, Python tests and model artifacts
docs/           Integration contract, operations and development guide
deploy/         AWS infrastructure, deployment scripts and deployment tests
scripts/        Repository development launcher
reports/        Local generated reports (ignored)
screenshots/    UI reference images
```

- [Frontend guide](frontend/README.md)
- [Backend guide](backend/README.md)
- [Where to change code](docs/DEVELOPMENT.md)
- [API integration contract](docs/INTEGRATION.md)
- [Operations and release checks](docs/OPERATIONS.md)
- [AWS deployment](deploy/aws/README.md)

## Local setup

Use Python 3.12 and Node.js 24. From the repository root on Windows:

```powershell
py -3.12 -m venv backend/.venv
.\backend\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements.lock
.\backend\.venv\Scripts\python.exe -m pip install -r backend/requirements-dev.txt
.\backend\.venv\Scripts\python.exe backend/scripts/setup_local.py
npm install
npm run dev
```

If PowerShell blocks `npm.ps1`, use `npm.cmd` for these commands.

On macOS/Linux, create the environment with `python3.12 -m venv backend/.venv`
and use `backend/.venv/bin/python` in place of the Windows executable. For Linux
CPU deployments, use `backend/requirements-linux-cpu.lock` and the installation
instructions in the operations guide.

`npm run dev` starts the frontend at http://127.0.0.1:5173 and backend at
http://127.0.0.1:8000. API documentation is at http://127.0.0.1:8000/docs.
Use `npm run dev:backend` or `npm run dev:frontend` to start either separately.
The backend can serve the local interface directly at
http://127.0.0.1:8000/test-ui/ without a frontend build.

### Connect real coursework

Sign in with your institution's administrator access key. Use **Coursework** to
record studied lessons and **Exam studio** to generate grounded exams. Reopen
originals in **Saved exams**. Demo and developer controls are excluded from the
production UI. See [Qdrant integration](docs/COURSE_KNOWLEDGE.md) for external
connection settings and the [frontend hosting guide](frontend/README.md).


## Checks

To try each endpoint in Postman or Swagger, see the
[endpoint testing guide](docs/api/TEST_ENDPOINTS.md). Import the included Postman
collection and environment; credentials are intentionally empty. Run
`backend/scripts/check_endpoints.py --output reports/endpoint-coverage.json`
with the backend Python environment for isolated HTTP/WebSocket coverage.

```powershell
npm run check
npm run test:frontend
npm run build
cd backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The frontend build goes to `frontend/dist/`. The backend image builds separately:
`docker build -t floor9-backend backend`.

## Current scope

The administrator application supports trusted study-scope records, external
Qdrant retrieval, PDF indexing and persistent encrypted exam assignments with
learner question history. Controlled learner attempts now support preflight checks,
voice/focus limits, autosave and submission at `/exam.html`. Learner accounts,
enrollment verification, credential delivery and grading still need platform integration.
Administrators can record studied lessons until automated LMS sync is connected.
Save shared monitoring defaults in **Exam rules**. Generate/review an exam, then
use **Saved exams → Issue exam** to inherit those rules or override this exam's
policy and obtain candidate access. See [exam delivery](docs/EXAM_DELIVERY.md).

Generated exams keep marking data separate from learner questions. The private
`.cbedraft` file is encrypted with the admin key and needs the same key to reopen;
keep that key available before rotating it. Export learner exam contains only
public exam data. No programming submissions are executed by this service.

AI visual proctoring flags support human review. Explicit attempt policies can
close an attempt at configured voice/focus limits or monitoring loss, without
automatically grading or declaring misconduct. Movement observations and camera gaps add no points. See the API
contract and operations guide for capabilities, configuration and release gates.
