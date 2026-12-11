"""Plain-language measurement: corporate and technical jargon in an answer's text. Pure, no I/O.

``find_jargon(text) -> (count, terms)`` counts unexplained jargon: curated terms (``TERMS``) and
acronyms (2 to 6 capital letters, not on ``ACRONYM_ALLOWLIST``). Behaviour only: it says which words
were used, never what that says about the speaker.
"""

from __future__ import annotations

import re

MAX_TERMS = 5
EXPLAIN_WINDOW = 12  # words after a term in which an explanation marker counts
EXPLAIN_MARKERS = frozenset({"which", "that", "meaning", "i.e"})

# Curated jargon. One entry per term; "|" separates the spellings that count as it, the first one is
# the display form. A hyphen and a space are the same ("end-to-end" matches "end to end"). The last
# word of each spelling also matches its plural (+s, +es, y -> ies).
TERMS: tuple[str, ...] = (
    "leverage|leveraged|leverages|leveraging",
    "synergy|synergies|synergistic",
    "bandwidth",
    "deliverable",
    "end-to-end",
    "stakeholder alignment",
    "circle back|circled back|circling back",
    "low-hanging fruit",
    "paradigm shift",
    "scalable|scalability",
    "best practice",
    "best-in-class",
    "move the needle|moved the needle|moving the needle",
    "touch base|touched base|touching base",
    "deep dive",
    "drill down|drilled down|drilling down",
    "action item",
    "actionable insight",
    "value-add",
    "value proposition",
    "game changer|game-changing",
    "holistic|holistically",
    "robust",
    "seamless|seamlessly",
    "streamline|streamlined|streamlines|streamlining",
    "optimise|optimised|optimises|optimising|optimize|optimized|optimizes|optimizing",
    "operationalise|operationalised|operationalising|operationalize|operationalized|operationalizing",
    "incentivise|incentivised|incentivize|incentivized",
    "ideate|ideated|ideation",
    "learnings",
    "pain point",
    "single source of truth",
    "north star",
    "boil the ocean",
    "think outside the box",
    "blue-sky thinking",
    "core competency|core competencies",
    "key learnings",
    "thought leadership",
    "mission-critical",
    "cutting-edge",
    "next-generation|next-gen",
    "disruptive|disruption",
    "empower|empowered|empowers|empowering",
    "enablement",
    "go-to-market",
    "cross-functional",
    "agile",
    "sprint",
    "backlog",
    "stand-up",
    "scope creep",
    "use case",
    "workstream",
    "data-driven",
    "digital transformation",
    "change management",
    "bleeding edge",
    "granular|granularity",
    "headcount",
    "ecosystem",
    "pivot|pivoted|pivoting",
    "upskill|upskilled|upskilling",
    "ballpark",
    "run it up the flagpole",
    "open the kimono",
    "win-win",
    "on my radar",
    "take it offline|taking it offline|took it offline",
    "net-net",
    "bottleneck",
    "middleware",
    "microservice",
    "infrastructure as code",
    "technical debt|tech debt",
)

# Everyday acronyms a general listener knows: never counted.
ACRONYM_ALLOWLIST = frozenset({
    "UK", "US", "USA", "EU", "UN", "NHS", "BBC", "CEO", "CFO", "CTO", "COO", "CIO", "CMO", "MD", "VP",
    "OK", "TV", "PM", "AM", "ID", "HR", "IT", "PC", "PHD", "MBA", "BA", "BSC", "MSC", "MA", "GCSE",
    "DIY", "FAQ", "ASAP", "AKA", "ETA", "RIP", "PS", "NB", "UFO", "VIP", "NYC", "LA", "DC", "UAE",
    "AI", "PDF", "USB", "GPS", "SMS", "DNA", "ATM", "VAT", "GDP", "PR", "COVID", "NATO", "WHO",
    "BMW", "IBM", "NASA", "FBI", "GP", "QA",
})

_PLURAL_ENDS = ("s", "es")


def _forms(word: str) -> frozenset[str]:
    out = {word, *(word + e for e in _PLURAL_ENDS)}
    if word.endswith("y"):
        out.add(word[:-1] + "ies")
    return frozenset(out)


def _compile(terms: tuple[str, ...]) -> list[tuple[str, list[tuple[frozenset[str], ...]]]]:
    """[(display, [spelling as a tuple of word-form sets])], longest spellings first."""
    out = []
    for entry in terms:
        spellings = entry.split("|")
        seqs = []
        for s in spellings:
            words = re.split(r"[\s\-]+", s.lower())
            seqs.append(tuple(frozenset({w}) for w in words[:-1]) + (_forms(words[-1]),))
        out.append((spellings[0].lower(), sorted(seqs, key=len, reverse=True)))
    return out


_COMPILED = _compile(TERMS)
_ACRONYM_RE = re.compile(r"([A-Z]{2,6})(?:s|['’]s)?")
_EDGE_RE = re.compile(r"^[^\w]+|[^\w]+$")


def _words(text: str) -> list[tuple[str, str, bool]]:
    """[(as written, lowercase, opens a bracket)] per word. Hyphens split words; punctuation at the
    edges is dropped ("API," -> "API", "i.e." -> "i.e"); a word right after "(" is marked."""
    out = []
    for chunk in text.split():
        bracket = chunk.lstrip("\"'“‘").startswith(("(", "["))
        for k, part in enumerate(re.split(r"[-–—]", chunk)):
            core = _EDGE_RE.sub("", part)
            if core:
                out.append((core, core.lower(), bracket and k == 0))
    return out


def _explained(words: list[tuple[str, str, bool]], start: int, end: int) -> bool:
    """A term at words[start:end] is explained when the term itself opens a bracket ("(API)", the
    expansion came just before), or one of the next ``EXPLAIN_WINDOW`` words opens a bracket or is
    "which", "that", "meaning" or "i.e."."""
    if words[start][2]:
        return True
    for _, low, bracket in words[end:end + EXPLAIN_WINDOW]:
        if bracket or low in EXPLAIN_MARKERS:
            return True
    return False


def _match_term(words: list[tuple[str, str, bool]], i: int) -> tuple[str, int] | None:
    """The longest curated term starting at word i: (display, length), or None."""
    best = None
    for display, seqs in _COMPILED:
        for seq in seqs:
            n = len(seq)
            if (best is None or n > best[1]) and i + n <= len(words) and all(
                    words[i + k][1] in seq[k] for k in range(n)):
                best = (display, n)
                break
    return best


def _acronym(raw: str) -> tuple[str, str] | None:
    """(key, display) for an acronym word that isn't on the allowlist, else None."""
    m = _ACRONYM_RE.fullmatch(raw)
    if not m or m.group(1) in ACRONYM_ALLOWLIST:
        return None
    return m.group(1), re.sub(r"['’]s$", "", raw)


def find_jargon(text: str) -> tuple[int, list[str]]:
    """Count the unexplained jargon in ``text`` and name it.

    Jargon is either a curated term from ``TERMS`` (case-insensitive, whole words; a hyphen equals a
    space; plurals and the listed inflections count) or an acronym: a word of 2 to 6 capital letters,
    letters only, optionally followed by a plural "s" or a possessive "'s" ("API", "APIs", "CRM's"),
    whose letters are not on ``ACRONYM_ALLOWLIST``.

    Explained exception: an occurrence is left out (of the count and the terms) when, among the 12
    words that follow it, one is "which", "that", "meaning" or "i.e." (punctuation ignored, any case)
    or one starts with an opening bracket "(" or "["; or when the term itself starts with a bracket
    ("... application programming interface (API)"). A marker as the 13th word does not count.

    Returns ``(count, terms)``: ``count`` is every unexplained occurrence; ``terms`` the distinct ones,
    at most ``MAX_TERMS``, in order of first appearance, acronyms as first written (without a possessive
    "'s") and curated terms in their lowercase display form.
    """
    words = _words(text)
    count, seen, terms = 0, set(), []
    i = 0
    while i < len(words):
        hit = _match_term(words, i)
        if hit:
            display, n = hit
            key = display
        else:
            acr = _acronym(words[i][0])
            if not acr:
                i += 1
                continue
            key, display = acr
            n = 1
        if not _explained(words, i, i + n):
            count += 1
            if key not in seen:
                seen.add(key)
                if len(terms) < MAX_TERMS:
                    terms.append(display)
        i += n
    return count, terms
