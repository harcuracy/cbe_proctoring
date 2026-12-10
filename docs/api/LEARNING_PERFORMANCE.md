# Learning performance API

This contract supports your own learner results page. Marks come from saved exam
answers and reviewed academic grades. Camera observations and proctoring points
never reduce academic marks. This feature makes no additional hosted AI calls.

## 1. Sync the course structure

Call `PUT /knowledge/courses/{course_id}/curriculum` from your trusted LMS server
with `X-API-Key`. Example body:

```json
{
  "expected_version": 0,
  "course_title": "Machine Learning with Python",
  "review_below_percent": 70,
  "minimum_questions": 3,
  "modules": [
    {
      "module_id": "model-evaluation",
      "title": "Model evaluation",
      "lessons": [
        {
          "lesson_id": "precision-recall",
          "title": "Precision and recall",
          "learning_url": "https://learning.example/courses/ml101/lessons/precision-recall"
        }
      ]
    }
  ]
}
```

The response is `{course_id, version, updated_at, curriculum}`. Fetch it with
`GET /knowledge/courses/{course_id}/curriculum` when editing. PUT replaces the
whole catalog: send the returned `version` as the next `expected_version`.
Stale writes return 409. A course has at most 200 modules and 2000 lessons;
each module has 1–100 lessons. Module IDs and lesson IDs are unique within a
course, scoped to the authenticated organization. Reuse the same lesson IDs
that you use for content ingestion and verified learner progress.

Lesson URLs are optional absolute HTTPS URLs without embedded credentials.
Use stable learning links, not signed URLs with temporary access tokens.
The service stores these links; it does not fetch them or grant LMS access.

Sync this metadata when course structure changes. Separately index lesson text
through `PUT /knowledge/lessons` (or the existing PDF ingestion route), and
sync learner scope through `PUT /knowledge/learners/{candidate_id}/progress`.
A curriculum does not replace lesson content, enrollment or progress verification.

## 2. Generate and deliver the exam

Use the existing knowledge generation/job endpoints, review the assignment and
issue the exam. The backend freezes the catalog version and the trusted
question → source lesson → module relationship into the saved exam. No model
is asked to invent module IDs. Course edits later affect newly generated exams.

Missing catalogs, unknown lessons and older exams without a snapshot leave
questions unmapped. Quotes found in multiple source lessons are marked
`ambiguous_source`, rather than assigning one module arbitrarily. These questions
still count towards overall marks, but not a module claim. The mapping identifies
the recorded source lesson; it is not proof of comprehensive topic coverage.

Retrieval and generation do not guarantee questions from every module or every
lesson. A module without a question appears as `not_assessed` when its catalog
was included in the snapshot. Courses without any snapshot have no module rows.

## 3. Read performance after closure

Your server calls `GET /exam-attempts/{attempt_id}/performance` with `X-API-Key`.
The route returns 409 while ready/active, 404 for an unknown or other-organization
attempt, and 401 for missing/invalid administrator credentials. Candidate session
tokens and phone tokens do not authorize it. Your platform must authenticate the
learner and verify the returned `candidate_id` before forwarding the report.

The typed `PerformanceReport` contains:

| Field | Meaning |
|---|---|
| `attempt_id`, `exam_id`, `candidate_id` | Assignment and learner identity. |
| `attempt_status`, `ended_reason` | Whether/how the attempt ended. No misconduct verdict is inferred. |
| `result_status` | `complete`, `pending_grading` or `not_completed`. |
| `grade_revision`, `graded_at` | Revision/time of reviewed grade replacement. Initially 0/null, including fully automatic results. |
| `overall` | Counts, earned/possible marks and percentage for the whole exam. |
| `modules` | Course/module IDs, frozen names/version/settings, score summary, evidence status and lesson breakdown with learning links. |
| `unmapped` | Score summary for questions with no reliable module assignment; already included in `overall`. |
| `questions` | Question IDs, type, course/module/lesson IDs, mapping status, possible/earned points, grading status, outcome and optional reviewed feedback. |
| `recommendations` | Modules needing review, ordered by lowest percentage, with links to assessed lessons where marks were lost. |

Every score summary has `question_count`, `answered_count`, `graded_count`,
`earned_points`, `possible_points`, `graded_possible_points` and `score_percent`.
Points are weighted: **100 × earned points / possible points**, not the average
of question or module percentages. Pending marks are not treated as wrong:
`score_percent` is null until all questions in that group are graded and the
attempt was submitted or timed out. `earned_points` is the known subtotal while
grading is pending. Display null as “Awaiting grading,” not 0%.

For submitted/timed-out exams, unanswered questions receive zero marks. A stopped
or expired attempt has `result_status: not_completed`, null percentages and no
revisit recommendations; do not present it as a finalized learning assessment.
Automatic threshold submission has the existing submitted status and is marked
from its saved answers without subtracting proctoring points. Proctoring review
and your platform's result-release decision remain separate.

The module/lesson `status` values are:

| Status | Display guidance |
|---|---|
| `not_assessed` | No questions assessed this area. Do not display a failure. |
| `incomplete_attempt` | Attempt did not reach submitted/timed-out completion. |
| `pending_grading` | Answered written/coding questions need marks. |
| `limited_evidence` | Fewer questions than the frozen `minimum_questions` setting. Show marks without a strong proficiency claim. |
| `review_recommended` | Enough questions and weighted marks below the frozen threshold. Show revisit links. |
| `on_track` | Enough questions and marks at/above the threshold. Does not certify mastery of all course content. |

The defaults are 70% and 3 questions, configurable in the course catalog before
generation. Module and lesson statuses each use the questions for that group.
These settings are recommendation criteria, not an exam pass mark or a retake
authorization policy. Use question-level evidence cautiously on small exams.

## 4. Supply reviewed theory/coding grades

Objective questions use their private correct option index. Fill-in-gap answers
use exact matching against accepted answers after Unicode NFKC normalization,
outer-whitespace trimming and case folding. No fuzzy/AI grading is performed.

Answered theory and coding questions remain pending. Your authorized grader or
isolated grading service reads the private rubric on the server, then calls
`PUT /exam-attempts/{attempt_id}/grades` with `X-API-Key`:

```json
{
  "expected_revision": 0,
  "grades": [
    {
      "question_id": "the-actual-question-id",
      "earned_points": 0.5,
      "feedback": "Explain how you would choose the evaluation metric."
    }
  ]
}
```

The endpoint returns the updated `PerformanceReport`. Marks must be finite,
nonnegative, have at most two decimal places and not exceed that question's
possible points. Only answered theory/coding questions in that attempt can be
graded. The service never executes submitted code or calls a model to grade it.

This is **full replacement** of reviewed grades, not a patch. Preserve existing
grades in the request when adding another one; omitted answered questions become
pending again. An empty list withdraws all reviewed marks. Use the latest
`grade_revision` as `expected_revision`; stale/concurrent writes return 409.
Reread before retrying a write whose outcome is unknown. Writes are audited
without copying answer text or feedback into the audit entry.

Feedback is learner-visible, so supply appropriate comments without private tests,
reference solutions or answer keys. Render text safely in your frontend. The
report itself excludes answer keys, reference answers, source quotes and submitted
answer text. Do not substitute the private `/knowledge/exams/{exam_id}` response.

## 5. Build the learner page and retake flow

Show overall marks, a module table, pending/limited-evidence labels, and a short
“Revisit these lessons” list from `recommendations`. Your platform controls when
to release results and whether the learner may retake. There is no frontend page
or LMS authentication built into these endpoints.

When grading is pending, poll through your server with backoff, or refresh after
your grader writes results. There are no webhooks. Completed reports are computed
on read from frozen exam data and the latest reviewed marks; they do not need
continuous polling. Other platform staff changing reviewed marks can revise them.

For a retake, verify the learner's eligibility/progress in your LMS, generate a
fresh exam using the existing non-repeat question safeguards, then issue that new
exam. Keep the previous attempt/report. A lesson link click alone does not prove
relearning, and the backend does not automatically unlock or issue a retake.

Catalogs, frozen mappings and reviewed grades are encrypted with the existing
data-encryption keys. Grades and reports follow retained controlled attempts,
not the proctoring-session cleanup timer. The authorized platform server can read
results after that session has been removed. See [DATA_HANDLING.md](DATA_HANDLING.md)
for retention decisions and the absence of a candidate-wide erasure endpoint.
