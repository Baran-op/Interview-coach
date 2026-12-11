"""Quick practice: stats assembly, per-minute rates, trend, topics and tips cleaning (pure functions only)."""

from backend import delivery, practice


TEXT = "Um, so I think the process has three steps. First we plan, like, the work. Then we build it, maybe."


def test_topics_non_empty_and_unique():
    assert 25 <= len(practice.TOPICS) <= 40
    assert len({t.strip().lower() for t in practice.TOPICS}) == len(practice.TOPICS)
    assert all(t.strip() and len(t) <= practice.MAX_TOPIC_CHARS for t in practice.TOPICS)


def test_clean_topic():
    assert practice.clean_topic("  Talk\n about   cats ") == "Talk about cats"
    assert practice.clean_topic(None) == ""
    assert len(practice.clean_topic("x" * 1000)) == practice.MAX_TOPIC_CHARS


def test_per_minute():
    assert practice.per_minute(3, 120) == 1.5
    assert practice.per_minute(0, 60) == 0.0
    assert practice.per_minute(5, 0) is None
    assert practice.per_minute(5, None) is None
    assert practice.per_minute(None, 60) is None


def test_build_stats_from_transcript_and_seconds():
    s = practice.build_stats(TEXT, 30.0)
    text = delivery.text_stats(TEXT)
    assert s["words"] == text["words"] and s["fillers"] == text["fillers"] and s["hedges"] == text["hedges"]
    assert s["seconds"] == 30.0
    assert s["wpm"] == round(text["words"] * 2)
    assert s["fillers_per_min"] == round(text["fillers"] * 2, 1)
    assert s["hedges_per_min"] == round(text["hedges"] * 2, 1)
    assert s["target_seconds"] == 120 and s["target"] == [90, 150]
    assert s["flag"] == "short"
    assert s["voice"] is None and s["voice_flags"] == [] and s["voice_usual"] is None
    assert "face" not in s  # no camera: no face keys


def test_build_stats_jargon_follows_text_stats(monkeypatch):
    # Before text_stats counts jargon the keys exist but are empty; once it does they flow through.
    s = practice.build_stats(TEXT, 60.0)
    assert s["jargon"] is None and s["jargon_per_min"] is None and s["jargon_terms"] == []
    real = delivery.text_stats
    monkeypatch.setattr(delivery, "text_stats", lambda t: {**real(t), "jargon": 4, "jargon_terms": list("abcdefg")})
    s = practice.build_stats(TEXT, 120.0)
    assert s["jargon"] == 4 and s["jargon_per_min"] == 2.0 and s["jargon_terms"] == list("abcde")


def test_build_stats_length_fallbacks():
    assert practice.build_stats(TEXT, None, audio_seconds=120.0)["seconds"] == 120.0
    assert practice.build_stats(TEXT, None, audio_seconds=120.0)["flag"] is None
    words = delivery.text_stats(TEXT)["words"]
    assert practice.build_stats(TEXT, None)["seconds"] == round(words / 2.5, 1)
    empty = practice.build_stats("", None)
    assert empty["seconds"] is None and empty["wpm"] is None and empty["fillers_per_min"] is None
    assert practice.build_stats(TEXT, 200.0)["flag"] == "long"


def test_build_stats_voice_and_face():
    voice = {"pitch_range_st": 2.0, "trail_off_pct": 10, "voiced_s": 60}
    face = {"on_screen_pct": 80, "looked_down_pct": 5, "expressiveness": 3.0, "face_found_pct": 95,
            "frames": 900, "t_start_ms": 0, "t_end_ms": 120000}
    s = practice.build_stats(TEXT, 120.0, voice=voice, face=face, pauses_over_1s=2)
    assert s["voice"] == voice and s["voice_flags"] == ["flat"]
    assert s["face"]["on_screen_pct"] == 80 and s["face_flags"] == [] and "moments" in s["face"]
    assert s["pauses_over_1s"] == 2


def _a(i, wpm=None, fpm=None, jpm=None):
    return {"id": str(i), "created_at": i, "stats": {"wpm": wpm, "fillers_per_min": fpm, "jargon_per_min": jpm}}


def test_trend_not_ready_below_three():
    t = practice.trend([_a(1, 120, 2.0), _a(2, 130, 1.0)])
    assert not t["ready"] and t["count"] == 2 and t["min"] == 3
    assert all(c["delta"] is None for c in t["change"].values())


def test_trend_sorted_with_missing_values():
    attempts = [_a(4, 150, 0.5, None), _a(1, 120, 3.0, None), _a(3, None, 1.0, None), _a(2, 130, 2.0, 1.0),
                {"id": "5", "created_at": 5, "stats": None}]
    t = practice.trend(attempts)
    assert t["ready"] and [p["id"] for p in t["points"]] == ["1", "2", "3", "4", "5"]
    assert t["points"][4] == {"id": "5", "created_at": 5, "wpm": None, "fillers_per_min": None, "jargon_per_min": None}
    # first three: wpm 120, 130 (None skipped) -> 125; latest three: None, 150, None -> 150
    assert t["change"]["wpm"] == {"first": 125.0, "latest": 150.0, "delta": 25.0}
    assert t["change"]["fillers_per_min"] == {"first": 2.0, "latest": 0.8, "delta": -1.2}
    # jargon: only one value at all, in the first three; none in the latest three
    assert t["change"]["jargon_per_min"] == {"first": 1.0, "latest": None, "delta": None}


def test_trend_empty():
    t = practice.trend([])
    assert t["points"] == [] and not t["ready"]


def test_clean_tips():
    raw = {"tips": ["  Open with   your answer, then give the steps. ", 3, "", "Open with your answer, then give the steps.",
                    "You sounded nervous at the start.", "Close with one line that sums up the three steps.",
                    "Number the reasons out loud.", "A fourth tip."]}
    assert practice.clean_tips(raw) == ["Open with your answer, then give the steps.",
                                       "Close with one line that sums up the three steps.", "Number the reasons out loud."]
    assert practice.clean_tips(None) == [] and practice.clean_tips({"tips": "nope"}) == []
    long = practice.clean_tips({"tips": ["word " * 200]})[0]
    assert len(long) <= practice.MAX_TIP_CHARS + 1 and long.endswith("…")


def test_tips_prompt_and_file():
    p = practice.tips_prompt("Remote work", "We should.", {"seconds": 95.4, "wpm": 140, "fillers": 2, "hedges": 1})
    assert "Topic: Remote work" in p and "95 s" in p and "140 words per minute" in p and "We should." in p
    assert "own topic" in practice.tips_prompt("", "x", {})
    assert (practice.PROMPTS_DIR / "practice_tips.txt").read_text().strip()
    assert practice.TIPS_SCHEMA["properties"]["tips"]["maxItems"] == 3
