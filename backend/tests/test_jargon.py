"""Tests for jargon.find_jargon (plain-language measurement). Run from the repo root: pytest backend/tests"""

import pytest

from backend.jargon import ACRONYM_ALLOWLIST, MAX_TERMS, TERMS, find_jargon


def test_empty_and_plain():
    assert find_jargon("") == (0, [])
    assert find_jargon("I moved the finance team onto the new ledger in three weeks.") == (0, [])


@pytest.mark.parametrize("text,terms", [
    ("We built an API.", ["API"]),
    ("Data went from SQL into the CRM, via ETL.", ["SQL", "CRM", "ETL"]),
    ("The ERP is SAP", ["ERP", "SAP"]),
])
def test_acronyms(text, terms):
    assert find_jargon(text) == (len(terms), terms)


@pytest.mark.parametrize("text", [
    "I did it.",                     # single letter
    "A plan, B plan.",               # single letters
    "Api and Sql",                   # proper case, not an acronym
    "ABCDEFG was long",              # 7 letters: too long
    "We had 3D and B2B and A1",      # not letters only
    "My PhD at the BBC",             # allowlist / mixed case
])
def test_not_acronyms(text):
    assert find_jargon(text) == (0, [])


def test_allowlist():
    text = "The CEO, CFO and CTO in the UK, US and EU, the NHS, HR and IT said OK at 9 AM, not PM."
    assert find_jargon(text) == (0, [])
    assert {"UK", "US", "EU", "CEO", "CFO", "CTO", "OK", "TV", "PM", "AM", "ID", "HR", "IT", "BBC", "NHS", "USA"} <= ACRONYM_ALLOWLIST


def test_acronym_plurals_and_possessive():
    assert find_jargon("Two APIs") == (1, ["APIs"])
    assert find_jargon("The CRM's data") == (1, ["CRM"])
    assert find_jargon("APIs and an API") == (2, ["APIs"])  # one distinct term, as first written
    assert find_jargon("CEOs and the CEO's office") == (0, [])  # allowlisted letters stay allowed


def test_curated_terms_case_and_whole_words():
    assert find_jargon("We need to LEVERAGE our Bandwidth.") == (2, ["leverage", "bandwidth"])
    assert find_jargon("The bandwidths") == (1, ["bandwidth"])
    assert find_jargon("A robustness check") == (0, [])  # not a whole-word match


@pytest.mark.parametrize("text,term", [
    ("we leveraged it", "leverage"),
    ("leveraging it", "leverage"),
    ("the deliverables", "deliverable"),
    ("real synergies", "synergy"),
    ("an end-to-end flow", "end-to-end"),
    ("an end to end flow", "end-to-end"),
    ("some low hanging fruit", "low-hanging fruit"),
    ("let's circle back", "circle back"),
    ("circling back to it", "circle back"),
    ("Stakeholder alignment matters", "stakeholder alignment"),
    ("a paradigm shift", "paradigm shift"),
    ("it is scalable", "scalable"),
])
def test_curated_list(text, term):
    assert find_jargon(text) == (1, [term])


def test_curated_list_is_sensible_size():
    assert 40 <= len(TERMS) <= 80


def test_longest_phrase_wins():
    assert find_jargon("our key learnings") == (1, ["key learnings"])
    assert find_jargon("our learnings") == (1, ["learnings"])


def test_explained_which():
    assert find_jargon("We used an API, which is how two systems talk.") == (0, [])
    assert find_jargon("The CRM that we sold from.") == (0, [])
    assert find_jargon("We had a bottleneck, meaning orders queued.") == (0, [])
    assert find_jargon("We used ETL, i.e. copying data overnight.") == (0, [])


def test_explained_bracket():
    assert find_jargon("The API (the way two systems talk) was slow.") == (0, [])
    assert find_jargon("an application programming interface (API) was slow") == (0, [])
    assert find_jargon("The API [the interface] was slow.") == (0, [])


def test_explained_window_is_12_words():
    twelfth = "API " + " ".join(["word"] * 11) + " which ends"
    thirteenth = "API " + " ".join(["word"] * 12) + " which ends"
    assert find_jargon(twelfth) == (0, [])
    assert find_jargon(thirteenth) == (1, ["API"])
    bracket_13 = "API " + " ".join(["word"] * 12) + " (aside)"
    assert find_jargon(bracket_13) == (1, ["API"])


def test_explained_occurrence_only():
    # the first API is explained, the second is not: it still counts, once
    assert find_jargon("The API, which is the interface, broke. Later the API broke again.") == (1, ["API"])


def test_count_every_occurrence_and_cap_terms():
    text = "API SQL CRM ERP SDK KPI and the API again, plus synergy"
    count, terms = find_jargon(text)
    assert count == 8
    assert len(terms) == MAX_TERMS == 5
    assert terms == ["API", "SQL", "CRM", "ERP", "SDK"]
