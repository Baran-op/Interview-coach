# PLAN-improvement.md: review of three user-reported problems

A team of review agents wrote this: a researcher/designer, a critic arguing against each idea, and a judge who
checked the disputed claims in the code and ruled. Steps 1-8 of the build order are built on branch `improvement` by three parallel agent tracks (backend stations,
backend own questions, frontend) and merged; they are unit-tested and type-checked but not yet run in a browser or
against Claude. Steps 9-10 are not started.

## The three problems

1. **Your own questions only work in Drill.** In the real interview you can't make the interviewer ask a question you choose.
2. **Station interviews get feedback per station, not per question.** A doctor ran a 2-station interview and got one
   feedback block per station, with no feedback on each question in it.
3. **No Claude assistant inside the app.** Claude runs the interviewer, but there is no chat panel that can operate
   or edit the app.

## Findings (checked in code)

- **#1.** The Brief already has an editable `likely_questions` list (up to 15, `brief.py:369`).
  - `render_context` passes only the first 8 to the interviewer (`brief.py:427`), labelled "Question ideas (not a script; use your judgement)".
  - Neither script has a slot for questions you require. `POST /sessions` only takes `pack_id`.
  - Drill's own-question box (`Drill.tsx:331`) is never saved as a list.
- **#2 root cause.** `brief.entries_rule` (`brief.py:498-506`) tells the report to make *one entry per station*, folding the
  scenario, follow-ups and answers into it. This is by design, not a glitch.
- **#2 bug (fix whatever else is decided).** `MIN_SCORED_ANSWERS = 3` (`db.py:625`), so every 1- or 2-station interview is
  marked partial. Partial sessions are dropped from:
  - History trends (`History.tsx:144, 398`)
  - Review comparisons (`Review.tsx:60`)
  - `pack_report_history` (`db.py:729`), so the next interviewer and `{previous_fixes}` never see the doctor's sessions.
- **#3.** It is possible. `claude-agent-sdk` 0.2.172 supports in-process MCP tools (`create_sdk_mcp_server`, `tool`),
  `can_use_tool` and hooks. Today every Claude call is tool-less (`tools=[]`, `setting_sources=[]`), except research,
  which uses web tools.

## Judge's rulings

### 1. Your own questions: a separate `my_questions` list in the pack options

A must-ask flag on `likely_questions` was rejected, for three reasons:
- Claude writes that list, and Regenerate rebuilds it (`brief.py:641-650`), which would wipe your questions.
- Packs with no brief have no such list.
- One stored list can feed both the interview and Drill.

How it works:
- **Shape:** `options.my_questions = [{text, mode: must|may, category?, station?}]`.
  - At most 5 must-ask questions.
  - `station` is required for stations packs.
  - Kept out of `rubric_of`, `criteria_hash` and `source_hash`, so editing the list never freezes the rubric or makes the brief stale.
- **Prompt:** a new `{my_questions}` slot in `script_conversation.txt` and `script_stations.txt`. It renders as empty when
  unused, so existing goldens stay byte-identical.
- **Tagging:** the interviewer tags the turn with `[mine N]`. `parse_tags` strips it, as it does `[station N]`, and it is
  stored on the turn. The report marks the entry `custom` locally, not by asking Claude.
- **Scoring:** custom answers are scored and shown with a "Yours" badge. They are left out of `overall_score`, trends and
  the history block, because you knew those questions in advance.
  - This also settles the clash with "don't repeat a question that scored 4+" (`brain.py:207`).
  - A session where every answer is custom is marked partial.
- **Ask me this next:** `POST /sessions/{id}/queue`, added to the next message to Claude the same way as the hidden time
  note (`main.py:976`). It never enters the transcript.

### 2. Stations: keep the station as the scored unit, add unscored per-question `parts`

- **Why:** real MMI, OSCE and UK specialty interviews score per station (St George's MMI, UEA, HEE ST3).
- **What not to do:** replacing station entries with per-question entries would change what `overall_score` means under
  the same `criteria_hash`. Old and new reports would then be compared as if they were alike, with no warning (the critic's objection).
- **Design:**
  - Each station entry keeps its scores.
  - A new `parts: [{question_turn, question, answer_summary, tips (1-2), better_answer (60-100 words)}]` field is added
    to the stations schema only. It is capped at 6 per station and 18 in total.
  - Review groups the parts under each station and adds a **Final result** card with the overall score and each station's score.
- **Rejected for now:** a `global_rating` field. It would be a score outside `criteria_hash`.
- **Cost:** still one Claude request per report, with about 2-3k more output tokens for 2 stations.

**Partial rule:**
```
expected  = len(stations) from sessions.brief_json if format.kind == "stations" else None
threshold = min(MIN_SCORED_ANSWERS, expected) if expected else MIN_SCORED_ANSWERS
partial   = scored is not None and scored < threshold   # scored counts non-custom entries
```
So 2 of 2 stations is not partial, and 1 of 2 is partial. No migration is needed, because the brief snapshot already exists.

### 3. In-app assistant: not now, and never as "take over the whole app"

What rules it out:
- Pasted job descriptions, CVs and web research could carry instructions that steer an agent with write access (prompt injection).
- Briefs are overwritten in place (`db.py:459-468`), so there is no undo.
- Each chat message uses requests from your Claude plan.
- Changing the app itself is what Claude Code in this repo already does, with git as undo.

What would be acceptable later:
- **Phase A:** a read-only Q&A panel ("why did Q3 score 2?"). Claude gets no built-in tools and only app read tools.
- **Phase B:** suggested edits shown as a diff and applied with a click.
  - Needs brief version history first.
  - Must never send `fresh_start` or `replace_criteria`, delete anything, touch scores or transcripts, or run during a live interview.
- **Dropped:** a navigate tool, which adds little.

(Correction to the critic: the existing routes do enforce the freeze. An agent could only get past it by sending the
override flags itself, so the rule is to never give it those flags.)

## Build order (one commit per step)

1. [x] **Partial threshold fix** (`db.is_partial(scored, expected)`).
   - Tests: 2/2 stations not partial; 1/2 partial; conversation with 2 answers partial; with 3, not.
   - A 2-station session appears in History trends and `pack_report_history`.
2. [x] **Stations `parts`:** the schema, the `clean` caps and the `entries_rule` text.
   - Add a new stations golden. Default and conversation goldens stay unchanged.
   - `overall_score` still averages over stations.
3. [x] **Review:** station grouping, parts and the Final result card.
   - `tsc -b` and the build pass. Older reports without parts render as before.
4. [x] **`my_questions` in pack options and on Setup,** with a validator. An old pack loads with `[]`.
5. [x] **`{my_questions}` slot, `[mine N]` tag, the turn's `mine` field.**
   - Goldens are byte-identical when the list is empty. The tag is stripped from speech.
6. [x] **Custom answers marked locally and left out of `overall_score`, trends and the history block,** plus the "Yours" badge.
7. [x] **Drill lists `my_questions`** (source `mine`).
8. [x] **Ask-next queue.** The text reaches Claude on the next turn only, is never stored in turns, and the route returns 409
   once the session has ended.
9. *(Later)* Brief version history and Undo on the Brief page.
10. [x] **Assistant** — built wider than Phase A at the user's request ("with guard rails, such as no deleting"): reads
    everything, edits packs, materials, own questions and brief fields, opens pages. No delete tool, no
    report/score writes, frozen rubrics stay frozen, no built-in tools, no edits during a live interview; every edit is
    a recorded change that is proposed (Apply/Discard) unless auto-apply is on, and can be undone (`backend/assistant.py`).

After each step, update CLAUDE.md and README as the standing rules say.
