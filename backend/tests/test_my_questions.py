"""Your own questions (PLAN-improvement.md steps 4-8): options cleaner, prompt slot, [mine N], report, drill, queue."""

import pytest
from fastapi.testclient import TestClient

from backend import brain, db, main, my_questions
from backend.tests.golden.fixtures import CONSULTANT, HISTORY, MY_QUESTIONS
from backend.tests.test_format import STATIONS

KEYS = [s["key"] for s in STATIONS["format"]["stations"]]


# ------------------------------------------------------------ step 4 --- #

def test_clean_trims_defaults_and_drops_empties():
    out = my_questions.clean([
        {"text": "  Why   this team? ", "category": "motivation"},
        {"text": "   "},
        {"text": "Tell me about a failure.", "mode": "must", "category": "nope", "station": "x"},
        "junk",
    ])
    assert out == [
        {"text": "Why this team?", "mode": "may", "category": "motivation", "station": None},
        {"text": "Tell me about a failure.", "mode": "must", "category": "nope", "station": None},
    ]
    # an unknown category becomes None when the allowed ones are given
    assert my_questions.clean([{"text": "Q", "category": "nope"}], None, ["other"])[0]["category"] is None
    assert my_questions.clean(None) == []


def test_clean_caps():
    with pytest.raises(ValueError):
        my_questions.clean([{"text": f"Q{i}"} for i in range(11)])
    assert len(my_questions.clean([{"text": f"Q{i}"} for i in range(10)])) == 10
    with pytest.raises(ValueError):
        my_questions.clean([{"text": f"Q{i}", "mode": "must"} for i in range(6)])
    assert len(my_questions.clean([{"text": f"Q{i}", "mode": "must"} for i in range(5)])) == 5
    with pytest.raises(ValueError):
        my_questions.clean([{"text": "x" * 301}])
    assert my_questions.clean([{"text": " " + "x" * 300 + " "}])[0]["text"] == "x" * 300


def test_clean_stations():
    out = my_questions.clean([{"text": "Q", "station": KEYS[1]}], KEYS)
    assert out[0]["station"] == KEYS[1]
    with pytest.raises(ValueError):
        my_questions.clean([{"text": "Q"}], KEYS)
    with pytest.raises(ValueError):
        my_questions.clean([{"text": "Q", "station": "nowhere"}], KEYS)


def test_of_old_pack():
    assert my_questions.of({}) == [] and my_questions.of(None) == []
    assert my_questions.of({"my_questions": [{"text": "Q", "mode": "must"}]}) == [{"text": "Q", "mode": "must"}]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(db, "ANSWERS_DIR", tmp_path / "answers")
    db.init()
    return TestClient(main.app)


def _body(**opts):
    return {"title": "t", "jd": "A job.", "options": opts}


def test_pack_routes(client):
    old = db.create_pack({"title": "old", "jd": "A job.", "options": {"stage": "full"}})
    got = client.get(f"/packs/{old['id']}").json()["options"]
    assert got["my_questions"] == [] and got["my_questions_in_order"] is False

    r = client.post("/packs", json=_body(my_questions=[{"text": " Why us? ", "mode": "must", "station": "s1"}],
                                         my_questions_in_order=True))
    assert r.status_code == 200, r.text
    pack = r.json()
    assert pack["options"]["my_questions"] == [{"text": "Why us?", "mode": "must", "category": None, "station": None}]
    assert pack["options"]["my_questions_in_order"] is True
    assert client.post("/packs", json=_body(my_questions=[{"text": "Q", "mode": "must"}] * 6)).status_code == 422

    # a stations brief: a station is required and must be one of its keys
    db.save_brief(pack["id"], STATIONS, "x", "edited")
    put = lambda qs: client.put(f"/packs/{pack['id']}", json=_body(my_questions=qs))
    assert put([{"text": "Q"}]).status_code == 422
    assert put([{"text": "Q", "station": "nowhere"}]).status_code == 422
    r = put([{"text": "Q", "station": KEYS[2], "category": "ethics"}])
    assert r.status_code == 200, r.text
    assert r.json()["options"]["my_questions"] == [{"text": "Q", "mode": "may", "category": "ethics", "station": KEYS[2]}]


# ------------------------------------------------------------ step 5 --- #

def test_parse_mine_tag():
    p = brain.parse_tags("[mine 2] [curious] Tell me about a failure. [nod] Take your time.")
    assert p.mine == 2 and p.station is None
    assert p.text == "Tell me about a failure. Take your time."
    assert [e["tag"] for e in p.expressions] == ["curious", "nod"]
    assert brain.parse_tags("[station 1][Mine3] Hi.").mine == 3
    assert brain.parse_tags("[station 1][Mine3] Hi.").station == 1
    assert brain.parse_tags("[smile] Hi.").mine is None


def test_block_empty_and_conversation():
    assert brain.my_questions_block({}, None) == ""
    assert brain.my_questions_block({"my_questions": []}, STATIONS) == ""
    text = brain.my_questions_block({"my_questions": MY_QUESTIONS}, None)
    assert text.startswith("\n   ") and "[mine N]" in text and "in this order" not in text
    assert "     1. Tell me" in text and "     3. Why consulting" in text and "     2. How would" in text
    assert text.index("Must ask") < text.index("1. Tell") < text.index("May ask") < text.index("2. How")


def test_block_stations_groups_by_station():
    qs = [{"text": "A", "mode": "must", "station": KEYS[2]}, {"text": "B", "mode": "may", "station": KEYS[0]},
          {"text": "C", "mode": "must", "station": "gone"}]
    text = brain.my_questions_block({"my_questions": qs, "my_questions_in_order": True}, STATIONS)
    names = [s["name"] for s in STATIONS["format"]["stations"]]
    assert text.index(f"Station 1, {names[0]}:") < text.index("2. (may ask) B") < text.index(f"Station 3, {names[2]}:")
    assert text.index(f"Station 3, {names[2]}:") < text.index("1. (must ask) A") < text.index("Any station:")
    assert "3. (must ask) C" in text and "Station 2," not in text and "in the order given" in text
    prompt = brain.build_system_prompt({**CONSULTANT, "options": {**CONSULTANT["options"], "my_questions": qs}},
                                       None, STATIONS)
    assert "1. (must ask) A" in prompt and "{my_questions}" not in prompt


def test_history_exemption_only_with_must_ask():
    may_only = {**CONSULTANT, "options": {**CONSULTANT["options"],
                                          "my_questions": [{"text": "Q", "mode": "may"}]}}
    assert "exception" not in brain.build_system_prompt(may_only, HISTORY)
    must = {**CONSULTANT, "options": {**CONSULTANT["options"], "my_questions": MY_QUESTIONS}}
    assert "own must-ask questions are the exception" in brain.build_system_prompt(must, HISTORY)
    assert "exception" not in brain.history_block(HISTORY)


def test_turn_stores_mine(client):
    pack = db.create_pack({"title": "t", "jd": "j"})
    sid = db.create_session(pack["id"])
    db.add_turn(sid, "interviewer", "Q", mine=2)
    db.add_turn(sid, "candidate", "A")
    assert [t["mine"] for t in db.list_turns(sid)] == [2, None]
