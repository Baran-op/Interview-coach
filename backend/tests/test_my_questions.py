"""Your own questions (PLAN-improvement.md steps 4-8): options cleaner, prompt slot, [mine N], report, drill, queue."""

import pytest
from fastapi.testclient import TestClient

from backend import brain, db, drill, feedback, main, my_questions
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


# ------------------------------------------------------------ step 6 --- #

def _entry(qt, avg, category="behavioural"):
    return {"question_turn": qt, "question": f"Q{qt}", "category": category, "average": avg,
            "scores": {"relevance": avg, "structure": avg, "specificity": avg, "evidence": avg}}


def _turns(mine_at):
    return [{"idx": i, "speaker": "interviewer" if i % 2 == 0 else "candidate", "text": "x",
             "mine": mine_at.get(i)} for i in range(10)]


def test_mark_custom_and_overall():
    report = {"answers": [_entry(0, 2), _entry(2, 4), _entry(4, 3), _entry(6, 5)], "overall_score": 3.5}
    feedback.mark_custom(report, _turns({6: 2}))
    assert report["answers"][3]["custom"] is True and report["answers"][3]["mine"] == 2
    assert all("custom" not in a and "mine" not in a for a in report["answers"][:3])
    assert report["overall_score"] == 3.0  # the custom 5 is left out
    # every entry custom: the overall uses all of them
    all_custom = {"answers": [_entry(0, 2), _entry(2, 4)], "overall_score": 3.0}
    feedback.mark_custom(all_custom, _turns({0: 1, 2: 3}))
    assert all_custom["overall_score"] == 3.0 and [a["mine"] for a in all_custom["answers"]] == [1, 3]


def _save(pack_id, answers, started_at):
    sid = db.create_session(pack_id)
    with db.connect() as conn:
        conn.execute("UPDATE sessions SET started_at = ?, ended_at = ? WHERE id = ?", (started_at, started_at + 1, sid))
    db.set_report_pending(sid)
    db.save_report(sid, {"answers": answers, "overall_score": 3, "top_fixes": []}, "md")
    return sid


def test_custom_left_out_of_history_and_partial(client):
    pack = db.create_pack({"title": "t", "jd": "j"})
    mine = {**_entry(6, 5, "case"), "custom": True, "mine": 1}
    # 3 normal answers + 1 custom: not partial, custom out of trends and the interviewer's history
    _save(pack["id"], [_entry(0, 2), _entry(2, 4), _entry(4, 3), mine], 1000)
    # 2 normal + 1 custom: partial (the custom one does not count)
    _save(pack["id"], [_entry(0, 2), _entry(2, 4), mine], 2000)
    # only custom answers: partial
    _save(pack["id"], [mine, {**mine, "question_turn": 8}], 3000)
    s = db.pack_history(pack["id"])
    assert [x["partial"] for x in s] == [False, True, True]
    assert "case" not in s[0]["by_category"] and s[0]["criteria"]["relevance"] == 3.0
    assert s[2]["by_category"] == {"case": {"average": 5.0, "answers": 2}}
    hist = db.pack_report_history(pack["id"])
    assert len(hist) == 1 and [a["question"] for a in hist[0]["answers"]] == ["Q0", "Q2", "Q4"]


# ------------------------------------------------------------ step 7 --- #

def test_drill_lists_my_questions_first():
    pack = {**CONSULTANT, "options": {**CONSULTANT["options"], "my_questions": MY_QUESTIONS}}
    qs = drill.assemble_questions(pack, [], [])
    assert [q["source"] for q in qs[:3]] == ["mine"] * 3
    assert [(q["question"], q["category"], q["mode"]) for q in qs[:3]] == [
        (m["text"], m["category"], m["mode"]) for m in MY_QUESTIONS]
    assert all(q["source"] != "mine" for q in qs[3:]) and qs[0]["key"] == drill.question_key(MY_QUESTIONS[0]["text"])
    # an old pack: nothing of its own
    assert all(q["source"] != "mine" for q in drill.assemble_questions(CONSULTANT, [], []))


# ------------------------------------------------------------ step 8 --- #

def test_queue_note():
    assert brain.queue_note(None) == "" and brain.queue_note("  ") == ""
    assert brain.queue_note(" Why  us? ") == (
        "(Candidate's request: ask this as your next main question, in your own words: Why us?) ")


class _FakeBrain:
    def __init__(self):
        self.sent = []

    async def stream(self, text):
        self.sent.append(text)
        yield "[mine 1] [smile] Next question. "
        yield "[nod] Go on."


def test_queue_route_and_next_turn_only(client, monkeypatch):
    monkeypatch.setattr(main.tts, "is_ready", lambda: False)
    pack = db.create_pack({"title": "t", "jd": "j", "options": {"minutes": 20, "my_questions": [{"text": "Q"}]}})
    sid = db.create_session(pack["id"])
    assert client.post("/sessions/nope/queue", json={"text": "Q"}).status_code == 404
    assert client.post(f"/sessions/{sid}/queue", json={"text": "Q"}).status_code == 404  # not live
    fake = _FakeBrain()
    live = main.LiveSession(brain=fake, voice="", stt_prompt="", options=pack["options"],
                            started_at_ms=int(main.time.time() * 1000))
    monkeypatch.setitem(main.LIVE, sid, live)
    assert client.post(f"/sessions/{sid}/queue", json={"text": ""}).status_code == 422
    assert client.post(f"/sessions/{sid}/queue", json={"text": "x" * 301}).status_code == 422
    assert client.post(f"/sessions/{sid}/queue", json={"text": "Old one"}).json() == {"queued": True}
    assert client.post(f"/sessions/{sid}/queue", json={"text": "Ask about  my thesis"}).json() == {"queued": True}
    assert live.queued == "Ask about my thesis"

    r = client.post(f"/sessions/{sid}/turn", json={"text": "My answer."})
    assert r.status_code == 200
    assert fake.sent[0] == ("(Time: 0 of 20 min used.) (Candidate's request: ask this as your next main question, "
                            "in your own words: Ask about my thesis) My answer.")
    assert live.queued is None
    client.post(f"/sessions/{sid}/turn", json={"text": "Second."})
    assert fake.sent[1] == "(Time: 0 of 20 min used.) Second."
    turns = db.list_turns(sid)
    assert all("thesis" not in t["text"] for t in turns)
    # the interviewer's [mine 1] tag is stripped from speech and stored on its turn
    assert [(t["speaker"], t["text"], t["mine"]) for t in turns[:2]] == [
        ("candidate", "My answer.", None), ("interviewer", "Next question. Go on.", 1)]

    main.LIVE.pop(sid)
    db.end_session(sid)
    assert client.post(f"/sessions/{sid}/queue", json={"text": "Q"}).status_code == 409
