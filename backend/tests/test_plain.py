"""The "Explain it simply" questions in Drill: cleaning, the drill list, the prompt slot, the routes (no Claude requests)."""

import pytest
from fastapi.testclient import TestClient

from backend import db, drill, main, plain, prep

PACK = {"id": "p1", "company": "Acme", "role": "Implementation consultant",
        "jd": "We integrate our SaaS platform with client ERPs over REST APIs.", "profile": "Led the SAP rollout at Foo.",
        "company_notes": ""}


def _tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(db, "ANSWERS_DIR", tmp_path / "answers")
    db.init()


# ------------------------------------------------------------- cleaning --- #

def test_clean_questions_trims_dedupes_caps_and_sets_category():
    raw = {"questions": [
        {"question": "  Explain what an API   integration is to a client. ", "topic": " API integration "},
        {"question": "Explain what an API integration is to a client!", "topic": "dupe"},  # same key
        {"question": "", "topic": "x"},
        "not a dict",
        {"question": "x" * 301, "topic": "too long"},
        {"question": "Explain the SAP rollout to your manager.", "topic": None},
        {"question": "Q3?"}, {"question": "Q4?"}, {"question": "Q5?"}, {"question": "Q6?"},
    ]}
    out = plain.clean_questions(raw)
    assert [q["question"] for q in out] == [
        "Explain what an API integration is to a client.", "Explain the SAP rollout to your manager.", "Q3?", "Q4?", "Q5?"]
    assert out[0]["topic"] == "API integration" and out[1]["topic"] == ""
    assert all(q["category"] == "technical" for q in out)


def test_clean_questions_category_falls_back_for_a_brief_without_technical():
    out = plain.clean_questions({"questions": [{"question": "Explain triage to a patient.", "topic": "t"}]},
                                ["clinical", "other"])
    assert out[0]["category"] == "other"


def test_clean_questions_empty():
    assert plain.clean_questions(None) == [] and plain.clean_questions({"questions": None}) == []


def test_source_hash_tracks_materials():
    h = plain.source_hash(PACK)
    assert h == plain.source_hash({**PACK, "title": "renamed", "company": "Other"})
    assert h != plain.source_hash({**PACK, "profile": "Led the Oracle rollout."})


def test_state():
    assert plain.state(PACK, None) is None
    rec = {"questions": [{"question": "a"}], "source_hash": plain.source_hash(PACK), "created_at": 5}
    assert plain.state(PACK, rec) == {"created_at": 5, "count": 1, "stale": False}
    assert plain.state({**PACK, "jd": "changed"}, rec)["stale"] is True


# ----------------------------------------------------------- drill list --- #

ITEMS = [{"question": "Explain what an API integration is to a client.", "topic": "API", "category": "technical"}]


def test_question_list_includes_plain_items_with_the_flag():
    qs = drill.assemble_questions(PACK, [], [], plain_items=ITEMS)
    p = [q for q in qs if q["source"] == "plain"]
    assert len(p) == 1 and p[0]["plain_language"] is True and p[0]["category"] == "technical"
    assert p[0]["key"] == drill.question_key(ITEMS[0]["question"]) and p[0]["attempts"] == 0
    assert not any(q.get("plain_language") for q in qs if q["source"] != "plain")
    # after the starters, before the prep questions
    sources = [q["source"] for q in drill.assemble_questions(
        PACK, [], [], {"likely_questions": [{"question": "Why SaaS?", "category": "motivation"}]}, plain_items=ITEMS)]
    assert sources.index("plain") > sources.index("starter") and sources.index("plain") < sources.index("prep")


def test_old_prep_sheet_without_plain_field_still_works():
    old_sheet = {"likely_questions": [{"question": "Why SaaS?", "category": "motivation", "why": "fit"}],
                 "gaps": [], "stories": [], "questions_to_ask": []}
    qs = drill.assemble_questions(PACK, [], [], old_sheet)
    assert [q["source"] for q in qs if q["source"] in ("prep", "plain")] == ["prep"]
    assert prep.drill_questions(old_sheet) == [{"question": "Why SaaS?", "category": "motivation", "source": "prep"}]


def test_plain_attempts_count_by_question_key_and_custom_keeps_the_flag():
    key = drill.question_key(ITEMS[0]["question"])
    attempts = [
        {"question_key": key, "question": ITEMS[0]["question"], "category": "technical",
         "result": {"average": 2.0, "plain_language": True}},
        {"question_key": key, "question": ITEMS[0]["question"], "category": "technical",
         "result": {"average": 3.5, "plain_language": True}},
        {"question_key": "abc", "question": "Explain SSO to my gran", "category": None,
         "result": {"average": 3.0, "plain_language": True}},  # no longer in the stored list
    ]
    qs = drill.assemble_questions(PACK, [], attempts, plain_items=ITEMS)
    p = next(q for q in qs if q["key"] == key)
    assert (p["attempts"], p["latest"], p["best"]) == (2, 3.5, 3.5)
    c = next(q for q in qs if q["key"] == "abc")
    assert c["source"] == "custom" and c["plain_language"] is True


# --------------------------------------------------------------- prompt --- #

def test_prompt_without_flag_is_unchanged_and_has_no_slot_left():
    normal = drill.system_prompt(PACK)
    assert "{plain_rules}" not in normal and "Explain it simply" not in normal
    assert normal == drill.system_prompt(PACK, None, False)


def test_prompt_with_flag_adds_plain_rules_before_the_json_shape():
    normal, simple = drill.system_prompt(PACK), drill.system_prompt(PACK, plain_language=True)
    rules = (drill.PROMPTS_DIR / "drill_plain.txt").read_text(encoding="utf-8")
    assert simple == normal.replace("Return ONLY a JSON object", rules + "Return ONLY a JSON object")
    assert "jargon" in simple and "analogy" in simple and "understood" in simple
    assert "{" + "plain_rules" + "}" not in simple
    # same criteria either way
    assert drill.schema(None) == drill.SCHEMA


def test_build_result_marks_plain_language_only_when_set():
    raw = {"scores": {"relevance": 3, "structure": 3, "specificity": 3, "evidence": 3}, "tips": [], "improved": [],
           "better_answer": ""}
    assert "plain_language" not in drill.build_result(raw, "An API is a waiter.", 10.0)
    r = drill.build_result(raw, "An API is a waiter.", 10.0, plain_language=True)
    assert r["plain_language"] is True and r["average"] == 3.0
    # the jargon count, when delivery.text_stats provides it, rides along in delivery like the other text stats
    from backend import delivery
    assert set(delivery.text_stats("An API is a waiter.")) <= set(r["delivery"])


def test_plain_questions_prompt_has_the_materials():
    text = plain.system_prompt(PACK)
    assert "REST APIs" in text and "SAP rollout" in text and "{context}" not in text


# --------------------------------------------------------------- routes --- #

@pytest.fixture
def client(tmp_path, monkeypatch):
    _tmp_db(tmp_path, monkeypatch)
    return TestClient(main.app)


def _pack():
    return db.create_pack({"title": "t", "role": "Consultant", "company": "Acme", "materials": [
        {"name": "Job advert", "kind": "job", "source": "paste", "text": "REST APIs and ERPs"},
        {"name": "CV", "kind": "candidate", "source": "paste", "text": "Led the SAP rollout"}]})


def test_routes_generate_cache_and_score_plain(client, monkeypatch):
    calls = []

    async def fake_write(pack, allowed=None):
        calls.append(pack["id"])
        return plain.clean_questions({"questions": [{"question": ITEMS[0]["question"], "topic": "API"}]}, allowed)

    async def fake_score(pack, question, category, answer, seconds, previous, current, plain_language=False):
        calls.append(("score", plain_language, previous is not None))
        r = drill.build_result({"scores": {}, "improved": ["fewer acronyms"] if previous else []}, answer, seconds,
                               current, category, plain_language)
        return r

    monkeypatch.setattr(plain, "write", fake_write)
    monkeypatch.setattr(drill, "score", fake_score)
    pack = _pack()
    d = client.get(f"/packs/{pack['id']}/drill").json()
    assert d["plain"] is None and not any(q["source"] == "plain" for q in d["questions"])

    d = client.post(f"/packs/{pack['id']}/drill/plain").json()
    assert d["plain"]["count"] == 1 and d["plain"]["stale"] is False
    q = next(q for q in d["questions"] if q["source"] == "plain")
    assert q["plain_language"] is True

    # the server knows the question is plain even without the flag; the second attempt sees the first
    for _ in range(2):
        r = client.post(f"/packs/{pack['id']}/drill/attempts",
                        json={"question": q["question"], "category": q["category"], "text": "An API is like a waiter."})
        assert r.status_code == 200, r.text
    body = r.json()
    assert body["attempt"]["result"]["plain_language"] is True and body["previous"] is not None
    assert body["attempt"]["result"]["improved"] == ["fewer acronyms"]
    assert calls[1:] == [("score", True, False), ("score", True, True)]

    # a typed question flagged by the page is scored as plain language too; a normal one is not
    client.post(f"/packs/{pack['id']}/drill/attempts", json={"question": "Explain SSO to my gran", "text": "x",
                                                             "plain_language": True})
    client.post(f"/packs/{pack['id']}/drill/attempts", json={"question": "Why Acme?", "text": "x"})
    assert calls[-2:] == [("score", True, False), ("score", False, False)]

    d = client.get(f"/packs/{pack['id']}/drill").json()
    assert next(x for x in d["questions"] if x["key"] == q["key"])["attempts"] == 2
    db.delete_pack(pack["id"])
    assert db.get_plain(pack["id"]) is None


def test_generate_needs_materials(client, monkeypatch):
    async def never(*a, **kw):
        raise AssertionError("no Claude request without materials")

    monkeypatch.setattr(plain, "write", never)
    pack = db.create_pack({"title": "empty", "materials": []})
    assert client.post(f"/packs/{pack['id']}/drill/plain").status_code == 422
    assert client.post("/packs/nope/drill/plain").status_code == 404
