"""Quick practice: a 2-minute "talk about anything" answer with no job pack.

Everything here is pure except ``write_tips`` (one Claude request, only when the user asks for tips).
Attempts live in their own ``practice_attempts`` table and never feed pack scores, History or the
voice / face baselines (``db.voice_baseline`` and ``db.face_baseline`` read only reports and drill attempts).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import claude_json, delivery

PROMPTS_DIR = Path(__file__).parent / "prompts"

TARGET_SECONDS = 120  # the 2:00 the timer counts towards
TARGET = (90, 150)  # length flag: short under 1:30, long over 2:30
MAX_SECONDS = 240  # the browser stops recording at 4:00
MIN_TREND = 3  # attempts before the trend is shown
MAX_TOPIC_CHARS = 300

TOPICS: tuple[str, ...] = (
    "Describe a process you know well, step by step.",
    "Argue for or against remote work.",
    "Explain a news story you read this week.",
    "Teach a beginner something you are good at.",
    "Describe the best decision you made last year and how you made it.",
    "Explain how something you use every day works.",
    "Argue for or against a four-day working week.",
    "Describe a book, film or podcast that changed how you think about something.",
    "Explain a hobby of yours to someone who has never tried it.",
    "Describe a problem in your town and how you would fix it.",
    "Talk through how you would plan a trip for five people with different budgets.",
    "Explain a mistake you learned from and what you do differently now.",
    "Argue for or against banning phones in schools.",
    "Describe a tool or app you could not work without, and why.",
    "Explain a concept from your field to a ten-year-old.",
    "Describe how you would spend a free Saturday, hour by hour.",
    "Argue which skill everyone should learn before they turn twenty.",
    "Describe a team you enjoyed being part of and what made it work.",
    "Explain the pros and cons of buying versus renting a home.",
    "Talk about a place you have visited and what surprised you there.",
    "Describe how you would onboard a new colleague in their first week.",
    "Argue for or against self-driving cars on city streets.",
    "Explain how you prepare for something important.",
    "Describe a change at work or school you would make tomorrow, and how.",
    "Explain a recipe you can cook without looking it up.",
    "Talk about a person whose way of working you admire.",
    "Argue for or against learning a second language as an adult.",
    "Describe what a good meeting looks like and how to run one.",
    "Explain how you would choose between two job offers.",
    "Describe a habit you built and how you kept it going.",
    "Argue whether cities should charge cars to enter the centre.",
    "Explain something that most people get wrong about your job or studies.",
)


def clean_topic(topic: str | None) -> str:
    """One line, at most ``MAX_TOPIC_CHARS``; empty when nothing was given."""
    return " ".join(str(topic or "").split())[:MAX_TOPIC_CHARS]


def per_minute(count: float | int | None, seconds: float | None) -> float | None:
    """``count`` per minute of ``seconds``, one decimal; None when either is missing or the length is zero."""
    if count is None or not seconds or seconds <= 0:
        return None
    return round(count * 60 / seconds, 1)


def build_stats(transcript: str, seconds: float | None, audio_seconds: float | None = None,
                voice: dict | None = None, voice_baseline: dict | None = None,
                face: dict | None = None, face_baseline: dict | None = None,
                pauses_over_1s: int | None = None) -> dict:
    """Delivery stats for one practice answer.

    ``seconds`` is the answer's length on the clock (start to stop); without it the kept audio length
    (``audio_seconds``) is used, else a 2.5 words-per-second guess. ``jargon`` comes from ``text_stats``
    once it counts it (None until then). Voice and face keys are the same as in a drill attempt's delivery.
    """
    text = delivery.text_stats(transcript or "")
    length = seconds if seconds and seconds > 0 else audio_seconds if audio_seconds and audio_seconds > 0 else None
    if length is None and text["words"]:
        length = text["words"] / 2.5
    jargon = text.get("jargon")
    out = {
        **text,
        "jargon": jargon,
        "jargon_terms": list(text.get("jargon_terms") or [])[:5],
        "seconds": round(length, 1) if length else None,
        "target_seconds": TARGET_SECONDS,
        "target": list(TARGET),
        "flag": delivery.length_flag(length, TARGET),
        "wpm": round(text["words"] / length * 60) if length else None,
        "fillers_per_min": per_minute(text["fillers"], length),
        "hedges_per_min": per_minute(text["hedges"], length),
        "jargon_per_min": per_minute(jargon, length),
        "pauses_over_1s": pauses_over_1s,
        **delivery.voice_fields(voice, voice_baseline),
    }
    if face:
        out |= delivery.face_fields(face, face_baseline)
    return out


TREND_KEYS = ("wpm", "fillers_per_min", "jargon_per_min")


def _mean(vals: list) -> float | None:
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def trend(attempts: list[dict]) -> dict:
    """Points (oldest first) for wpm, fillers and jargon per minute, plus the change from the first three
    attempts to the latest three (means that skip missing values). ``ready`` once there are ``MIN_TREND`` attempts."""
    rows = sorted(attempts, key=lambda a: a.get("created_at") or 0)
    points = [{"id": a.get("id"), "created_at": a.get("created_at"),
               **{k: (a.get("stats") or {}).get(k) for k in TREND_KEYS}} for a in rows]
    ready = len(points) >= MIN_TREND
    change = {}
    for k in TREND_KEYS:
        first, last = _mean([p[k] for p in points[:3]]), _mean([p[k] for p in points[-3:]])
        change[k] = {"first": first, "latest": last,
                     "delta": round(last - first, 1) if ready and first is not None and last is not None else None}
    return {"ready": ready, "min": MIN_TREND, "count": len(points), "points": points, "change": change}


# ------------------------------------------------------------------ tips --- #

TIPS_SCHEMA = {
    "type": "object",
    "properties": {"tips": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 3}},
    "required": ["tips"],
}

# Tips describe what you said and how it was ordered, never how you felt or seemed.
_FEELING_RE = re.compile(
    r"\b(?:nervous|anxious|anxiety|confident|confidence|insecure|shy|stressed|afraid|scared|calm|"
    r"comfortable|uncomfortable|passionate|enthusiastic|bored|unsure|hesitant)\b",
    re.IGNORECASE,
)
MAX_TIP_CHARS = 300


class TipsError(RuntimeError):
    pass


def clean_tips(raw: dict | None) -> list[str]:
    """2-3 short tips from Claude's JSON: strings only, trimmed, no duplicates, nothing naming a feeling."""
    out: list[str] = []
    seen: set[str] = set()
    items = (raw or {}).get("tips") if isinstance(raw, dict) else None
    for t in items if isinstance(items, list) else []:
        if not isinstance(t, str):
            continue
        t = " ".join(t.split())
        if not t or _FEELING_RE.search(t) or t.lower() in seen:
            continue
        if len(t) > MAX_TIP_CHARS:
            t = t[:MAX_TIP_CHARS].rsplit(" ", 1)[0] + "…"
        seen.add(t.lower())
        out.append(t)
    return out[:3]


def tips_prompt(topic: str, transcript: str, stats: dict) -> str:
    bits = [f"{stats['seconds']:.0f} s" if stats.get("seconds") else None,
            f"{stats['wpm']} words per minute" if stats.get("wpm") else None,
            f"{stats.get('fillers', 0)} fillers", f"{stats.get('hedges', 0)} hedges"]
    return (f"Topic: {topic or '(own topic, not given)'}\n"
            f"Numbers: {', '.join(b for b in bits if b)}\n\n"
            f"Transcript:\n{transcript.strip()}")


async def write_tips(topic: str, transcript: str, stats: dict) -> list[str]:
    """One Claude request: 2-3 tips on clarity and structure."""
    system = (PROMPTS_DIR / "practice_tips.txt").read_text()
    model = os.environ.get("FEEDBACK_MODEL") or os.environ.get("INTERVIEWER_MODEL") or None
    try:
        raw = await claude_json.ask_json(system, tips_prompt(topic, transcript, stats), TIPS_SCHEMA, model)
    except claude_json.ClaudeJSONError as exc:
        raise TipsError(str(exc)) from exc
    tips = clean_tips(raw)
    if not tips:
        raise TipsError("Claude returned no usable tips. Try again.")
    return tips
