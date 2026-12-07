# Floor9 administration frontend

White and sky-blue administration for studied coursework, PDF indexing, grounded
exam generation, saved exams and proctoring review. The production build contains
the admin application and the monitored learner page; demo sources are excluded.

Sign in with the institution-issued administrator access key. It stays in memory;
reload/sign-out clears credentials and private UI state. Backend authorization
controls organization access. There are no browser build secrets. This uses the
existing administrator API-key flow. Learner attempts use scoped access tokens;
platform identity/enrollment, credential delivery and grading still require integration.
See [exam delivery and monitoring](../docs/EXAM_DELIVERY.md).

## Development and verification

From the repository root:

```powershell
npm.cmd ci
npm.cmd run dev
npm.cmd run check
npm.cmd run test:frontend
npm.cmd run build
```

Vite serves http://127.0.0.1:5173 and proxies same-origin API and WebSocket calls
to the backend on port 8000. The production artifact is `frontend/dist/`.
`npm.cmd run preview --workspace frontend` previews the build locally.

[Configure the course connection](../docs/COURSE_KNOWLEDGE.md) to enable retrieval
from your external Qdrant collection. Missing integrations show setup messages.
Generated originals are saved server-side. Edits are local review drafts, which
can be exported as encrypted private `.cbedraft` files. Public JSON exports
contain only the learner-facing exam, without marking guides.

## Production hosting

Build the frontend container **from the repository root**:

```sh
docker build -f frontend/Dockerfile -t floor9-web .
docker run --rm -p 8080:80 -e BACKEND_UPSTREAM=your-private-api:8000 floor9-web
```

Connect the frontend and API through a private network. Terminate HTTPS at your
load balancer and configure backend `ALLOWED_HOSTS` for the public hostname.
Nginx serves static assets and proxies the required API/WebSocket paths on the
same origin with security headers and upload bounds. Demo routes, API docs,
metrics and source files are not proxied. HTTPS is required for camera access
and private draft encryption outside localhost. `BACKEND_UPSTREAM` is server
configuration and is never accepted from browser input.

The [AWS setup](../deploy/aws/README.md) deploys this website container alongside
the API in one private ECS task. CloudFront supplies a shared HTTPS address;
the ALB sends website pages/assets to Nginx and API/WebSocket traffic to Python.
The workflow tests and publishes both images, then checks the public site.
AWS sign-in and resource provisioning are still required. See the backend
[release requirements](../docs/OPERATIONS.md) before production use.

## Source

`index.html`: accessible structure. `src/main.js`: coursework, saved exams, editor,
proctoring and review. `src/lib/api-client.mjs`: authentication helpers, draft
crypto and speech. `src/styles/main.css`: responsive sky-blue theme.
Vite builds `index.html` and `exam.html`, including local voice model/runtime assets.
Legacy demo files remain for development regression
coverage and are excluded from `dist/`.
