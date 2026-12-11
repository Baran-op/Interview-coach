"""Render today's prompts for the golden tests, and (by hand only) regenerate the files.

    python -m backend.tests.golden.make

A golden file should change only on purpose: run this only when a prompt change is meant to
change what Claude sees, and review the diff.
"""

from __future__ import annotations

import json
from pathlib import Path

from backend import brain, brief, drill, feedback, plain, prep
from backend.tests.golden.fixtures import DOCTOR, DOCTOR_BRIEF_RAW, FIXES, HISTORY, MY_QUESTIONS, PACKS, VOICE_EVIDENCE

GOLDEN_DIR = Path(__file__).parent


def _with(pack: dict, **opts) -> dict:
    return {**pack, "options": {**pack["options"], **opts}}


def render_all() -> dict[str, str]:
    """{file name: rendered text} for every golden file."""
    out: dict[str, str] = {}
    for name, pack in PACKS.items():
        for stage in ("screen", "full", "final"):
            for timed in (False, True):
                p = _with(pack, stage=stage, minutes=30 if timed else None)
                for hist_name, hist in (("nohist", None), ("hist", HISTORY)):
                    key = f"{name}-interviewer-{stage}-{'timed' if timed else 'untimed'}-{hist_name}.txt"
                    out[key] = brain.build_system_prompt(p, hist)
        out[f"{name}-feedback.txt"] = feedback._system_prompt(pack)
        out[f"{name}-feedback-fixes.txt"] = feedback._system_prompt(pack, FIXES)
        out[f"{name}-drill.txt"] = drill.system_prompt(pack)
        out[f"{name}-drill-plain.txt"] = drill.system_prompt(pack, plain_language=True)
        out[f"{name}-plain-questions.txt"] = plain.system_prompt(pack)
        out[f"{name}-prep.txt"] = prep.system_prompt(pack)
    out["consultant-interviewer-mine.txt"] = brain.build_system_prompt(
        _with(PACKS["consultant"], my_questions=MY_QUESTIONS, my_questions_in_order=True), HISTORY)
    out["consultant-feedback-voice.txt"] = feedback._system_prompt(PACKS["consultant"], evidence=VOICE_EVIDENCE)
    out["report_schema_voice.json"] = json.dumps(feedback.report_schema(None, voice=True), indent=2, sort_keys=True) + "\n"
    out["report_schema.json"] = json.dumps(feedback.REPORT_SCHEMA, indent=2, sort_keys=True) + "\n"
    stations = brief.clean_brief(DOCTOR_BRIEF_RAW)  # PLAN-improvement step 2: station entries with parts
    out["doctor-feedback-stations.txt"] = feedback._system_prompt(DOCTOR, brief=stations)
    out["report_schema_stations.json"] = json.dumps(feedback.report_schema(stations), indent=2, sort_keys=True) + "\n"
    out["drill_schema.json"] = json.dumps(drill.SCHEMA, indent=2, sort_keys=True) + "\n"
    return out


def main() -> None:
    files = render_all()
    for name, text in files.items():
        (GOLDEN_DIR / name).write_text(text, encoding="utf-8")
    print(f"Wrote {len(files)} golden files to {GOLDEN_DIR}")


if __name__ == "__main__":
    main()
