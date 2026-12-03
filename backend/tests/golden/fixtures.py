"""Fictional packs for the golden prompt tests. Everything here is invented."""

from __future__ import annotations

CONSULTANT = {
    "id": "golden-consultant",
    "title": "Implementation Consultant @ Brightloom",
    "role": "Implementation Consultant",
    "company": "Brightloom",
    "jd": (
        "Brightloom is hiring an Implementation Consultant to onboard mid-size retailers onto our "
        "inventory platform.\n\n- Run discovery workshops with client stakeholders\n- Configure "
        "integrations (REST APIs, SFTP) and own the go-live plan\n- Train client teams and write "
        "clear runbooks\n- 3+ years in a client-facing SaaS role; SQL a plus"
    ),
    "profile": (
        "Sam Rivera\nImplementation Specialist, Tallyway (2021-present)\n- Led 14 onboarding projects "
        "for wholesale clients, average go-live 9 weeks\n- Built SQL checks that cut data-migration "
        "defects by 30%\nSupport Analyst, Fernbank Logistics (2019-2021)\n- Handled 40 tickets a week, "
        "wrote the internal Jira triage guide"
    ),
    "company_notes": "Brightloom: founded 2016 in Leeds, 220 staff. Values: clarity, ownership, kindness.",
    "options": {"interview_type": "mixed", "stage": "full", "num_questions": 5, "minutes": None,
                "difficulty": "medium", "style": "neutral", "interviewer_name": "Alex", "voice": "af_heart"},
}

ANALYST = {
    "id": "golden-analyst",
    "title": "Product Analyst @ Quillmark",
    "role": "Product Analyst",
    "company": "Quillmark",
    "jd": "Quillmark (note-taking app) wants a Product Analyst: define metrics, run A/B tests, Python and {curly} SQL.",
    "profile": "Jo Okafor. Data Analyst at Pebblepath (2022-now): built the retention dashboard in Looker.",
    "company_notes": "",
    "options": {"interview_type": "behavioural", "stage": "screen", "num_questions": 4, "minutes": None,
                "difficulty": "hard", "style": "tough", "interviewer_name": "Priya", "voice": "bf_emma"},
}

PACKS = {"consultant": CONSULTANT, "analyst": ANALYST}

# 2026-03-02 12:00 UTC: the same calendar date in nearly every timezone.
HISTORY = [
    {
        "started_at": 1772452800000,
        "answers": [
            {"question": "Tell me about yourself.", "category": "intro", "average": 3.0},
            {"question": "Describe a go-live that slipped.", "category": "behavioural", "average": 2.3},
            {"question": "How would you load a CSV of SKUs over SFTP?", "category": "technical", "average": 4.0},
        ],
        "top_fixes": ["Lead with the result.", "Say 'I' not 'we'.", "Quantify the outcome."],
    },
    {
        "started_at": 1771848000000,
        "answers": [{"question": "Why Brightloom?", "category": "motivation", "average": 2.8}],
        "top_fixes": ["Research the company."],
    },
]

FIXES = ["Lead with the result.", "Say 'I' not 'we'.", "Quantify the outcome."]


# Fictional voice evidence (PLAN-voice.md V6) for the voice golden: one turn with one advised flat stretch.
VOICE_EVIDENCE = {
    5: {
        "stats": {"pitch_range_st": 3.1},
        "flags": ["flat"],
        "usual": 5.4,
        "sections": [{
            "id": "T5.1", "turn_idx": 5, "start_ms": 21000, "end_ms": 33000, "range_st": 1.6, "pitched_s": 6.2,
            "advice_ok": True, "provisional": True, "session_start_ms": None, "session_end_ms": None,
            "words": "so we moved the finance team onto the new ledger in three weeks and then we".split(),
        }],
    },
}


# A fictional two-station medical pack and its raw brief (PLAN-improvement step 2): the stations report prompt and schema.
DOCTOR = {
    "id": "golden-doctor",
    "title": "Core Surgical Training @ Northvale Deanery",
    "role": "CT1 Core Surgical Trainee",
    "company": "Northvale Deanery",
    "jd": "",
    "profile": "",
    "company_notes": "",
    "options": {"interview_type": "mixed", "stage": "full", "num_questions": 2, "minutes": None,
                "difficulty": "medium", "style": "neutral", "interviewer_name": "Dr Hale", "voice": "bf_emma"},
}

DOCTOR_BRIEF_RAW = {
    "field": "Medicine", "role": "CT1 Core Surgical Trainee", "organisation": "Northvale Deanery", "level": "Entry",
    "format": {"kind": "stations", "summary": "Two 10-minute stations.", "total_minutes": 20, "opening": False,
               "candidate_questions": False, "panel": [],
               "stations": [
                   {"key": "clinical", "name": "Clinical scenario", "minutes": 10, "category": "clinical",
                    "brief": "An acute surgical patient.",
                    "scenario": "A 68-year-old is breathless on day 2 after a bowel resection."},
                   {"key": "portfolio", "name": "Portfolio", "minutes": 10, "category": "portfolio",
                    "brief": "Talk through your portfolio.", "scenario": None},
               ]},
    "criteria": [
        {"key": "clinical_reasoning", "name": "Clinical reasoning", "description": "Safe, prioritised thinking.",
         "anchors": {"1": "unsafe", "3": "safe but slow", "5": "safe and prioritised"}, "source": "provided", "scale_note": ""},
        {"key": "communication", "name": "Communication", "description": "Clear and structured.",
         "anchors": {"1": "unclear", "3": "mostly clear", "5": "clear throughout"}, "source": "provided", "scale_note": ""},
        {"key": "insight", "name": "Insight", "description": "Reflects on limits and learning.",
         "anchors": {"1": "none", "3": "some", "5": "clear and honest"}, "source": "inferred", "scale_note": ""},
    ],
    "categories": [
        {"key": "clinical", "label": "Clinical", "description": "Acute scenarios.", "structure_hint": "ABCDE",
         "scoring_note": "", "target_seconds": None},
        {"key": "portfolio", "label": "Portfolio", "description": "Your achievements.", "structure_hint": "",
         "scoring_note": "", "target_seconds": [60, 120]},
    ],
    "competencies": ["acute care"], "likely_questions": [], "probes": [], "facts": [],
    "candidate_summary": "", "candidate_facts": "", "assumptions": [],
}

# Fictional own questions (PLAN-improvement.md step 5) for the my_questions golden: 2 must-ask, 1 may-ask.
MY_QUESTIONS = [
    {"text": "Tell me about a time you had to deliver bad news to a client.", "mode": "must", "category": "behavioural", "station": None},
    {"text": "How would you size the UK market for electric bikes?", "mode": "may", "category": "case", "station": None},
    {"text": "Why consulting rather than industry?", "mode": "must", "category": "motivation", "station": None},
]
