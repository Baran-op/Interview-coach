"""The "Explain it simply" questions for Drill: explain a concept from the job, or a project from the CV, to a listener
with no technical or specialist background.

One Claude request per pack, on demand from the Drill page (`POST /packs/{id}/drill/plain`), cached in the
`plain_questions` table with the materials' hash: the list is marked stale (and offered for regeneration) only when
the pack's materials change. Kept apart from the prep sheet so cached prep sheets and the prep prompt stay as they are.

Drill questions from here carry `plain_language: True`; an attempt at one stores `result.plain_language` and is scored
with the pack's usual criteria plus `prompts/drill_plain.txt` (tips on jargon, analogies and checking understanding).
"""

from __future__ import annotations

import os
from pathlib import Path

from . import brief as brief_mod
from . import claude_json, materials
from .categories import resolve_category

PROMPTS_DIR = Path(__file__).parent / "prompts"

MIN_ITEMS, MAX_ITEMS = 3, 5
MAX_TEXT = 300
CATEGORY = "technical"  # the default brief's category for these; other briefs fall back via resolve_category


class PlainError(RuntimeError):
    pass


def source_hash(pack: dict) -> str:
    """What the questions were written from: the pack's materials (kind, name and text, in order)."""
    return brief_mod.source_hash(materials.of_pack(pack))


SCHEMA = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"question": {"type": "string"}, "topic": {"type": "string"}},
                "required": ["question", "topic"],
            },
        },
    },
    "required": ["questions"],
}


def clean_questions(raw: dict | None, allowed=None) -> list[dict]:
    """Coerce Claude's JSON into the stored list: [{question, topic, category}], at most MAX_ITEMS.

    Collapses whitespace, drops empty, over-long and duplicate questions (same drill question key).
    `allowed` is the brief's category keys (None: the default brief's)."""
    from .drill import question_key

    allowed = allowed or brief_mod.category_keys(None)
    out, seen = [], set()
    for q in (raw or {}).get("questions") or []:
        if not isinstance(q, dict):
            continue
        text = " ".join(str(q.get("question") or "").split())
        if not text or len(text) > MAX_TEXT:
            continue
        key = question_key(text)
        if key in seen:
            continue
        seen.add(key)
        out.append({"question": text, "topic": " ".join(str(q.get("topic") or "").split())[:60],
                    "category": resolve_category(CATEGORY, text, allowed)})
        if len(out) == MAX_ITEMS:
            break
    return out


def drill_questions(items: list[dict] | None) -> list[dict]:
    """The stored questions in the drill list's shape (source `plain`, flag `plain_language`)."""
    return [{"question": q["question"], "category": q.get("category"), "source": "plain", "plain_language": True}
            for q in items or [] if isinstance(q, dict) and q.get("question")]


def state(pack: dict, record: dict | None) -> dict | None:
    """What the Drill page needs to offer generating or regenerating: None before the first generation."""
    if not record:
        return None
    return {"created_at": record["created_at"], "count": len(record["questions"]),
            "stale": record["source_hash"] != source_hash(pack)}


def system_prompt(pack: dict) -> str:
    values = {
        "role": pack.get("role") or "the role",
        "company": pack.get("company") or "the company",
        "context": brief_mod.legacy_context(materials.legacy_slots(pack)),
    }
    text = (PROMPTS_DIR / "plain_questions.txt").read_text(encoding="utf-8")
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text


async def write(pack: dict, allowed=None) -> list[dict]:
    """One Claude request. Raises PlainError on failure or an empty list."""
    model = os.environ.get("FEEDBACK_MODEL") or os.environ.get("INTERVIEWER_MODEL") or None
    try:
        raw = await claude_json.ask_json(system_prompt(pack), "Write the questions JSON now.", SCHEMA, model)
    except claude_json.ClaudeJSONError as exc:
        raise PlainError(str(exc)) from exc
    items = clean_questions(raw, allowed)
    if not items:
        raise PlainError("Claude returned no usable questions; try again")
    return items
