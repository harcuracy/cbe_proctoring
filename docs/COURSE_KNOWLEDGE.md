# Qdrant coursework and exam generation

Floor9 reads an **external Qdrant course collection**. It does not start
Qdrant. The optional setup script below can create the source collection. All `/knowledge` endpoints require an organization
administrator key in `X-API-Key`. Never give that key to learners.

## Connection

Copy the knowledge settings from `backend/.env.example` into private
`backend/.env`. Set `COURSE_KNOWLEDGE_ENABLED=true`, `QDRANT_URL`,
`QDRANT_COLLECTION`, `QDRANT_API_KEY`, `RAG_EMBEDDING_MODEL`,
`RAG_EMBEDDING_DIMENSIONS`, and `RAG_EMBEDDING_API_KEY`. Restart the backend.

Use the **same embedding model, dimensions and preprocessing** as the source
project. Equal vector size alone does not establish model compatibility. The
collection must use cosine distance. For named dense vectors, set
`QDRANT_VECTOR_NAME`; otherwise leave it empty. An OpenAI-compatible embedding
server can be configured through `RAG_EMBEDDING_BASE_URL`. Disable
`RAG_EMBEDDING_SEND_DIMENSIONS` if that server does not accept `dimensions`.
Hosted endpoints require HTTPS; localhost HTTP is allowed in development.
The embedding key falls back to `OPENAI_API_KEY`, never to the Gemini/VLM key.
Keep all keys out of frontend build variables.

Configure and enable the text generation model separately using the existing
`EXAM_GENERATION_ENABLED`, `EXAM_GENERATION_MODEL` and provider settings.

### Gemini and a new or empty collection

Keep `GEMINI_API_KEY` and `QDRANT_API_KEY` in the private `backend/.env` file.
Set `RAG_EMBEDDING_API_KEY` to the Gemini key and use:

```dotenv
RAG_EMBEDDING_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
RAG_EMBEDDING_MODEL=gemini-embedding-001
RAG_EMBEDDING_DIMENSIONS=1536
RAG_EMBEDDING_SEND_DIMENSIONS=true
VLM_PROVIDER=gemini
VLM_MODEL=gemini-3.8-flash
VLM_API_KEY=
EXAM_GENERATION_MODEL=gemini-3.8-flash
```

Then run `python backend/scripts/setup_qdrant.py --collection ai_proctoring --model gemini-embedding-001`.
It verifies real embedding access and collection dimensions, adds the organization,
course and lesson keyword indexes, and enables local knowledge/PDF settings.
An existing collection is preserved, including an empty-string default vector name.
Never change the embedding model on populated course data without re-embedding it
into a separate collection first.

For AWS, run `python deploy/aws/update_knowledge_secret.py --profile floor9 --region us-east-1 --env-file backend/.env --include-provider-settings`
before deploying the updated ECS task definition. This merges only the selected
knowledge/provider settings and preserves admin credentials and encryption keys.
The task reads these settings from Secrets Manager; changing local `.env` alone
does not update the deployed application.

Gemini's [OpenAI compatibility API](https://ai.google.dev/gemini-api/docs/openai)
supports the REST chat and embedding endpoints used here. Model access and quota
must be checked using your own provider account.

Qdrant points need top-level payload fields:

```json
{
  "organization_id": "default",
  "course_id": "python-intro",
  "lesson_id": "lists",
  "title": "Introduction to Python",
  "text": "The actual extracted passage from the course...",
  "document_id": "source-pdf-id",
  "page": 12
}
```

Organization, course, lesson and text are required. Text must have 40–6,000
characters. Title is optional and defaults to course ID; document ID/page are
optional for existing data. Use the `QDRANT_*_KEY` settings for different
top-level field names; flatten nested payloads upstream. Add keyword indexes to
the organization, course and lesson fields in Qdrant.

Organization comes from the authenticated key: `default` for `PROCTOR_API_KEY`,
or the organization name in `PROCTOR_ADMIN_KEYS`. It is never browser supplied.
Points without this isolation metadata cannot be used.

**Coursework → Check connection** uses `GET /knowledge/status` and
`POST /knowledge/connection-check`. The check reads collection/vector settings;
it does not write data or call the embedding model. It cannot certify embedding
credentials or the model used by previously indexed vectors.

## Trusted progress and generation

### Sync lesson text without PDFs

A platform that stores lesson text can send it directly from its trusted backend.
Enable `COURSE_TEXT_INGESTION_ENABLED=true` for a collection this service may write.
The PDF flag is independent; text sync works with PDF ingestion disabled.

```http
PUT /knowledge/lessons
X-API-Key: <organization administrator key>
Content-Type: application/json

{
  "course_id": "ML101",
  "lesson_id": "ML101-01.01",
  "title": "What is Machine Learning?",
  "content": "Machine learning finds patterns in examples. A model learns from training data and is evaluated on separate examples it has not seen during training."
}
```

The response contains `document_id`, `course_id`, `lesson_id` and `chunks_indexed`.
Send the complete current lesson as plain UTF-8 text, 40-250,000 characters.
HTML, URLs and attachments are not converted or fetched. Code indentation and
source text are preserved; Windows line endings are normalized. Text sources
have no PDF page number.

This PUT replaces **all indexed sources for that organization/course/lesson**,
including prior PDFs tagged with the same lesson. Identical retries keep the same
point IDs. New embeddings and chunks are prepared before old chunks are retired;
an embedding failure leaves existing sources intact. Concurrent PDF/text writes
to the same lesson return 409 with `Retry-After`. Different lessons can sync
independently. The endpoint allows 20 sync requests per organization per minute;
429 responses include `Retry-After`.

On course publication or an edit, fetch the current lesson from the platform and
sync it. Wait for a successful response before requesting exams. The update spans
multiple Qdrant writes, so readers during an update can briefly see both revisions.
If a write or cleanup fails, retry the complete current lesson. Process events in
order per lesson and fetch the latest source rather than replaying stale text.

Syncing content does not enroll a learner or mark lessons complete. After verified
completion, separately send the full current progress document to the endpoint
below. The receiving APIs are ready for integration; installing webhook handlers
in the learning platform is a separate step.

After verifying enrollment and studied lessons, the platform backend calls:

```http
PUT /knowledge/learners/learner-123/progress
X-API-Key: <organization administrator key>
Content-Type: application/json

{"courses":[{"course_id":"python-intro","title":"Introduction to Python","lesson_ids":["lists","loops"]}]}
```

This replaces the learner's scope (up to four courses and 100 lesson IDs per
course). `{"courses":[]}` revokes scope without deleting question history.
Until your LMS is connected, authorized administrators can maintain these
records in **Coursework**. The UI cannot independently verify study completion.
Learners cannot change these records.

```http
POST /knowledge/generate-exam
X-API-Key: <organization administrator key>
Content-Type: application/json

{"candidate_id":"learner-123","course_ids":["python-intro"],"question_count":10,"difficulty":"hard","duration_minutes":30,"exam_type":"objective","focus":"Apply list and loop operations to practical problems"}
```

Retrieval applies mandatory organization/course/studied-lesson filters and checks
returned scope again locally. Up to five passages per course are considered,
within the existing 10,000-character course context limit. At least one question
per selected course is required. All four exam formats remain supported. Hard
prompts emphasize application and reasoning; academic review and calibration
are still necessary.

Supporting quotes must match an individual retrieved chunk exactly. Chunk,
lesson, document and page references are stored privately. This verifies
provenance, not logical entailment or marking quality.

The response is `{candidate_id, exam, answer_key}`. **Send only `exam` to the
assigned learner**, through your authenticated delivery backend.
`GET /knowledge/exams/{exam_id}` reopens the encrypted saved assignment and
source locations for administrators in the same organization.
`GET /knowledge/exams?candidate_id=...&limit=20&offset=0` lists summaries.

The admin UI uses background generation jobs and these persistent saved-exam endpoints. Edits are local review drafts;
the server retains the original and its reserved questions. Private `.cbedraft`
exports are encrypted with the admin key. Public JSON export is not a learner
delivery or grading system. The legacy `/exams/generate` remains a stateless
trusted-text API: **it has no Qdrant retrieval or persistent repeat protection**
and is no longer used by the admin UI.

## Retakes and history

Questions are reserved at generation, before delivery, so an interrupted download
cannot cause reuse. Exam and history are published in one transaction. A database
lease serializes generation/scope updates per organization/learner across
processes. Expired leases cannot publish results.

All previous questions and the proposed exam are compared using normalized
hashes, text similarity and cosine similarity of question embeddings. Recent
stems also guide the prompt. At most two generation calls are made. If fresh
questions cannot be produced, the API returns 409 rather than reusing questions.
The default `EXAM_QUESTION_REUSE_POLICY=learner` allows questions to be shared
across different learners. It never permits an exact normalized question to be
published again for the same learner, even after two weeks. Similar wording and
semantic matches are also rejected by the configured heuristic checks.

History survives scope changes and the proctoring retention job. It does not
reset after two weeks. Back up the database and `DATA_ENCRYPTION_KEYS` together;
do not delete history to make a retake succeed. Similarity is heuristic and must
be evaluated on your courses; it cannot guarantee detection of every paraphrase.
`EXAM_REPEAT_SIMILARITY` defaults to 0.92. Changed embedding configuration blocks
generation until history is migrated. The bounded implementation supports 5,000
reserved questions per learner, then fails closed until indexed-history support
is added. Retake eligibility, grades and a two-week cooldown belong to the
platform's attempt policy. Keep the same stable candidate ID for every retake;
creating a new identity discards the link to that learner's previous history.

## Background generation and bulk requests

The admin UI submits `POST /knowledge/generation-jobs` and polls
`GET /knowledge/generation-jobs/{job_id}`. Requests continue after a page reload;
**Saved exams → Generation requests** shows the latest requests. Repeated submission
with the same `request_key` and settings returns the same job. Reusing a key with
different settings returns 409. Use a new key for a new retake.

```json
{
  "request_key": "unique-request-learner-123-retake-2",
  "exam": {
    "candidate_id": "learner-123", "course_ids": ["python-intro"],
    "question_count": 10, "difficulty": "hard", "duration_minutes": 30,
    "exam_type": "objective"
  }
}
```

The 202 response contains `job_id`, `status`, `exam_id` and a safe error message.
States are `queued`, `running`, `completed`, `failed`. Only a completed job has
a saved exam. `GET /knowledge/generation-jobs?limit=20&offset=0` lists requests.
`POST /knowledge/generation-jobs/batch` accepts `{"items":[...]}` with 1–100 of
the objects above. Batches are atomic; the pending queue is capped at 5,000 jobs
per organization and returns 429 when full. Scope is checked on submission and
again when a worker generates the exam. No hosted generation happens in the
submission request.

`EXAM_GENERATION_WORKERS` defaults to 2, limited to 1–4 **per API process**.
Coordinate the total across replicas with provider quotas. Jobs have 10-minute
leases, an 8-minute processing deadline and up to four attempts for transient
failures with delays. Replacement workers recover expired leases. Job completion,
exam storage and question reservations commit together; an expired worker cannot
publish. Content exhaustion fails without publishing, rather than silently
substituting repeated questions. Queueing 1,000 synthetic learners is covered by
an isolated SQLite regression. This is not a throughput or concurrent exam load
certification; use PostgreSQL/Redis and measure real provider capacity before launch.

## Optional organization-wide repeat checks

This stricter mode is **not required** for learner retakes. To prevent reuse
between different learners too, set `EXAM_QUESTION_REUSE_POLICY=organization`
and `QDRANT_QUESTION_COLLECTION` to a separate collection dedicated to this
installation. Do not point it at course material. Use the same embedding model
and dimensions, and a credential authorized to write the question collection.

In Coursework, check the connection and select **Prepare organization question
history**, or call `POST /knowledge/question-index/initialize`. This explicit
operation creates the dedicated unnamed cosine-vector collection if absent,
adds keyword indexes and rebuilds the authenticated organization's mirror.
The SQL registry is backfilled from historical learner questions by migration
`0008_question_registry`. Pending batches also synchronize before generation.
Large repairs may return 503; completed batches are retained, and a generation
retry resumes pending work. Do not repeatedly initialize a large index as that
explicitly restarts the repair.

Normalized hashes have an organization-wide unique SQL constraint. Exact cosine
searches use mandatory organization/model filters, and a publication lease
serializes the final recheck and reservation across workers. Plain question
stems and learner IDs are not stored in this Qdrant collection. SQL retains
encrypted text and vectors. Unavailable, incompatible or unsynchronized indexes
block publication. If a Qdrant write succeeds but SQL publication fails, an unused
question may remain conservatively reserved in Qdrant. This favors avoiding
reuse over availability; an administrator can rebuild from authoritative SQL.
Do not delete or alter the index outside the repair process. Back up SQL and
encryption keys together; restore then rebuild before resuming strict generation.
Rewording detection remains heuristic and needs evaluation against your course
content. Enabling the learner policy permits overlap between learners again.

## Optional PDF ingestion

Leave `COURSE_PDF_UPLOAD_ENABLED=false` if the other project already ingests
PDFs. To enable this service's uploads, set it true and use a Qdrant write key.
`POST /knowledge/pdf` accepts multipart `course_id`, `lesson_id`, `title`, `file`.
Use **one lesson per PDF**, rather than labeling an entire book as studied.

Extraction runs in a disposable subprocess with a 15-second timeout. Limits:
2 MB, 100 pages, 250,000 text characters, 200 chunks, and bounded decompression.
Encrypted/malformed/textless PDFs are rejected; apply OCR upstream for scans.
Raw files are not retained. Extracted passages go to the embedding provider and
Qdrant. Question stems also go to the embedding provider for repeat checks.

Stable point IDs include organization/course/lesson/PDF digest; re-uploading the
same file is idempotent. Another file adds material and does not delete old
versions. Manage corrections, deletions, versioning and retention in the source
project. This service never automatically rebuilds/deletes the collection.

Protocol references: [Qdrant query](https://api.qdrant.tech/api-reference/search/query-points),
[Qdrant upsert](https://api.qdrant.tech/api-reference/points/upsert-points),
[OpenAI embeddings](https://developers.openai.com/api/reference/resources/embeddings/methods/create),
[pypdf extraction](https://pypdf.readthedocs.io/en/stable/user/extract-text.html).
