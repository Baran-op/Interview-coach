"""The in-app assistant's guard rails and change flow (PLAN-improvement step 10). No Claude: tools are called
directly and the SDK client is faked."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from backend import assistant, brief, db, main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(db, "ANSWERS_DIR", tmp_path / "answers")
    db.init()
    main.LIVE.clear()
    return TestClient(main.app)


def _pack(title="Analyst @ Acme"):
    data = main._pack_data(main.PackIn(title=title, role="Analyst", company="Acme", materials=[
        main.MaterialIn(name="Job description", kind="job", text="Analyse data. SQL and Python."),
        main.MaterialIn(name="CV", kind="candidate", text="Two years at Globex."),
    ]))
    return db.create_pack(data)


def _tools(auto_apply=False):
    run = assistant.Run(env=main.ASSISTANT_ENV, auto_apply=auto_apply)
    return run, {t.name: t for t in assistant.build_tools(run)}


def _call(tools, tool_name, **args):
    out = asyncio.run(tools[tool_name].handler(args))
    return out["content"][0]["text"], bool(out.get("is_error"))


# -------------------------------------------------------------- guard rails --- #

def test_no_tool_can_delete_or_touch_reports():
    _, tools = _tools()
    for name in tools:
        assert not any(w in name for w in ("delete", "remove", "clear", "score", "report_write", "fresh"))
    writes = {"update_pack_details", "update_pack_options", "add_material", "edit_material", "add_my_question",
              "edit_my_question", "edit_brief", "navigate"}
    reads = {"list_packs", "get_pack", "get_brief", "list_sessions", "get_report", "get_transcript", "get_history",
             "get_drill"}
    assert set(tools) == writes | reads


def test_routes_whitelist():
    for ok in ("#/", "#/history", "#/new", "#/edit/abc123", "#/brief/abc", "#/drill/abc?q=Tell%20me",
               "#/review/s1?tab=voice&q=2", "#/prep/abc"):
        assert assistant.allowed_route(ok), ok
    for bad in ("#/interview", "https://evil.example", "javascript:alert(1)", "#/review/s1?tab=x", "#/edit/../x",
                "#/drill/abc?q=a&from=x", ""):
        assert not assistant.allowed_route(bad), bad


def test_material_text_cannot_be_emptied_and_lists_cannot_shrink():
    snap = {"title": "t", "role": "", "company": "", "options": {"my_questions": [{"text": "q", "mode": "may"}]},
            "materials": [{"name": "a", "kind": "job", "source": "paste", "text": "x"}]}
    with pytest.raises(assistant.ChangeError):
        assistant.edit_material(snap, {"index": 1, "text": "  "})
    with pytest.raises(assistant.ChangeError):
        assistant.edit_my_question(snap, {"index": 1, "text": ""})
    with pytest.raises(assistant.ChangeError):
        assistant.no_shrink(snap, {**snap, "materials": []})
    with pytest.raises(assistant.ChangeError):
        assistant.no_shrink(snap, {**snap, "options": {"my_questions": []}})


def test_frozen_rubric_cannot_change_but_other_brief_fields_can():
    current = brief.clean_brief(brief.default_brief())
    frozen = brief.rubric_of(current)
    changed = assistant.edit_brief(current, {"likely_questions": [{"question": "Why us?", "category": "motivation"}]},
                                   frozen)
    assert changed["likely_questions"] and brief.rubric_of(changed) == frozen
    fewer = current["criteria"][:3]
    with pytest.raises(assistant.ChangeError, match="frozen"):
        assistant.edit_brief(current, {"criteria": fewer}, frozen)
    with pytest.raises(assistant.ChangeError, match="Unknown"):
        assistant.edit_brief(current, {"scores": 5}, None)


def test_run_gives_claude_no_builtin_tools(monkeypatch, client):
    seen = {}

    class FakeClient:
        def __init__(self, options):
            seen["options"] = options

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def query(self, prompt):
            seen["prompt"] = prompt

        async def receive_response(self):
            from claude_agent_sdk import AssistantMessage, TextBlock
            yield AssistantMessage(content=[TextBlock(text="Hello")], model="m")

    import claude_agent_sdk
    monkeypatch.setattr(claude_agent_sdk, "ClaudeSDKClient", FakeClient)

    async def collect():
        return [e async for e in assistant.run([{"role": "user", "text": "hi"}], "#/edit/x", False,
                                               main.ASSISTANT_ENV)]

    events = asyncio.run(collect())
    assert [e["type"] for e in events] == ["text", "done"]
    o = seen["options"]
    assert o.tools == [] and o.setting_sources == []
    assert all(t.startswith("mcp__app__") for t in o.allowed_tools)
    assert {"Bash", "Write", "Edit", "WebFetch", "WebSearch"} <= set(o.disallowed_tools)
    assert "#/edit/x" in seen["prompt"]
    deny = asyncio.run(o.can_use_tool("Bash", {}, None))
    assert deny.behavior == "deny"
    assert "only proposed" in o.system_prompt and "cannot delete" in o.system_prompt


# ------------------------------------------------------------- change flow --- #

def test_propose_then_apply_then_undo(client):
    pack = _pack()
    run, tools = _tools(auto_apply=False)
    text, err = _call(tools, "add_my_question", pack_id=pack["id"], text="Why consulting?", mode="must",
                      summary="Add a must-ask question")
    assert not err and "proposed" in text
    change = run.events[-1]["change"]
    assert change["status"] == "proposed" and change["diff"][0]["field"] == "My questions"
    assert db.get_pack(pack["id"])["options"].get("my_questions") in (None, [])  # nothing written yet

    r = client.post(f"/assistant/changes/{change['id']}/apply")
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert db.get_pack(pack["id"])["options"]["my_questions"][0]["text"] == "Why consulting?"
    assert client.post(f"/assistant/changes/{change['id']}/apply").status_code == 409

    r = client.post(f"/assistant/changes/{change['id']}/undo")
    assert r.status_code == 200 and r.json()["status"] == "undone"
    assert db.get_pack(pack["id"])["options"]["my_questions"] == []
    assert client.post(f"/assistant/changes/{change['id']}/undo").status_code == 409
    listed = client.get(f"/assistant/changes?pack_id={pack['id']}").json()
    assert [c["id"] for c in listed] == [change["id"]] and "before" not in listed[0]


def test_auto_apply_and_discard(client):
    pack = _pack()
    run, tools = _tools(auto_apply=True)
    text, err = _call(tools, "update_pack_options", pack_id=pack["id"], difficulty="hard", summary="Make it harder")
    assert not err and "applied" in text
    assert db.get_pack(pack["id"])["options"]["difficulty"] == "hard"

    run, tools = _tools(auto_apply=False)
    _call(tools, "update_pack_details", pack_id=pack["id"], title="New title", summary="Rename")
    cid = run.events[-1]["change"]["id"]
    assert client.post(f"/assistant/changes/{cid}/discard").json()["status"] == "discarded"
    assert db.get_pack(pack["id"])["title"] == "Analyst @ Acme"
    assert client.post(f"/assistant/changes/{cid}/apply").status_code == 409
    assert client.post("/assistant/changes/nope/apply").status_code == 404
    assert client.post(f"/assistant/changes/{cid}/delete").status_code == 422


def test_stale_change_and_live_interview_are_refused(client):
    pack = _pack()
    run, tools = _tools()
    _call(tools, "add_material", pack_id=pack["id"], name="Notes", kind="other", text="Acme sells widgets.",
          summary="Add notes")
    cid = run.events[-1]["change"]["id"]
    _call(_tools(auto_apply=True)[1], "update_pack_details", pack_id=pack["id"], role="Senior analyst",
          summary="Change role")
    r = client.post(f"/assistant/changes/{cid}/apply")
    assert r.status_code == 409 and "changed since" in r.json()["detail"]

    sid = db.create_session(pack["id"])
    main.LIVE[sid] = object()
    try:
        text, err = _call(_tools()[1], "update_pack_details", pack_id=pack["id"], title="X", summary="Rename")
        assert err and "running" in text
    finally:
        main.LIVE.pop(sid)


def test_invalid_edits_come_back_as_tool_errors(client):
    pack = _pack()
    run, tools = _tools()
    text, err = _call(tools, "edit_material", pack_id=pack["id"], index=9, text="x", summary="Edit")
    assert err and "no material 9" in text
    text, err = _call(tools, "edit_brief", pack_id=pack["id"], changes={"role": "x"}, summary="Edit")
    assert err and "no brief" in text
    text, err = _call(tools, "get_pack", pack_id="nope")
    assert err
    text, err = _call(tools, "navigate", route="#/interview")
    assert err and not run.events
    for i in range(6):
        _call(_tools(auto_apply=True)[1], "add_my_question", pack_id=pack["id"], text=f"Q{i}?", mode="must",
              summary="Add")
    assert len(db.get_pack(pack["id"])["options"]["my_questions"]) == 5  # the sixth must-ask breaks the cap
    text, _ = _call(tools, "get_pack", pack_id=pack["id"])
    assert json.loads(text)["materials"][0]["index"] == 1
