"""Per-question `parts` inside station entries (PLAN-improvement step 2): cleaning, caps, schema, markdown."""

from backend import brief, feedback
from backend.tests.golden.fixtures import DOCTOR, DOCTOR_BRIEF_RAW

BRIEF = brief.clean_brief(DOCTOR_BRIEF_RAW)  # stations: clinical, portfolio; three criteria


def _part(qt, q="Q?", tips=("t1", "t2", "t3")):
    return {"question_turn": qt, "question": q, "answer_summary": "said x", "tips": list(tips), "better_answer": "b"}


def _station(qt, key, scores, parts):
    return {"question_turn": qt, "station": key, "question": key, "category": key, "answer_summary": "s",
            "scores": {c: scores for c in brief.criteria_keys(BRIEF)}, "better_answer": "b", "tips": ["t"], "parts": parts}


def _raw(answers):
    return {"summary": "s", "answers": answers, "top_fixes": ["a", "b", "c"]}


def test_parts_cleaned_and_turns_bounded():
    raw = _raw([
        _station(1, "clinical", 4, [_part(1), _part(3, q=" Follow-up "), _part(9), _part("3"), _part(True),
                                    {"question": ""}, "junk", {"question": 7, "tips": "nope"}]),
        _station(8, "portfolio", 2, [_part(8), _part(5), _part(None)]),
    ])
    out = feedback.normalise(raw, [], BRIEF)
    a, b = out["answers"]
    assert [p["question_turn"] for p in a["parts"]] == [1, 3, None, None, None, None]  # 9 is in station 2
    assert a["parts"][1]["question"] == "Follow-up"
    assert a["parts"][0]["tips"] == ["t1", "t2"]  # capped to 2
    assert a["parts"][-1] == {"question_turn": None, "question": "7", "answer_summary": "", "tips": [], "better_answer": ""}
    assert all("scores" not in p for p in a["parts"])
    assert [p["question_turn"] for p in b["parts"]] == [8, None, None]  # open-ended last station, 5 is before it


def test_parts_caps_and_scores_unchanged():
    many = [_part(1 + i) for i in range(10)]
    stations = [_station(100 * k, "clinical", k, list(many)) for k in (1, 2, 3, 4)]
    out = feedback.normalise(_raw(stations), [], BRIEF)
    assert [len(a.get("parts", [])) for a in out["answers"]] == [6, 6, 6, 0]  # 6 per station, 18 per report
    assert out["overall_score"] == 2.5  # the mean of the station averages; parts never count
    no_parts = feedback.normalise(_raw([{**s, "parts": []} for s in stations]), [], BRIEF)
    assert no_parts["overall_score"] == out["overall_score"]
    assert "parts" not in no_parts["answers"][0]


def test_parts_dropped_without_stations_brief():
    a = _station(1, "clinical", 3, [_part(1)])
    a["scores"] = {c: 3 for c in feedback.CRITERIA}
    out = feedback.normalise(_raw([a]), [])
    assert "parts" not in out["answers"][0]


def test_parts_in_stations_schema_only():
    assert "parts" in feedback.report_schema(BRIEF)["properties"]["answers"]["items"]["properties"]
    assert "parts" not in feedback.REPORT_SCHEMA["properties"]["answers"]["items"]["properties"]
    assert '"parts"' in feedback._system_prompt(DOCTOR, brief=BRIEF)
    assert '"parts"' not in feedback._system_prompt(DOCTOR)


def test_parts_markdown_nested():
    out = feedback.normalise(_raw([_station(1, "clinical", 3, [_part(2, q="What next?")])]), [], BRIEF)
    md = feedback.to_markdown(out, DOCTOR, {"started_at": 0})
    assert "### 1. clinical" in md and "#### 1.1 What next?" in md
    assert md.index("### 1. clinical") < md.index("#### 1.1 What next?")
