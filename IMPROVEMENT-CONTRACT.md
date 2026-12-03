# Shared contract for the PLAN-improvement.md build (three parallel tracks)

Read PLAN-improvement.md first. All three tracks code against this contract exactly.

## Data shapes

- **Pack options**
  - `options.my_questions: [{ "text": str (1-300 chars), "mode": "must" | "may", "category": str | null, "station": str | null }]`
  - Default `[]`. At most 10 items in total, and at most 5 with mode `must`.
  - `station` is a station key from the pack's brief. It is required when the pack's brief is a stations brief, and null otherwise.
  - `options.my_questions_in_order: bool` (default false): ask the must-ask questions in list order.
- **Turns**
  - New nullable integer column `turns.mine`: the 1-based `my_questions` index that the interviewer tagged `[mine N]` on that turn.
- **Report answer entry**
  - A stations report may carry `"parts": [{ "question_turn": int | null, "question": str, "answer_summary": str, "tips": [str], "better_answer": str }]`.
    - Parts have no scores.
    - At most 6 per station and 18 per report.
  - An answer to one of the user's questions carries `"custom": true`, and `"mine": N` where N is the 1-based index.
    - The backend sets both locally from `turns.mine` of the entry's `question_turn`.
    - Custom entries are scored as normal.
    - Custom entries are left out of `overall_score`, the `by_category` trends, `pack_report_history` and the partial count.
    - If every entry is custom, `overall_score` uses all entries and the session is partial.
- **Partial rule**
  - `db.is_partial(scored, expected=None)`.
  - `expected` is the number of stations in the session's `brief_json` snapshot when its `format.kind` is `"stations"`, else None.
  - `threshold = min(MIN_SCORED_ANSWERS, expected) if expected else MIN_SCORED_ANSWERS`.
  - The `partial` field in API responses keeps its name and meaning.
- **Drill question list**
  - `my_questions` appear first, with `"source": "mine"`, the question's `category`, and `"mode"`.

## Route

- `POST /sessions/{id}/queue`
  - Body: `{ "text": str (1-300 chars) }`.
  - Response: `{ "queued": true }`.
  - Status codes: 404 for an unknown or not-live session; 409 once the session has ended.
- The queued text is placed in front of the next candidate message sent to Claude, after the time note, as:
  `(Candidate's request: ask this as your next main question, in your own words: <text>)`
  - Only the next turn gets it.
  - It is never stored in `turns`.
  - It is one string held on `LiveSession`; a new queue replaces it.

## Rules for every track

- Work only in your own worktree. Commit there (small commits, message ends with the Co-Authored-By trailer
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`). **Never push, never touch `main`.**
- Do NOT edit CLAUDE.md, README.md, PLAN-*.md or this file. List the doc changes you would make in your final report.
- Golden prompts in `backend/tests/golden/` must stay byte-identical for the existing fixtures. Add new goldens only on purpose.
- Backend: `python3 -m pytest backend/tests -q` must pass (the baseline is 256 passed). Python dependencies are already installed globally.
- Frontend: in your worktree run `cd frontend && npm ci --silent && npx tsc -b && npx vite build`.
- Follow CLAUDE.md conventions: a monochrome UI, `<Dropdown>` instead of `<select>`, `<details className="disclosure">`
  for collapsibles, one primary button per screen.
