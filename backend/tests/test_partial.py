"""Partial threshold (PLAN-improvement step 1): a complete 1- or 2-station interview is not partial."""

import json

import pytest

from backend import brief, db


def _stations_brief(n):
    b = brief.default_brief()
    b["format"] = {**b["format"], "kind": "stations",
                   "stations": [{"key": f"s{i}", "name": f"Station {i}", "minutes": 8, "category": "other",
                                 "brief": "", "scenario": None} for i in range(1, n + 1)]}
    return b


def test_is_partial_threshold():
    assert not db.is_partial(2, expected=2)   # 2 of 2 stations
    assert db.is_partial(1, expected=2)       # 1 of 2 stations
    assert not db.is_partial(1, expected=1)
    assert db.is_partial(2, expected=5)       # capped at MIN_SCORED_ANSWERS
    assert not db.is_partial(3, expected=5)
    assert db.is_partial(2) and not db.is_partial(3)  # conversation
    assert not db.is_partial(None, expected=2)


def test_expected_answers():
    assert db.expected_answers(None) is None
    assert db.expected_answers(json.dumps(brief.default_brief())) is None
    assert db.expected_answers(json.dumps(_stations_brief(2))) == 2
    assert db.expected_answers(_stations_brief(1)) == 1
    assert db.expected_answers("not json") is None
    assert db.expected_answers(json.dumps({"format": {"kind": "stations", "stations": []}})) is None


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init()


def _scored_session(pack_id, n_answers, brief_snapshot):
    sid = db.create_session(pack_id, brief_snapshot)
    db.end_session(sid)
    db.set_report_pending(sid)
    answers = [{"question": f"Q{i}", "category": "other", "average": 3.0,
                "scores": {c: 3 for c in db.CRITERIA}} for i in range(n_answers)]
    db.save_report(sid, {"answers": answers, "top_fixes": ["fix"]}, "md")
    return sid


def test_history_counts_complete_station_sessions(tmp_db):
    pack = db.create_pack({"title": "Doctor"})
    pid = pack["id"]
    two = _scored_session(pid, 2, _stations_brief(2))
    half = _scored_session(pid, 1, _stations_brief(2))
    conv2 = _scored_session(pid, 2, None)
    conv3 = _scored_session(pid, 3, None)

    partial = {s["id"]: s["partial"] for s in db.pack_history(pid)}
    assert partial == {two: False, half: True, conv2: True, conv3: False}

    hist = db.pack_report_history(pid, limit=10)
    assert sorted(len(h["answers"]) for h in hist) == [2, 3]
