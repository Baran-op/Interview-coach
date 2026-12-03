"""Your own questions for the interview (`options.my_questions`, PLAN-improvement.md step 4).

Each item: {text, mode: "must" | "may", category: str | None, station: str | None}. Kept out of the brief's
rubric and source hashes, so editing the list never freezes the rubric or makes the brief stale.
"""

from __future__ import annotations

MAX_ITEMS = 10
MAX_MUST = 5
MAX_TEXT = 300
MODES = ("must", "may")


def clean(items: list[dict] | None, station_keys: list[str] | set[str] | None = None,
          category_keys: list[str] | set[str] | None = None) -> list[dict]:
    """Validated list. Trims text and drops empty items; mode defaults to "may".

    `station_keys`: the stations of the pack's brief when it is a stations brief (a station is then required
    and must be one of them), else None (station is set to None). `category_keys`: allowed categories; an
    unknown category becomes None. Raises ValueError (a message for the user) on a broken rule.
    """
    out: list[dict] = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        text = " ".join(str(raw.get("text") or "").split())
        if not text:
            continue
        if len(text) > MAX_TEXT:
            raise ValueError(f"Each of your questions can be at most {MAX_TEXT} characters.")
        mode = raw.get("mode") if raw.get("mode") in MODES else "may"
        category = str(raw.get("category") or "").strip() or None
        if category is not None and category_keys is not None and category not in category_keys:
            category = None
        station = str(raw.get("station") or "").strip() or None
        if station_keys is None:
            station = None
        elif station is None:
            raise ValueError(f"Choose a station for your question \"{text[:60]}\".")
        elif station not in station_keys:
            raise ValueError(f"Your question \"{text[:60]}\" names a station that is not in the brief.")
        out.append({"text": text, "mode": mode, "category": category, "station": station})
    if len(out) > MAX_ITEMS:
        raise ValueError(f"You can add at most {MAX_ITEMS} questions of your own.")
    if sum(q["mode"] == "must" for q in out) > MAX_MUST:
        raise ValueError(f"At most {MAX_MUST} of your questions can be must-ask.")
    return out


def of(options: dict | None) -> list[dict]:
    """The pack's stored list ([] for a pack saved before it existed)."""
    items = (options or {}).get("my_questions")
    return [q for q in items if isinstance(q, dict) and q.get("text")] if isinstance(items, list) else []
