"""The in-app assistant (PLAN-improvement step 10): a chat panel backed by Claude with the app's own tools.

Guard rails, all enforced here, never left to the prompt:
- No built-in Claude Code tools (`tools=[]`, `setting_sources=[]`, a deny-all `can_use_tool` for anything off the
  list): no shell, no files, no web. Only the in-process `app` tools below exist.
- No deleting: there is no delete tool. Edits add or change; a material's text can't be emptied and the
  material and own-question lists can't shrink.
- Never writes reports, scores, turns, transcripts, recordings or drill attempts; it can only read them.
- Never unfreezes a rubric: a brief edit that changes the criteria or categories of a pack with a scored session
  is refused (there is no `fresh_start` / `replace_criteria` here).
- No changes to a pack with a live interview.
- Every edit is a recorded change (`assistant_changes`: before and after snapshots). By default it is only
  proposed and the user clicks Apply; with `auto_apply` it is applied at once. Either way it can be undone while
  the pack still matches what the change left.
- Materials, reports and transcripts reach Claude as tool results, and the system prompt says they are data, not
  instructions (pasted documents and web research are an injection source).

Pure helpers (`pack_snapshot`, `diff`, `edit_*`, `allowed_route`) are unit-tested; `run` needs Claude.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from . import brief as brief_mod
from . import db, materials

PROMPTS_DIR = Path(__file__).parent / "prompts"
MAX_TURNS = 12              # model turns per message (each tool round trip is one)
MAX_MESSAGES = 20           # conversation turns sent back with each message
MAX_MESSAGE_CHARS = 4000
MAX_TOOL_CHARS = 30_000     # one tool result
MAX_MATERIAL_CHARS = 8_000  # one material's text in get_pack
DIFF_CHARS = 600

KINDS = ("pack", "brief")
STATUSES = ("proposed", "applied", "discarded", "undone")
MATERIAL_KINDS = ("job", "candidate", "organisation", "format", "other")
OPTION_FIELDS = {
    "interview_type": {"type": "string", "enum": ["behavioural", "technical", "mixed", "case", "roleplay"]},
    "stage": {"type": "string", "enum": ["screen", "full", "final"]},
    "num_questions": {"type": "integer", "minimum": 1, "maximum": 20},
    "minutes": {"type": ["integer", "null"], "minimum": 5, "maximum": 120},
    "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"]},
    "style": {"type": "string", "enum": ["friendly", "neutral", "tough"]},
    "interviewer_name": {"type": "string", "minLength": 1, "maxLength": 40},
    "my_questions_in_order": {"type": "boolean"},
}
BRIEF_FIELDS = ("field", "role", "organisation", "level", "format", "criteria", "categories", "competencies",
                "likely_questions", "probes", "facts", "candidate_summary", "candidate_facts", "assumptions")
BUILTIN_TOOLS = ["Bash", "Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "LS", "WebFetch", "WebSearch",
                 "NotebookEdit", "Task", "Agent", "TodoWrite", "KillShell", "BashOutput"]

# Pages the assistant may open (mirrored in frontend/src/components/Assistant.tsx).
ROUTE_RE = re.compile(
    r"^#/(?:|new|history|edit/[\w-]+|brief/[\w-]+|prep/[\w-]+|drill/[\w-]+(?:\?q=[^#&]{1,400})?"
    r"|review/[\w-]+(?:\?tab=(?:answers|recording|voice)(?:&q=\d{1,3})?)?)$")


class ChangeError(ValueError):
    """A change that can't be made; the message is shown to the user (or returned to Claude)."""


@dataclass
class Env:
    """What the assistant needs from main.py: `validate_pack(snapshot, pack_id) -> data` (raises ValueError with a
    readable message, the same checks as PUT /packs) and `is_live(pack_id)`."""
    validate_pack: Callable[[dict, str], dict]
    is_live: Callable[[str], bool]


# ------------------------------------------------------------------ pure --- #

def allowed_route(route: str) -> bool:
    return bool(ROUTE_RE.match(route or ""))


def pack_snapshot(pack: dict) -> dict:
    """The editable part of a pack, in the shape PUT /packs takes (materials as a list)."""
    return {
        "title": pack.get("title") or "",
        "role": pack.get("role") or "",
        "company": pack.get("company") or "",
        "options": dict(pack.get("options") or {}),
        "materials": [{"name": m["name"], "kind": m["kind"], "source": m.get("source") or "paste", "text": m["text"]}
                      for m in db.pack_materials(pack)],
    }


def normalised_pack(data: dict) -> dict:
    """A validated pack (`validate_pack`'s output) as a snapshot, so later comparisons match what was written."""
    return {
        "title": data["title"], "role": data.get("role") or "", "company": data.get("company") or "",
        "options": data["options"],
        "materials": [{"name": m["name"], "kind": m["kind"], "source": m["source"], "text": m["text"]}
                      for m in data["materials"]],
    }


def _short(v: Any) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= DIFF_CHARS else s[:DIFF_CHARS] + "…"


def diff(kind: str, before: dict, after: dict) -> list[dict]:
    """What changed, as readable rows {field, before, after}."""
    rows = []
    if kind == "pack":
        for k in ("title", "role", "company"):
            if before.get(k) != after.get(k):
                rows.append({"field": k.capitalize(), "before": _short(before.get(k) or ""), "after": _short(after.get(k) or "")})
        bo, ao = before.get("options") or {}, after.get("options") or {}
        for k in sorted(set(bo) | set(ao)):
            if bo.get(k) != ao.get(k):
                label = "My questions" if k == "my_questions" else k.replace("_", " ").capitalize()
                rows.append({"field": label, "before": _short(bo.get(k)), "after": _short(ao.get(k))})
        bm, am = before.get("materials") or [], after.get("materials") or []
        for i in range(max(len(bm), len(am))):
            b, a = (bm[i] if i < len(bm) else None), (am[i] if i < len(am) else None)
            if b != a:
                name = (a or b)["name"]
                rows.append({"field": f"Material {i + 1}: {name}", "before": _short(b["text"]) if b else "(new)",
                             "after": _short(a["text"]) if a else ""})
    else:
        for k in BRIEF_FIELDS:
            if before.get(k) != after.get(k):
                rows.append({"field": f"Brief: {k.replace('_', ' ')}", "before": _short(before.get(k)),
                             "after": _short(after.get(k))})
    return rows


def edit_details(snap: dict, args: dict) -> dict:
    out = json.loads(json.dumps(snap))
    for k in ("title", "role", "company"):
        if k in args and args[k] is not None:
            out[k] = str(args[k]).strip()
    if not out["title"]:
        raise ChangeError("A pack needs a title")
    return out


def edit_options(snap: dict, args: dict) -> dict:
    out = json.loads(json.dumps(snap))
    for k in OPTION_FIELDS:
        if k in args:
            out["options"][k] = args[k]
    return out


def add_material(snap: dict, args: dict) -> dict:
    text = str(args.get("text") or "").strip()
    if not text:
        raise ChangeError("A material needs some text")
    out = json.loads(json.dumps(snap))
    out["materials"].append({"name": str(args.get("name") or "Notes").strip() or "Notes",
                             "kind": args.get("kind") if args.get("kind") in MATERIAL_KINDS else "other",
                             "source": "paste", "text": text})
    return out


def edit_material(snap: dict, args: dict) -> dict:
    out = json.loads(json.dumps(snap))
    i = args.get("index")
    if not isinstance(i, int) or not 1 <= i <= len(out["materials"]):
        raise ChangeError(f"There is no material {i}; the pack has {len(out['materials'])}")
    m = out["materials"][i - 1]
    if "text" in args:
        text = str(args["text"] or "").strip()
        if not text:
            raise ChangeError("A material's text can't be emptied (the assistant can't delete materials)")
        m["text"] = text
    if args.get("name"):
        m["name"] = str(args["name"]).strip()
    if args.get("kind") in MATERIAL_KINDS:
        m["kind"] = args["kind"]
    return out


def add_my_question(snap: dict, args: dict) -> dict:
    out = json.loads(json.dumps(snap))
    items = list(out["options"].get("my_questions") or [])
    items.append({"text": str(args.get("text") or "").strip(), "mode": args.get("mode") or "may",
                  "category": args.get("category"), "station": args.get("station")})
    out["options"]["my_questions"] = items
    return out


def edit_my_question(snap: dict, args: dict) -> dict:
    out = json.loads(json.dumps(snap))
    items = list(out["options"].get("my_questions") or [])
    i = args.get("index")
    if not isinstance(i, int) or not 1 <= i <= len(items):
        raise ChangeError(f"There is no question {i}; the pack has {len(items)} of your own questions")
    q = dict(items[i - 1])
    if "text" in args:
        if not str(args["text"] or "").strip():
            raise ChangeError("A question's text can't be emptied (the assistant can't delete questions)")
        q["text"] = str(args["text"]).strip()
    for k in ("mode", "category", "station"):
        if k in args:
            q[k] = args[k]
    items[i - 1] = q
    out["options"]["my_questions"] = items
    return out


def no_shrink(before: dict, after: dict) -> None:
    """The no-deleting rule on a validated pack: materials and own questions may only grow or change."""
    if len(after["materials"]) < len(before["materials"]):
        raise ChangeError("That would remove a material, and the assistant can't delete anything")
    if len(after["options"].get("my_questions") or []) < len(before["options"].get("my_questions") or []):
        raise ChangeError("That would remove one of your questions, and the assistant can't delete anything")


def edit_brief(current: dict, changes: dict, frozen: dict | None) -> dict:
    """The brief with `changes` (top-level fields) applied and cleaned. Refuses a rubric change on a frozen pack."""
    unknown = [k for k in changes if k not in BRIEF_FIELDS]
    if unknown:
        raise ChangeError(f"Unknown brief fields: {', '.join(unknown)}. Allowed: {', '.join(BRIEF_FIELDS)}")
    new = brief_mod.clean_brief({**current, **changes})
    if frozen and brief_mod.rubric_hash(brief_mod.rubric_of(new)) != brief_mod.rubric_hash(frozen):
        raise ChangeError("This pack has scored sessions, so its criteria and categories are frozen. Only you can "
                          "change them, on the Brief page (it starts History comparisons fresh).")
    return new


# --------------------------------------------------------------- changes --- #

def _current(kind: str, pack_id: str) -> dict | None:
    pack = db.get_pack(pack_id)
    if not pack:
        raise ChangeError("Pack not found")
    if kind == "pack":
        return pack_snapshot(pack)
    record = db.get_brief(pack_id)
    return record["brief"] if record else None


def _write(kind: str, pack_id: str, value: dict, env: Env) -> None:
    if env.is_live(pack_id):
        raise ChangeError("An interview with this pack is running; finish it first")
    if kind == "pack":
        try:
            data = env.validate_pack(value, pack_id)
        except ValueError as exc:
            raise ChangeError(str(exc)) from None
        db.update_pack(pack_id, data)
    else:
        frozen = db.frozen_rubric(pack_id)
        if frozen and brief_mod.rubric_hash(brief_mod.rubric_of(value)) != brief_mod.rubric_hash(frozen):
            raise ChangeError("The criteria and categories are frozen by a scored session")
        record = db.get_brief(pack_id)
        source = record["source_hash"] if record else brief_mod.source_hash(db.pack_materials(db.get_pack(pack_id)))
        db.save_brief(pack_id, value, source, "edited")


def change_out(c: dict) -> dict:
    return {k: c[k] for k in ("id", "pack_id", "kind", "summary", "status", "created_at", "updated_at")} | {
        "diff": c["diff"]}


def propose(pack_id: str, kind: str, summary: str, after: dict, env: Env, auto_apply: bool) -> dict:
    """Record a change from the pack's current state to `after` (already validated); apply it at once with
    `auto_apply`. Returns the change for the API."""
    before = _current(kind, pack_id)
    if before == after:
        raise ChangeError("That is already how it is; nothing to change")
    if env.is_live(pack_id):
        raise ChangeError("An interview with this pack is running; finish it first")
    rows = diff(kind, before or {}, after)
    c = db.add_assistant_change(uuid.uuid4().hex[:12], pack_id, kind, summary[:300], rows, before, after)
    if auto_apply:
        c = apply(c["id"], env)
    return change_out(c)


def apply(change_id: str, env: Env) -> dict:
    c = _get(change_id)
    if c["status"] != "proposed":
        raise ChangeError(f"This change is already {c['status']}")
    if _current(c["kind"], c["pack_id"]) != c["before"]:
        raise ChangeError("The pack has changed since this was suggested; ask again")
    _write(c["kind"], c["pack_id"], c["after"], env)
    return db.set_assistant_change_status(change_id, "applied")


def discard(change_id: str) -> dict:
    c = _get(change_id)
    if c["status"] != "proposed":
        raise ChangeError(f"This change is already {c['status']}")
    return db.set_assistant_change_status(change_id, "discarded")


def undo(change_id: str, env: Env) -> dict:
    c = _get(change_id)
    if c["status"] != "applied":
        raise ChangeError("Only an applied change can be undone")
    if _current(c["kind"], c["pack_id"]) != c["after"]:
        raise ChangeError("The pack has changed since; undo the later changes first, or edit it yourself")
    if c["before"] is None:
        raise ChangeError("There was nothing before this change to go back to")
    _write(c["kind"], c["pack_id"], c["before"], env)
    return db.set_assistant_change_status(change_id, "undone")


def _get(change_id: str) -> dict:
    c = db.get_assistant_change(change_id)
    if not c:
        raise ChangeError("Change not found")
    return c


# ----------------------------------------------------------------- tools --- #

def _text(obj: Any, error: bool = False) -> dict:
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) > MAX_TOOL_CHARS:
        s = s[:MAX_TOOL_CHARS] + "\n…(cut)"
    out: dict = {"content": [{"type": "text", "text": s}]}
    if error:
        out["is_error"] = True
    return out


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


PACK_ID = {"type": "string", "description": "The pack's id"}


@dataclass
class Run:
    """One message's tool context: events for the frontend and the settings it runs with."""
    env: Env
    auto_apply: bool
    events: list[dict] = field(default_factory=list)


def build_tools(run: Run) -> list:
    from claude_agent_sdk import tool

    def pack_or_error(pack_id: str) -> dict:
        pack = db.get_pack(pack_id)
        if not pack:
            raise ChangeError(f"No pack with id {pack_id}; use list_packs")
        return pack

    def guarded(fn):
        async def wrapper(args: dict) -> dict:
            try:
                return await fn(args)
            except ChangeError as exc:
                return _text(str(exc), error=True)
        return wrapper

    def change(pack_id: str, kind: str, summary: str, after: dict) -> dict:
        c = propose(pack_id, kind, summary, after, run.env, run.auto_apply)
        run.events.append({"type": "change", "change": c})
        state = ("applied (the user can undo it)" if c["status"] == "applied"
                 else "proposed: the user sees it with Apply / Discard; it is NOT applied yet")
        return _text(f"Change {c['id']} {state}. Changed: " + ", ".join(r["field"] for r in c["diff"]))

    def pack_change(pack_id: str, summary: str, edit: Callable[[dict], dict]) -> dict:
        before = pack_snapshot(pack_or_error(pack_id))
        try:
            data = run.env.validate_pack(edit(before), pack_id)
        except ValueError as exc:
            raise ChangeError(str(exc)) from None
        after = normalised_pack(data)
        no_shrink(before, after)
        return change(pack_id, "pack", summary, after)

    # --- read ---
    @tool("list_packs", "List the saved interview packs (id, title, role, company).", _obj({}, []))
    @guarded
    async def list_packs(args):
        return _text([{k: p.get(k) for k in ("id", "title", "role", "company")} for p in db.list_packs()])

    @tool("get_pack", "A pack's details, options (incl. my_questions, numbered from 1) and materials (numbered from 1; "
          "long texts are cut).", _obj({"pack_id": PACK_ID}, ["pack_id"]))
    @guarded
    async def get_pack(args):
        snap = pack_snapshot(pack_or_error(args["pack_id"]))
        for i, m in enumerate(snap["materials"], 1):
            m["index"] = i
            if len(m["text"]) > MAX_MATERIAL_CHARS:
                m["text"] = m["text"][:MAX_MATERIAL_CHARS] + f"…(cut; {len(m['text']):,} chars in all)"
        return _text(snap)

    @tool("get_brief", "A pack's interview brief (format, stations, criteria, categories, likely questions...) and "
          "whether its rubric is frozen.", _obj({"pack_id": PACK_ID}, ["pack_id"]))
    @guarded
    async def get_brief(args):
        pack_or_error(args["pack_id"])
        record = db.get_brief(args["pack_id"])
        if not record:
            return _text("This pack has no brief: it runs the standard interview. The user can generate one on the "
                         "Brief page.")
        return _text({"brief": record["brief"], "rubric_frozen": bool(db.frozen_rubric(args["pack_id"]))})

    @tool("list_sessions", "Recent interview sessions, newest first, optionally for one pack.",
          _obj({"pack_id": {"type": "string"}}, []))
    @guarded
    async def list_sessions(args):
        rows = db.list_sessions(limit=30, pack_id=args.get("pack_id"))
        keep = ("id", "pack_id", "pack_title", "started_at", "ended_at", "overall_score", "report_status", "partial")
        return _text([{k: r.get(k) for k in keep if k in r} for r in rows])

    @tool("get_report", "A session's feedback report (scores per answer, tips, better answers, delivery, top fixes).",
          _obj({"session_id": {"type": "string"}}, ["session_id"]))
    @guarded
    async def get_report(args):
        r = db.get_report(args["session_id"])
        if not r:
            return _text("No report for that session", error=True)
        return _text({k: r.get(k) for k in ("status", "error", "report")})

    @tool("get_transcript", "A session's transcript, one line per turn.",
          _obj({"session_id": {"type": "string"}}, ["session_id"]))
    @guarded
    async def get_transcript(args):
        turns = db.list_turns(args["session_id"])
        return _text("\n".join(f"[#{t['idx']} {t['speaker']}{', station ' + t['station'] if t.get('station') else ''}]"
                               f" {t['text']}" for t in turns) or "No turns")

    @tool("get_history", "A pack's finished sessions with overall and per-criterion scores, oldest first.",
          _obj({"pack_id": PACK_ID}, ["pack_id"]))
    @guarded
    async def get_history(args):
        pack_or_error(args["pack_id"])
        keep = ("id", "started_at", "overall_score", "criteria", "by_category", "partial", "answers")
        return _text([{k: s.get(k) for k in keep} for s in db.pack_history(args["pack_id"])])

    @tool("get_drill", "A pack's drill questions with attempt counts and best scores.",
          _obj({"pack_id": PACK_ID}, ["pack_id"]))
    @guarded
    async def get_drill(args):
        from . import drill
        qs = drill.questions_for_pack(pack_or_error(args["pack_id"]))
        return _text([{"question": q.get("question"), "category": q.get("category"), "source": q.get("source"),
                       "attempts": q.get("attempts"), "best": q.get("best")} for q in qs])

    # --- write (each one is a recorded, undoable change) ---
    @tool("update_pack_details", "Change a pack's title, role or company.",
          _obj({"pack_id": PACK_ID, "title": {"type": "string"}, "role": {"type": "string"},
                "company": {"type": "string"}, "summary": {"type": "string"}}, ["pack_id", "summary"]))
    @guarded
    async def update_pack_details(args):
        return pack_change(args["pack_id"], args["summary"], lambda s: edit_details(s, args))

    @tool("update_pack_options", "Change interview settings: type, stage, number of questions or minutes (set "
          "minutes to null for a question count), difficulty, style, interviewer name, ask-own-questions-in-order.",
          _obj({"pack_id": PACK_ID, "summary": {"type": "string"}, **OPTION_FIELDS}, ["pack_id", "summary"]))
    @guarded
    async def update_pack_options(args):
        return pack_change(args["pack_id"], args["summary"], lambda s: edit_options(s, args))

    @tool("add_material", "Add a material (pasted text) to a pack: a job description, CV, notes...",
          _obj({"pack_id": PACK_ID, "name": {"type": "string"}, "kind": {"type": "string", "enum": list(MATERIAL_KINDS)},
                "text": {"type": "string", "minLength": 1}, "summary": {"type": "string"}},
               ["pack_id", "name", "kind", "text", "summary"]))
    @guarded
    async def add_material_tool(args):
        return pack_change(args["pack_id"], args["summary"], lambda s: add_material(s, args))

    @tool("edit_material", "Replace the name, kind or full text of material N (1-based, from get_pack). "
          "Read the whole material first; `text` replaces all of it.",
          _obj({"pack_id": PACK_ID, "index": {"type": "integer", "minimum": 1}, "name": {"type": "string"},
                "kind": {"type": "string", "enum": list(MATERIAL_KINDS)}, "text": {"type": "string", "minLength": 1},
                "summary": {"type": "string"}}, ["pack_id", "index", "summary"]))
    @guarded
    async def edit_material_tool(args):
        return pack_change(args["pack_id"], args["summary"], lambda s: edit_material(s, args))

    question_props = {"text": {"type": "string", "minLength": 1, "maxLength": 300},
                      "mode": {"type": "string", "enum": ["must", "may"]},
                      "category": {"type": ["string", "null"]}, "station": {"type": ["string", "null"]}}

    @tool("add_my_question", "Add one of the user's own questions to a pack (must = always asked, may = if time "
          "allows; at most 10, 5 must). On a stations brief, `station` is a station key.",
          _obj({"pack_id": PACK_ID, "summary": {"type": "string"}, **question_props}, ["pack_id", "text", "summary"]))
    @guarded
    async def add_my_question_tool(args):
        return pack_change(args["pack_id"], args["summary"], lambda s: add_my_question(s, args))

    @tool("edit_my_question", "Change the user's own question N (1-based, from get_pack's options.my_questions).",
          _obj({"pack_id": PACK_ID, "index": {"type": "integer", "minimum": 1}, "summary": {"type": "string"},
                **question_props}, ["pack_id", "index", "summary"]))
    @guarded
    async def edit_my_question_tool(args):
        return pack_change(args["pack_id"], args["summary"], lambda s: edit_my_question(s, args))

    @tool("edit_brief", "Change top-level fields of a pack's existing brief. `changes` maps a field to its complete "
          "new value (read get_brief first and send the whole field, e.g. the full likely_questions list). Criteria "
          "and categories can't change once the pack has a scored session.",
          _obj({"pack_id": PACK_ID, "changes": {"type": "object"}, "summary": {"type": "string"}},
               ["pack_id", "changes", "summary"]))
    @guarded
    async def edit_brief_tool(args):
        pack_or_error(args["pack_id"])
        record = db.get_brief(args["pack_id"])
        if not record:
            raise ChangeError("This pack has no brief to edit. The user can generate one on the Brief page "
                              "(navigate to #/brief/<pack id>).")
        after = edit_brief(record["brief"], args["changes"], db.frozen_rubric(args["pack_id"]))
        return change(args["pack_id"], "brief", args["summary"], after)

    # --- the interface ---
    @tool("navigate", "Open a page of the app for the user. Routes: #/ (home), #/new, #/history, #/edit/<pack id> "
          "(materials and settings), #/brief/<pack id>, #/prep/<pack id>, #/drill/<pack id>[?q=<url-encoded "
          "question>], #/review/<session id>[?tab=answers|recording|voice].",
          _obj({"route": {"type": "string"}}, ["route"]))
    @guarded
    async def navigate(args):
        route = args["route"].strip()
        if not allowed_route(route):
            raise ChangeError("That page isn't one the assistant can open")
        run.events.append({"type": "navigate", "hash": route})
        return _text(f"Opened {route}")

    return [list_packs, get_pack, get_brief, list_sessions, get_report, get_transcript, get_history, get_drill,
            update_pack_details, update_pack_options, add_material_tool, edit_material_tool, add_my_question_tool,
            edit_my_question_tool, edit_brief_tool, navigate]


# ------------------------------------------------------------------- run --- #

def system_prompt(auto_apply: bool) -> str:
    text = (PROMPTS_DIR / "assistant.txt").read_text(encoding="utf-8")
    mode = ("Changes you make are applied straight away; the user can undo each one." if auto_apply else
            "Changes you make are only proposed: the user sees each one with Apply and Discard. Never say a "
            "change is done until the user applies it; say it is ready to apply.")
    return text.replace("{apply_mode}", mode)


def user_prompt(messages: list[dict], page: str) -> str:
    """The conversation as one prompt: earlier turns, then the new message, with the page the user is on."""
    msgs = [m for m in messages if m.get("role") in ("user", "assistant") and str(m.get("text") or "").strip()]
    msgs = msgs[-MAX_MESSAGES:]
    if not msgs or msgs[-1]["role"] != "user":
        raise ChangeError("No message to answer")
    lines = [f"The user is on the page {page or '#/'}."]
    if len(msgs) > 1:
        lines.append("\nConversation so far:")
        for m in msgs[:-1]:
            who = "User" if m["role"] == "user" else "You"
            lines.append(f"{who}: {str(m['text'])[:MAX_MESSAGE_CHARS]}")
    lines.append(f"\nThe user's new message:\n{str(msgs[-1]['text'])[:MAX_MESSAGE_CHARS]}")
    return "\n".join(lines)


async def run(messages: list[dict], page: str, auto_apply: bool, env: Env) -> AsyncIterator[dict]:
    """Answer one chat message. Yields {"type": "text"|"change"|"navigate"|"error"|"done", ...}."""
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, PermissionResultDeny,
                                  ResultMessage, TextBlock, create_sdk_mcp_server)

    try:
        prompt = user_prompt(messages, page)
    except ChangeError as exc:
        yield {"type": "error", "message": str(exc)}
        return
    state = Run(env=env, auto_apply=auto_apply)
    tools = build_tools(state)
    allowed = [f"mcp__app__{t.name}" for t in tools]

    async def deny_others(name: str, _input: dict, _ctx) -> PermissionResultDeny:
        # Only reached for a tool not on `allowed_tools`: everything else is refused.
        return PermissionResultDeny(message=f"{name} is not available to the assistant")

    options = ClaudeAgentOptions(
        system_prompt=system_prompt(auto_apply),
        tools=[],
        allowed_tools=allowed,
        disallowed_tools=BUILTIN_TOOLS,
        mcp_servers={"app": create_sdk_mcp_server("app", tools=tools)},
        can_use_tool=deny_others,
        setting_sources=[],
        max_turns=MAX_TURNS,
        model=os.environ.get("ASSISTANT_MODEL") or os.environ.get("INTERVIEWER_MODEL") or None,
    )
    try:
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                for e in state.events:
                    yield e
                state.events.clear()
                if isinstance(msg, AssistantMessage):
                    if msg.error:
                        yield {"type": "error", "message": f"Claude error: {msg.error}"}
                    for b in msg.content:
                        if isinstance(b, TextBlock) and b.text.strip():
                            yield {"type": "text", "text": b.text}
                elif isinstance(msg, ResultMessage) and msg.is_error:
                    yield {"type": "error", "message": f"Claude stopped ({msg.subtype})"}
        for e in state.events:
            yield e
    except Exception as exc:  # noqa: BLE001 - shown in the panel
        yield {"type": "error", "message": f"The assistant failed: {exc}"}
    yield {"type": "done"}
