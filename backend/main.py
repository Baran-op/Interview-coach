"""FastAPI app: interview packs, sessions and voice turns.

Run from the repo root:  uvicorn backend.main:app --port 8000

/sessions and /sessions/{id}/turn stream their reply as NDJSON (one JSON object
per line) so the browser can start playing the first sentence while Claude is
still writing the rest:

  {"type": "session", "session_id"}                      (POST /sessions only)
  {"type": "transcript", "text", "stt_ms"}               (POST /turn only)
  {"type": "sentence", "index", "text", "expressions", "audio_wav_base64",
   "duration_ms", "word_timings", "tts_error"}           (one per sentence)
  {"type": "done", "reply_text", "expressions", "is_final", "timings"}
  {"type": "error", "message"}                           (instead of done)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator, Literal

import numpy as np
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from . import assistant, brief, db, delivery, drill, feedback, gpu, materials, my_questions, plain, practice, prep, research, stt, tts, voice
from .categories import resolve_category
from .face import clean_face
from .segments import clean_segments
from .brain import (
    OPENING_CUE,
    current_station,
    time_note,
    BrainError,
    InterviewBrain,
    SentenceSplitter,
    build_system_prompt,
    parse_tags,
    queue_note,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("interview-coach")
ROOT = Path(__file__).resolve().parent.parent


def load_env_file(path: Path) -> None:
    """Minimal .env reader (KEY=VALUE lines). Real env vars take precedence."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key, value)


load_env_file(ROOT / ".env")


def auth_problems() -> list[str]:
    problems = []
    if os.environ.get("ANTHROPIC_API_KEY"):
        problems.append(
            "ANTHROPIC_API_KEY is set: it would bill the API instead of your subscription. "
            "Unset it (shell and .env) and restart."
        )
    return problems


@dataclass
class LiveSession:
    brain: InterviewBrain
    voice: str
    stt_prompt: str
    options: dict
    started_at_ms: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_active: float = field(default_factory=time.monotonic)
    # Stations briefs: the plan ([{key, name, minutes, scenario}]), the station the interviewer last
    # opened with [station N] (0-based) and when, on the session clock.
    plan: list[dict] = field(default_factory=list)
    station: int | None = None
    station_started_ms: int | None = None
    # "Ask me this next" (POST /sessions/{id}/queue): sent with the next candidate message only, never stored.
    queued: str | None = None

    def current_station(self, now_ms: int) -> tuple[int | None, int | None]:
        """(running station, when it started or None when inferred) via brain.current_station."""
        return current_station(self.plan, self.started_at_ms, now_ms, self.station, self.station_started_ms)

    def station_key(self, now_ms: int) -> str | None:
        i, _ = self.current_station(now_ms)
        return self.plan[i]["key"] if i is not None else None


# Interviews with no activity for this long are ended and scored automatically
# (tab closed, laptop slept...). Set IDLE_TIMEOUT_MIN=0 to disable.
IDLE_TIMEOUT_S = float(os.environ.get("IDLE_TIMEOUT_MIN") or 30) * 60

# Active interviews (lost on server restart).
LIVE: dict[str, LiveSession] = {}
# Feedback reports being written: session_id -> task.
REPORT_TASKS: dict[str, asyncio.Task] = {}


def recordings_dir() -> Path:
    return db.DATA_DIR / "recordings"


def start_report(session_id: str) -> None:
    task = REPORT_TASKS.get(session_id)
    if task and not task.done():
        return
    db.set_report_pending(session_id)
    task = asyncio.create_task(feedback.generate(session_id))
    REPORT_TASKS[session_id] = task
    task.add_done_callback(lambda _: REPORT_TASKS.pop(session_id, None))


async def load_models() -> None:
    """Load Whisper then Kokoro on the MLX thread, without blocking startup."""
    await gpu.run(stt.load)
    await gpu.run(tts.load)


async def finish_session(session_id: str, timeline: list[dict] | None = None, score: bool = True) -> None:
    """Close the Claude client, store turn timings, mark the session ended and start its report
    (unless score is false, e.g. the user is about to discard the session)."""
    live = LIVE.pop(session_id, None)
    if live:
        await live.brain.close()
    if timeline:
        db.set_turn_times(session_id, timeline)
    db.end_session(session_id)
    if not score:
        return
    report = db.get_report(session_id)
    if not report or report["status"] == "error":
        start_report(session_id)


async def reap_idle_sessions() -> None:
    """Finish interviews nobody has touched for IDLE_TIMEOUT_S so they are not lost."""
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        for sid, live in list(LIVE.items()):
            if not live.lock.locked() and now - live.last_active > IDLE_TIMEOUT_S:
                log.info("Ending idle session %s", sid)
                try:
                    await finish_session(sid)
                except Exception:
                    log.exception("Could not end idle session %s", sid)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError(
            "Refusing to start: ANTHROPIC_API_KEY is set and would bill the API instead of "
            "your Claude subscription. Unset it and sign in with `claude login` instead."
        )
    db.init()
    loader = asyncio.create_task(load_models())
    reaper = asyncio.create_task(reap_idle_sessions()) if IDLE_TIMEOUT_S > 0 else None
    yield
    loader.cancel()
    if reaper:
        reaper.cancel()
    for live in list(LIVE.values()):
        await live.brain.close()
    LIVE.clear()


app = FastAPI(title="Interview Coach", lifespan=lifespan)


# ---------------------------------------------------------------- models --- #

class MyQuestionIn(BaseModel):
    text: str = Field("", max_length=1000)  # trimmed and capped by my_questions.clean
    mode: Literal["must", "may"] = "may"
    category: str | None = None
    station: str | None = None


class PackOptions(BaseModel):
    interview_type: Literal["behavioural", "technical", "mixed", "case", "roleplay"] = "mixed"
    stage: Literal["screen", "full", "final"] = "full"
    num_questions: int = Field(5, ge=1, le=20)
    minutes: int | None = Field(None, ge=5, le=120)
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    style: Literal["friendly", "neutral", "tough"] = "neutral"
    interviewer_name: str = "Alex"
    voice: str = tts.DEFAULT_VOICE
    my_questions: list[MyQuestionIn] = Field(default_factory=list, max_length=50)
    my_questions_in_order: bool = False


class MaterialIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=materials.MAX_NAME_CHARS)
    kind: Literal["job", "candidate", "organisation", "format", "other"]
    source: Literal["paste", "pdf", "text_file", "research"] = "paste"
    text: str = Field(..., min_length=1)


class PackIn(BaseModel):
    title: str = Field(..., min_length=1)
    role: str = ""
    company: str = ""
    jd: str = ""
    profile: str = ""
    company_notes: str = ""
    # None: an old client, the three fields above are used as before. A list replaces the materials.
    materials: list[MaterialIn] | None = None
    options: PackOptions = PackOptions()


def _pack_data(pack: PackIn, pack_id: str | None = None) -> dict:
    """Validated pack data for db.create_pack / update_pack: needs some text, within the size cap.
    `pack_id`: the pack being updated, whose current brief checks `my_questions` (stations, categories)."""
    data = pack.model_dump()
    current = _current_brief(pack_id) if pack_id else None
    b = current or brief.default_brief()
    stations = [st["key"] for st in b["format"]["stations"]] if b["format"]["kind"] == "stations" else None
    try:
        data["options"]["my_questions"] = my_questions.clean(
            data["options"].get("my_questions"), stations, [c["key"] for c in b["categories"]])
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if data["materials"] is not None:
        data["materials"] = materials.clean(data["materials"])
        total = materials.total_chars(data["materials"])
        if not data["materials"]:
            raise HTTPException(422, "Add at least one material with text (a job description, a CV, notes...)")
    else:
        total = sum(len(data[k] or "") for k in ("jd", "profile", "company_notes"))
        if not data["jd"].strip():
            raise HTTPException(422, "Add at least one material with text, or a job description")
    if total > materials.MAX_PACK_CHARS:
        raise HTTPException(413, f"The materials are {total:,} characters; the limit is "
                                 f"{materials.MAX_PACK_CHARS:,} per pack. Remove or shorten some.")
    return data


def _pack_out(pack: dict) -> dict:
    """A pack for the API: its materials (synthetic ones flagged for a legacy pack) and `brief_meta`."""
    mats = db.pack_materials(pack)
    record = db.get_brief(pack["id"])
    stale = bool(record) and record["source_hash"] != brief.source_hash(mats)
    opts = {"my_questions": [], "my_questions_in_order": False, **(pack.get("options") or {})}
    return {**pack, "options": opts, "materials": mats, "brief_meta": brief.meta(record["brief"] if record else None, stale)}


class SessionIn(BaseModel):
    pack_id: str


class TurnTiming(BaseModel):
    turn_idx: int
    t_start_ms: int | None = None
    t_end_ms: int | None = None
    t_listen_ms: int | None = None  # when the mic opened; thinking time = t_start_ms - t_listen_ms


class EndIn(BaseModel):
    # When each turn started/ended, in ms from the start of the recording.
    timeline: list[TurnTiming] = []
    # False when the user is discarding the session: no report is started.
    score: bool = True


# ------------------------------------------------------------- streaming --- #

def _line(obj: dict) -> bytes:
    return (json.dumps(obj) + "\n").encode("utf-8")


async def speak(
    session_id: str,
    live: LiveSession,
    raw: AsyncIterator[str],
    prelude: list[dict],
    t0: float,
) -> AsyncIterator[bytes]:
    """Turn Claude's streamed text into voiced sentences, in order.

    A producer task reads Claude's deltas, cuts sentences and queues each one's
    TTS job on the MLX thread right away, so sentence 1 is being voiced while
    Claude is still writing sentence 2.
    """
    queue: asyncio.Queue = asyncio.Queue()
    voice_on = tts.is_ready()

    def enqueue(chunk: str) -> None:
        parsed = parse_tags(chunk)
        job = gpu.submit(tts.synthesize, parsed.text, live.voice) if (parsed.text and voice_on) else None
        queue.put_nowait((parsed, job))

    async def produce() -> None:
        splitter = SentenceSplitter()
        try:
            async for delta in raw:
                for chunk in splitter.feed(delta):
                    enqueue(chunk)
            for chunk in splitter.flush():
                enqueue(chunk)
            queue.put_nowait(None)
        except Exception as exc:
            queue.put_nowait(exc)

    producer = asyncio.create_task(produce())
    full_text, expressions, is_final, index = "", [], False, 0
    mine: int | None = None  # [mine N] on this reply, when N is one of the pack's my_questions
    n_mine = len(my_questions.of(live.options))
    turn_idx: int | None = None
    reply_idx = db.next_turn_idx(session_id)  # session lock prevents races
    first_audio_ms = None
    try:
        for ev in prelude:
            yield _line(ev)
        while True:
            item = await queue.get()
            if item is None:
                break
            if isinstance(item, Exception):
                msg = str(item) if isinstance(item, BrainError) else f"{type(item).__name__}: {item}"
                yield _line({"type": "error", "message": msg})
                return
            parsed, job = item
            is_final = is_final or parsed.is_final
            if parsed.mine is not None and 1 <= parsed.mine <= n_mine and mine is None:
                mine = parsed.mine
            if parsed.station is not None and live.plan and 1 <= parsed.station <= len(live.plan):
                i = parsed.station - 1
                if live.station != i:
                    live.station, live.station_started_ms = i, int(time.time() * 1000)
                st = live.plan[i]
                yield _line({"type": "station", "index": i, "number": i + 1, "of": len(live.plan), "key": st["key"],
                             "name": st["name"], "minutes": st["minutes"], "scenario": st["scenario"]})
            if not parsed.text:
                continue
            audio, tts_error = None, None
            if job is not None:
                try:
                    audio = await asyncio.wrap_future(job)
                except Exception as exc:
                    tts_error = f"{type(exc).__name__}: {exc}"
                    log.warning("TTS failed for %r: %s", parsed.text, exc)
            offset = len(full_text) + (1 if full_text else 0)
            full_text = f"{full_text} {parsed.text}" if full_text else parsed.text
            expressions += [{"tag": e["tag"], "char_index": e["char_index"] + offset} for e in parsed.expressions]
            if index == 0:
                first_audio_ms = round((time.perf_counter() - t0) * 1000)
            yield _line({
                "type": "sentence",
                "index": index,
                "turn_idx": reply_idx,
                "text": parsed.text,
                "expressions": parsed.expressions,
                "audio_wav_base64": audio["audio_wav_base64"] if audio else None,
                "duration_ms": audio["duration_ms"] if audio else 0,
                "word_timings": audio["word_timings"] if audio else [],
                "tts_error": tts_error,
            })
            index += 1
        if full_text:
            turn_idx = db.add_turn(session_id, "interviewer", full_text, expressions,
                                   live.station_key(int(time.time() * 1000)), mine)
        yield _line({
            "type": "done",
            "turn_idx": turn_idx,
            "reply_text": full_text,
            "expressions": expressions,
            "is_final": is_final,
            "timings": {
                "first_sentence_ms": first_audio_ms,
                "total_ms": round((time.perf_counter() - t0) * 1000),
            },
        })
    finally:
        if not producer.done():
            producer.cancel()
        if full_text and turn_idx is None:  # stream cut short: keep what was said
            db.add_turn(session_id, "interviewer", full_text, expressions, live.station_key(int(time.time() * 1000)), mine)
        live.last_active = time.monotonic()
        if live.lock.locked():
            live.lock.release()


# ---------------------------------------------------------------- routes --- #

@app.get("/health")
async def health():
    problems = auth_problems()
    body = {
        "ok": not problems,
        "claude_auth": ("subscription token" if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") else "Claude Code login") if not problems else "problem",
        "problems": problems,
        "whisper": {"model": stt.MODEL, **stt.state},
        "kokoro": {"model": tts.MODEL, **tts.state},
        "voice_ready": stt.is_ready() and tts.is_ready(),
        "active_sessions": len(LIVE),
    }
    return JSONResponse(body, status_code=200 if not problems else 503)


@app.get("/voices")
async def voices():
    return {"default": tts.DEFAULT_VOICE, "voices": tts.VOICES}


MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_BYTES = 30 * 1024 * 1024  # per upload batch


def _pdf_text(data: bytes) -> str:
    from io import BytesIO

    from pypdf import PdfReader

    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("The PDF is password protected")
    pages = [re.sub(r"[ \t]+\n", "\n", p.extract_text() or "").strip() for p in reader.pages]
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(p for p in pages if p)).strip()


async def _file_text(upload: UploadFile) -> dict:
    """{name, chars, text} or {name, error} for one uploaded .pdf / .txt / .md file."""
    name = upload.filename or "file"
    data = await upload.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        return {"name": name, "error": "The file is larger than 10 MB"}
    lower = name.lower()
    if lower.endswith(".pdf") or upload.content_type == "application/pdf":
        try:
            text = await asyncio.to_thread(_pdf_text, data)
        except Exception as exc:
            return {"name": name, "error": f"Could not read the PDF: {exc}"}
        if not text:
            return {"name": name, "error": "No text found in the PDF (is it a scan?). Paste the text instead."}
    elif lower.endswith((".txt", ".md")) or (upload.content_type or "").startswith("text/"):
        try:
            text = data.decode("utf-8-sig").strip()
        except UnicodeDecodeError:
            return {"name": name, "error": "The file is not UTF-8 text"}
        if not text:
            return {"name": name, "error": "The file is empty"}
    else:
        return {"name": name, "error": "Only .pdf, .txt and .md files can be read"}
    return {"name": name, "chars": len(text), "text": text}


@app.post("/extract-text")
async def extract_text(request: Request):
    """Text of uploaded files (`files`, several allowed; `file` still works): one result per file."""
    form = await request.form()
    uploads = [f for f in form.getlist("files") + form.getlist("file") if not isinstance(f, str)]
    if not uploads:
        raise HTTPException(422, "No files uploaded")
    if sum(f.size or 0 for f in uploads) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "These files are larger than 30 MB together; upload fewer at a time")
    return [await _file_text(f) for f in uploads]


@app.post("/packs")
async def create_pack(pack: PackIn):
    return _pack_out(db.create_pack(_pack_data(pack)))


@app.get("/packs")
async def list_packs():
    """Packs with `brief_meta` (not their materials)."""
    return [{k: v for k, v in _pack_out(db.get_pack(p["id"])).items() if k != "materials"} for p in db.list_packs()]


@app.get("/packs/{pack_id}")
async def get_pack(pack_id: str):
    pack = db.get_pack(pack_id)
    if not pack:
        raise HTTPException(404, "Pack not found")
    return _pack_out(pack)


@app.put("/packs/{pack_id}")
async def update_pack(pack_id: str, pack: PackIn):
    if not db.get_pack(pack_id):
        raise HTTPException(404, "Pack not found")
    return _pack_out(db.update_pack(pack_id, _pack_data(pack, pack_id)))


def _remove_files(paths: list[str]) -> None:
    for p in paths:
        try:
            Path(p).unlink(missing_ok=True)
        except OSError as exc:
            log.warning("Could not delete %s: %s", p, exc)


@app.delete("/packs/{pack_id}")
async def delete_pack(pack_id: str):
    """Delete a pack with all its sessions, reports and recordings."""
    if not db.get_pack(pack_id):
        raise HTTPException(404, "Pack not found")
    if any(s["pack_id"] == pack_id for s in db.list_sessions(limit=1000) if s["id"] in LIVE):
        raise HTTPException(409, "An interview with this pack is still running")
    _remove_files(db.delete_pack(pack_id))
    return {"deleted": pack_id}


def _current_brief(pack_id: str) -> dict | None:
    """The pack's saved brief, or None for the default (standard) one."""
    return (db.get_brief(pack_id) or {}).get("brief")


def _labels(current: dict | None) -> dict[str, str]:
    """Category labels of the pack's brief, for pages that show its own categories."""
    return {c["key"]: c["label"] for c in (current or brief.default_brief())["categories"]}


def _prep_out(pack: dict, record: dict | None) -> dict:
    current = _current_brief(pack["id"])
    if not record:
        return {"prep": None, "labels": _labels(current)}
    return {"prep": record["sheet"], "created_at": record["created_at"], "labels": _labels(current),
            "stale": record["source_hash"] != prep.source_hash(pack, current)}


@app.get("/packs/{pack_id}/prep")
async def get_prep(pack_id: str):
    pack = db.get_pack(pack_id)
    if not pack:
        raise HTTPException(404, "Pack not found")
    return _prep_out(pack, db.get_prep(pack_id))


@app.post("/packs/{pack_id}/prep")
async def write_prep(pack_id: str):
    """Write (or rewrite) the pack's prep sheet. One Claude request."""
    pack = db.get_pack(pack_id)
    if not pack:
        raise HTTPException(404, "Pack not found")
    if not materials.has_text(pack):
        raise HTTPException(422, "Add some materials (a job description, a CV...) to the pack first")
    current = _current_brief(pack_id)
    try:
        sheet = await prep.write(pack, current)
    except prep.PrepError as exc:
        raise HTTPException(502, str(exc))
    return _prep_out(pack, db.save_prep(pack_id, prep.source_hash(pack, current), sheet))


class BriefGenerateIn(BaseModel):
    # On a pack with scored sessions, also replace its criteria and categories (History starts fresh).
    replace_criteria: bool = False


class BriefSaveIn(BaseModel):
    brief: dict
    # Confirms that changing the criteria or categories of a scored pack starts History comparisons fresh.
    fresh_start: bool = False
    # "Keep it" on the stale notice: the brief now counts as written from the current materials.
    accept_materials: bool = False


def _brief_state(pack: dict) -> dict:
    """GET /packs/{id}/brief: the saved brief, or the default one (`is_default`)."""
    record = db.get_brief(pack["id"])
    frozen = db.frozen_rubric(pack["id"]) is not None
    base = {"frozen": frozen, "scored_sessions": db.scored_sessions(pack["id"]) if frozen else 0}
    if not record:
        return {**base, "brief": brief.default_brief(pack), "is_default": True, "stale": False,
                "origin": "standard", "updated_at": None}
    return {**base, "brief": record["brief"], "is_default": False,
            "stale": record["source_hash"] != brief.source_hash(db.pack_materials(pack)),
            "origin": record["origin"], "updated_at": record["updated_at"]}


def _pack_or_404(pack_id: str) -> dict:
    pack = db.get_pack(pack_id)
    if not pack:
        raise HTTPException(404, "Pack not found")
    return pack


@app.get("/packs/{pack_id}/brief")
async def get_brief(pack_id: str):
    return _brief_state(_pack_or_404(pack_id))


@app.post("/packs/{pack_id}/brief")
async def generate_brief(pack_id: str, body: BriefGenerateIn | None = None):
    """Write (or rewrite) the interview brief from the pack's materials. One Claude request."""
    pack = _pack_or_404(pack_id)
    mats = db.pack_materials(pack)
    if not materials.has_text(pack):
        raise HTTPException(422, "Add some materials to the pack first")
    frozen = None if (body and body.replace_criteria) else db.frozen_rubric(pack_id)
    previous = (db.get_brief(pack_id) or {}).get("brief")
    try:
        new = await brief.write(pack, mats, previous, frozen)
    except brief.BriefError as exc:
        raise HTTPException(502, str(exc))
    db.save_brief(pack_id, new, brief.source_hash(mats), "generated")
    return _brief_state(pack)


@app.put("/packs/{pack_id}/brief")
async def save_brief(pack_id: str, body: BriefSaveIn):
    """Save your edits to the brief (no Claude request). 409 when it would change a frozen rubric."""
    pack = _pack_or_404(pack_id)
    new = brief.clean_brief(body.brief)
    frozen = db.frozen_rubric(pack_id)
    if frozen and not body.fresh_start and brief.rubric_hash(brief.rubric_of(new)) != brief.rubric_hash(frozen):
        n = db.scored_sessions(pack_id)
        raise HTTPException(409, f"This pack has {n} scored session{'s' if n != 1 else ''}. Changing criteria or "
                                 "categories starts History comparisons fresh.")
    record = db.get_brief(pack_id)
    current = brief.source_hash(db.pack_materials(pack))
    source = record["source_hash"] if record and not body.accept_materials else current
    db.save_brief(pack_id, new, source, "edited")
    return _brief_state(pack)


@app.delete("/packs/{pack_id}/brief")
async def delete_brief(pack_id: str):
    """Go back to the standard interview (the default brief)."""
    pack = _pack_or_404(pack_id)
    db.delete_brief(pack_id)
    return _brief_state(pack)


@app.get("/packs/{pack_id}/drill")
async def drill_questions(pack_id: str):
    pack = db.get_pack(pack_id)
    if not pack:
        raise HTTPException(404, "Pack not found")
    return _drill_out(pack)


def _drill_out(pack: dict) -> dict:
    return {"questions": drill.questions_for_pack(pack), "labels": _labels(_current_brief(pack["id"])),
            "plain": plain.state(pack, db.get_plain(pack["id"]))}


@app.post("/packs/{pack_id}/drill/plain")
async def write_plain_questions(pack_id: str):
    """Write (or rewrite) the pack's "Explain it simply" questions from its materials. One Claude request."""
    pack = _pack_or_404(pack_id)
    if not materials.has_text(pack):
        raise HTTPException(422, "Add some materials (a job description, a CV...) to the pack first")
    try:
        items = await plain.write(pack, brief.category_keys(_current_brief(pack_id)))
    except plain.PlainError as exc:
        raise HTTPException(502, str(exc))
    db.save_plain(pack_id, plain.source_hash(pack), items)
    return _drill_out(pack)


def _attempt_out(a: dict | None) -> dict | None:
    if a is None:
        return None
    return {k: v for k, v in a.items() if k != "audio_path"} | {"has_audio": bool(a.get("audio_path"))}


@app.get("/packs/{pack_id}/drill/attempts")
async def drill_attempts(pack_id: str, key: str):
    if not db.get_pack(pack_id):
        raise HTTPException(404, "Pack not found")
    return {"attempts": [_attempt_out(a) for a in db.list_attempts(pack_id, key)]}


def _save_drill_audio(attempt_id: str, data: bytes) -> str | None:
    try:
        db.DRILL_DIR.mkdir(parents=True, exist_ok=True)
        path = db.DRILL_DIR / f"{attempt_id}.wav"
        path.write_bytes(data)
        return str(path)
    except OSError as exc:
        log.warning("Could not save drill audio: %s", exc)
        return None


DRILL_MAX_MS = 30 * 60 * 1000  # drill face/segment times count from the start of the answer


async def _drill_words(audio_path: str) -> list[dict]:
    """Word offsets for the quotes under face moments; never fails the attempt."""
    try:
        return await gpu.run(stt.words_from_wav, audio_path)
    except Exception as exc:
        log.warning("Word timestamps failed for drill answer: %s", exc)
        return []


def _drill_sections(audio_path: str, segments: list | None, words: list | None, baseline: dict | None) -> list[dict]:
    """Flat stretches of a drill answer's WAV (V11), stored in ``delivery.voice.sections``. No advice is written for
    a drill answer, so none is marked ``advice_ok``. Never fails the attempt."""
    try:
        audio = voice.load_audio(audio_path)
        if audio is None or audio["stats"] is None:
            return []
        secs = voice.turn_sections(audio["track"], {"idx": 0, "segments": segments or None, "words": words or None}, baseline)
        for s in secs:
            s["advice_ok"] = False
        return secs
    except Exception as exc:
        log.warning("Flat stretches failed for drill answer: %s", exc)
        return []


def _attempt_wav(pack_id: str, attempt_id: str) -> tuple[dict, Path]:
    a = next((x for x in db.list_attempts(pack_id) if x["id"] == attempt_id), None)
    if not a:
        raise HTTPException(404, "Attempt not found")
    path = Path(a["audio_path"]) if a.get("audio_path") else None
    if not path or not path.exists():
        raise HTTPException(404, "No audio was saved for this attempt")
    return a, path


@app.get("/packs/{pack_id}/drill/attempts/{attempt_id}/audio")
async def get_attempt_audio(pack_id: str, attempt_id: str):
    """A drill answer's saved WAV (byte ranges supported). The path comes from the stored row."""
    _, path = _attempt_wav(pack_id, attempt_id)
    return FileResponse(path, media_type="audio/wav")


@app.get("/packs/{pack_id}/drill/attempts/{attempt_id}/voice")
async def get_attempt_voice(pack_id: str, attempt_id: str):
    """Same shape as a turn's /voice (V12). Segments and word offsets aren't kept for drill attempts, so the graph
    runs on audio time without word sync; flat stretches are the ones stored with the attempt."""
    a, path = _attempt_wav(pack_id, attempt_id)
    audio = await asyncio.to_thread(voice.load_audio, path)
    out = {"duration_ms": None, "frame_ms": int(delivery.FRAME_S * 1000), "pitch_st": [], "center_hz": None, "usual": None,
           "segments": None, "joins": [], "words": None, "words_pending": False, "sections": [],
           "sections_stored": True, "stats": None, "reason": "no_audio"}
    if audio is None:
        return out
    baseline = db.voice_baseline(exclude_attempt=a["id"])
    track, stats = audio["track"], audio["stats"]
    pitched = track["f0_hz"][~np.isnan(track["f0_hz"])]
    centre = (baseline or {}).get("center_hz") or (float(np.median(pitched)) if len(pitched) else None)
    out.update({
        "duration_ms": audio["duration_ms"],
        "pitch_st": voice.pitch_payload(track, centre),
        "center_hz": round(centre, 1) if centre else None,
        "usual": {"p10_st": baseline["p10_st"], "p90_st": baseline["p90_st"]}
        if baseline and baseline.get("p10_st") is not None and baseline.get("p90_st") is not None else None,
        "sections": (((a.get("result") or {}).get("delivery") or {}).get("voice") or {}).get("sections") or [],
        "stats": stats,
        "reason": "too_short" if stats is None else None,
    })
    return out


@app.post("/packs/{pack_id}/drill/attempts")
async def drill_attempt(pack_id: str, request: Request):
    """Multipart `audio` (WAV) with `question`, `category`, `seconds`; or JSON {question, category, text, seconds?}.
    Optional `plain_language` (an "Explain it simply" question; also set when the question is one of the pack's)."""
    pack = db.get_pack(pack_id)
    if not pack:
        raise HTTPException(404, "Pack not found")
    audio_bytes = None
    face_raw = segments_raw = None
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("audio")
        if upload is None or isinstance(upload, str):
            raise HTTPException(422, "Missing `audio` file")
        face_raw, segments_raw = form.get("face"), form.get("segments")
        fields = {k: str(form.get(k) or "") for k in ("question", "category", "seconds", "plain_language")}
        if not stt.is_ready():
            raise HTTPException(503, f"Speech recognition is not ready ({stt.state['status']})")
        audio_bytes = await upload.read()
        hint = stt.keyword_prompt(pack.get("role") or "", pack.get("company") or "", materials.hint_texts(pack))
        try:
            answer = await gpu.run(stt.transcribe, audio_bytes, hint)
        except Exception as exc:
            raise HTTPException(422, f"Could not read the audio: {exc}")
        if not answer:
            raise HTTPException(422, "Didn't catch that. Please answer again.")
    else:
        body = await request.json()
        fields = {k: str((body or {}).get(k) or "") for k in ("question", "category", "seconds", "plain_language")}
        answer = str((body or {}).get("text") or "").strip()
        if not answer:
            raise HTTPException(422, "Empty answer")
    question = " ".join(fields["question"].split())
    if not question:
        raise HTTPException(422, "Missing question")
    try:
        seconds = float(fields["seconds"]) if fields["seconds"] else None
    except ValueError:
        seconds = None
    if seconds is not None and seconds <= 0:
        seconds = None
    current = (db.get_brief(pack_id) or {}).get("brief")  # drill scores with the pack's current brief
    category = resolve_category(fields["category"], question, brief.category_keys(current))
    key = drill.question_key(question)
    plain_language = drill.is_plain(pack_id, key, fields["plain_language"].lower() in ("1", "true", "yes"))
    previous = (db.list_attempts(pack_id, key) or [None])[-1]
    attempt_id = db.new_attempt_id()
    audio_path = await asyncio.to_thread(_save_drill_audio, attempt_id, audio_bytes) if audio_bytes else None
    try:
        if audio_path:
            # word offsets are found alongside the scoring request (V4): the flat stretches and face quotes use them
            result, words = await asyncio.gather(
                drill.score(pack, question, category, answer, seconds, previous, current,
                            plain_language=plain_language),
                _drill_words(audio_path))
        else:
            result, words = await drill.score(pack, question, category, answer, seconds, previous, current,
                                              plain_language=plain_language), []
    except drill.DrillError as exc:
        if audio_path:
            Path(audio_path).unlink(missing_ok=True)
        raise HTTPException(502, str(exc))
    except BaseException:
        if audio_path:
            Path(audio_path).unlink(missing_ok=True)
        raise
    if audio_path:
        baseline = db.voice_baseline()
        voice_stats = await asyncio.to_thread(delivery.voice_from_wavs, [audio_path])
        segments = clean_segments(segments_raw, DRILL_MAX_MS)
        if voice_stats is not None:
            voice_stats["sections"] = await asyncio.to_thread(_drill_sections, audio_path, segments, words, baseline)
        result["delivery"] = {**result.get("delivery", {}), **delivery.voice_fields(voice_stats, baseline)}
        face = clean_face(face_raw, DRILL_MAX_MS)
        if face:
            face_out = delivery.face_fields(face, db.face_baseline())
            if segments and words and (face_out["face"] or {}).get("moments"):
                delivery.add_quotes(face_out, [{"segments": segments, "words": words}])
            result["delivery"] = {**result["delivery"], **face_out}
    attempt = db.add_attempt(attempt_id, pack_id, key, question, category, answer, seconds, audio_path, result)
    return {"attempt": _attempt_out(attempt), "previous": _attempt_out(previous)}


# ------------------------------------------------------ quick practice --- #
# A 2-minute answer on any topic, no pack. Stats are local; tips are one Claude request, only when asked.

PRACTICE_MAX_MS = (practice.MAX_SECONDS + 60) * 1000  # face/segment times count from the start of the answer


def _practice_out(a: dict | None) -> dict | None:
    if a is None:
        return None
    return {k: v for k, v in a.items() if k != "audio_path"} | {"has_audio": bool(a.get("audio_path"))}


def _practice_or_404(attempt_id: str) -> dict:
    a = db.get_practice(attempt_id)
    if not a:
        raise HTTPException(404, "Practice attempt not found")
    return a


def _practice_stats(transcript: str, seconds: float | None, audio_path: str | None,
                    face: dict | None, segments: list | None, words: list | None) -> dict:
    """Stats for one practice answer from its WAV. Baselines are read (your usual voice and face from
    interviews and drills) but practice attempts never feed them."""
    audio_seconds = pauses = voice_stats = None
    if audio_path:
        wav = delivery.read_wav(audio_path)
        if wav is not None:
            audio_seconds = len(wav[0]) / wav[1]
        st = delivery.audio_stats(audio_path, seconds)
        pauses = st["pauses_over_1s"] if st else None
        voice_stats = delivery.voice_from_wavs([audio_path])
    stats = practice.build_stats(transcript, seconds, audio_seconds, voice_stats, db.voice_baseline(),
                                 face, db.face_baseline() if face else None, pauses)
    if face and segments and words and (stats.get("face") or {}).get("moments"):
        delivery.add_quotes(stats, [{"segments": segments, "words": words}])
    return stats


@app.get("/practice/topics")
async def practice_topics():
    return {"topics": list(practice.TOPICS), "target_seconds": practice.TARGET_SECONDS,
            "max_seconds": practice.MAX_SECONDS, "min_trend": practice.MIN_TREND}


@app.get("/practice/attempts")
async def practice_attempts():
    """Every quick practice attempt (oldest first) with the wpm / fillers / jargon trend."""
    attempts = db.list_practice()
    return {"attempts": [_practice_out(a) for a in attempts], "trend": practice.trend(attempts)}


@app.post("/practice/attempts")
async def practice_attempt(request: Request):
    """Multipart `audio` (WAV) with `topic`, `seconds` (start to stop), optional `face` and `segments`.
    Transcribes and returns delivery stats. No Claude request."""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise HTTPException(415, "Send the answer as multipart/form-data with an `audio` file")
    form = await request.form()
    upload = form.get("audio")
    if upload is None or isinstance(upload, str):
        raise HTTPException(422, "Missing `audio` file")
    if not stt.is_ready():
        raise HTTPException(503, f"Speech recognition is not ready ({stt.state['status']})")
    topic = practice.clean_topic(str(form.get("topic") or ""))
    try:
        seconds = float(str(form.get("seconds") or "") or "nan")
    except ValueError:
        seconds = float("nan")
    seconds = seconds if 0 < seconds <= practice.MAX_SECONDS + 60 else None  # NaN fails both
    audio_bytes = await upload.read()
    try:
        transcript = await gpu.run(stt.transcribe, audio_bytes, stt.keyword_prompt("", "", [topic] if topic else []))
    except Exception as exc:
        raise HTTPException(422, f"Could not read the audio: {exc}")
    if not transcript:
        raise HTTPException(422, "Didn't catch that. Please try again.")
    attempt_id = db.new_attempt_id()
    audio_path = None
    try:
        db.PRACTICE_DIR.mkdir(parents=True, exist_ok=True)
        path = db.PRACTICE_DIR / f"{attempt_id}.wav"
        await asyncio.to_thread(path.write_bytes, audio_bytes)
        audio_path = str(path)
    except OSError as exc:
        log.warning("Could not save practice audio: %s", exc)
    face = clean_face(form.get("face"), PRACTICE_MAX_MS)
    segments = clean_segments(form.get("segments"), PRACTICE_MAX_MS) if face else None
    # word offsets only feed the quotes under face moments, so they're found only when there is a face to quote
    words = await _drill_words(audio_path) if audio_path and face and segments else None
    stats = await asyncio.to_thread(_practice_stats, transcript, seconds, audio_path, face, segments, words)
    attempt = db.add_practice(attempt_id, topic, transcript, seconds, audio_path, stats)
    return {"attempt": _practice_out(attempt), "trend": practice.trend(db.list_practice())}


@app.post("/practice/attempts/{attempt_id}/tips")
async def practice_tips(attempt_id: str):
    """2-3 tips on clarity and structure: one Claude request the first time, the stored ones after that."""
    a = _practice_or_404(attempt_id)
    if a.get("tips"):
        return _practice_out(a)
    try:
        tips = await practice.write_tips(a["topic"], a["transcript"], a.get("stats") or {})
    except practice.TipsError as exc:
        raise HTTPException(502, str(exc))
    db.set_practice_tips(attempt_id, tips)
    return _practice_out(db.get_practice(attempt_id))


@app.get("/practice/attempts/{attempt_id}/audio")
async def practice_audio(attempt_id: str):
    a = _practice_or_404(attempt_id)
    path = Path(a["audio_path"]) if a.get("audio_path") else None
    if not path or not path.exists():
        raise HTTPException(404, "No audio was saved for this attempt")
    return FileResponse(path, media_type="audio/wav")


@app.delete("/practice/attempts/{attempt_id}")
async def delete_practice_attempt(attempt_id: str):
    path = db.delete_practice(attempt_id)
    if path is False:
        raise HTTPException(404, "Practice attempt not found")
    _remove_files([path] if path else [])
    return {"deleted": attempt_id}


class ResearchIn(BaseModel):
    company: str = Field(..., min_length=1, max_length=200)
    role: str = Field("", max_length=200)
    jd: str = Field("", max_length=50000)


# ------------------------------------------------------------- assistant --- #

class AssistantMessageIn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field("", max_length=20000)


class AssistantIn(BaseModel):
    messages: list[AssistantMessageIn] = Field(..., min_length=1, max_length=100)
    page: str = Field("#/", max_length=500)
    # False (default): each change is only proposed and the user clicks Apply. True: applied at once (still undoable).
    auto_apply: bool = False


def _validated_pack(snapshot: dict, pack_id: str) -> dict:
    """The PUT /packs checks for an assistant change; raises ValueError with the readable message."""
    try:
        return _pack_data(PackIn(**snapshot), pack_id)
    except HTTPException as exc:
        raise ValueError(str(exc.detail)) from None
    except ValidationError as exc:
        raise ValueError("; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors())) from None


def _pack_is_live(pack_id: str) -> bool:
    return any((db.get_session(sid) or {}).get("pack_id") == pack_id for sid in list(LIVE))


ASSISTANT_ENV = assistant.Env(validate_pack=_validated_pack, is_live=_pack_is_live)


@app.post("/assistant")
async def assistant_chat(body: AssistantIn):
    """One chat message to the in-app assistant (NDJSON stream of text / change / navigate / error / done).
    Uses the Claude plan: one request per model turn, with tool round trips inside it."""
    messages = [m.model_dump() for m in body.messages]

    async def stream():
        async for event in assistant.run(messages, body.page, body.auto_apply, ASSISTANT_ENV):
            yield _line(event)

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.get("/assistant/changes")
async def assistant_changes(pack_id: str | None = None, limit: int = 20):
    return [assistant.change_out(c) for c in db.list_assistant_changes(pack_id, max(1, min(limit, 100)))]


@app.post("/assistant/changes/{change_id}/{action}")
async def assistant_change_action(change_id: str, action: Literal["apply", "discard", "undo"]):
    """Apply or discard a proposed change, or undo an applied one. 409 with the reason when it can't."""
    try:
        if action == "apply":
            c = assistant.apply(change_id, ASSISTANT_ENV)
        elif action == "discard":
            c = assistant.discard(change_id)
        else:
            c = assistant.undo(change_id, ASSISTANT_ENV)
    except assistant.ChangeError as exc:
        raise HTTPException(404 if str(exc) == "Change not found" else 409, str(exc))
    return assistant.change_out(c)


@app.post("/research")
async def research_company(body: ResearchIn):
    """Draft company notes from the web (one Claude request with web tools). Nothing is saved."""
    try:
        return await research.research_company(body.company, body.role, body.jd)
    except research.ResearchError as exc:
        raise HTTPException(502, str(exc))


class TtsIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    voice: str = tts.DEFAULT_VOICE


@app.post("/tts")
async def speak_text(body: TtsIn):
    """Voice a short text (a drill question). Same fields as the NDJSON `sentence` event."""
    voice = body.voice if body.voice in tts.VOICES else tts.DEFAULT_VOICE
    splitter = SentenceSplitter()
    chunks = splitter.feed(body.text + " ") + splitter.flush()
    sentences = []
    for chunk in chunks:
        parsed = parse_tags(chunk)
        if not parsed.text:
            continue
        audio, tts_error = None, None
        if tts.is_ready():
            try:
                audio = await gpu.run(tts.synthesize, parsed.text, voice)
            except Exception as exc:
                tts_error = f"{type(exc).__name__}: {exc}"
                log.warning("TTS failed for %r: %s", parsed.text, exc)
        else:
            tts_error = f"Kokoro is not ready ({tts.state['status']})"
        sentences.append({
            "type": "sentence",
            "index": len(sentences),
            "turn_idx": None,
            "text": parsed.text,
            "expressions": parsed.expressions,
            "audio_wav_base64": audio["audio_wav_base64"] if audio else None,
            "duration_ms": audio["duration_ms"] if audio else 0,
            "word_timings": audio["word_timings"] if audio else [],
            "tts_error": tts_error,
        })
    return {"sentences": sentences}


@app.get("/packs/{pack_id}/history")
async def pack_history(pack_id: str):
    if not db.get_pack(pack_id):
        raise HTTPException(404, "Pack not found")
    return db.pack_history(pack_id)


@app.get("/history")
async def history():
    """All packs (with `brief_meta`) with their finished sessions and score breakdowns."""
    out = db.history()
    for item in out:
        item["pack"] = {k: v for k, v in _pack_out(db.get_pack(item["pack"]["id"])).items() if k != "materials"}
    return out


@app.post("/sessions")
async def start_session(body: SessionIn):
    t0 = time.perf_counter()
    problems = auth_problems()
    if problems:
        raise HTTPException(503, " ".join(problems))
    pack = db.get_pack(body.pack_id)
    if not pack:
        raise HTTPException(404, "Pack not found")

    record = db.get_brief(pack["id"])
    snapshot = record["brief"] if record else None
    brain = InterviewBrain(build_system_prompt(pack, db.pack_report_history(pack["id"]), snapshot))
    try:
        await brain.start()
    except BrainError as exc:
        await brain.close()
        raise HTTPException(502, str(exc))

    session_id = db.create_session(pack["id"], snapshot)
    opts = pack.get("options") or {}
    live = LiveSession(
        brain=brain,
        options=opts,
        started_at_ms=int(time.time() * 1000),
        voice=opts.get("voice") if opts.get("voice") in tts.VOICES else tts.DEFAULT_VOICE,
        stt_prompt=stt.keyword_prompt(pack.get("role") or "", pack.get("company") or "", materials.hint_texts(pack)),
        plan=[{k: st[k] for k in ("key", "name", "minutes", "scenario")} for st in snapshot["format"]["stations"]]
        if snapshot and snapshot["format"]["kind"] == "stations" else [],
    )
    LIVE[session_id] = live
    await live.lock.acquire()  # released when the stream finishes
    return StreamingResponse(
        speak(session_id, live, brain.stream(OPENING_CUE), [{"type": "session", "session_id": session_id}], t0),
        media_type="application/x-ndjson",
    )


def _save_answer_audio(session_id: str, turn_idx: int, data: bytes) -> None:
    try:
        folder = db.ANSWERS_DIR / session_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{turn_idx}.wav").write_bytes(data)
    except OSError as exc:
        log.warning("Could not save answer audio: %s", exc)


@app.post("/sessions/{session_id}/turn")
async def take_turn(session_id: str, request: Request):
    """Body: multipart with an `audio` WAV file, or JSON {"text": "..."}."""
    t0 = time.perf_counter()
    live = LIVE.get(session_id)
    if not live:
        raise HTTPException(404, "Session is not active (ended, or the server restarted)")
    if live.lock.locked():
        raise HTTPException(409, "The interviewer is still replying to the previous turn")
    await live.lock.acquire()
    try:
        stt_ms = None
        audio_bytes = None
        face_raw = None
        segments_raw = None
        if request.headers.get("content-type", "").startswith("multipart/form-data"):
            form = await request.form()
            upload = form.get("audio")
            if upload is None or isinstance(upload, str):
                raise HTTPException(422, "Missing `audio` file")
            if not stt.is_ready():
                raise HTTPException(503, f"Speech recognition is not ready ({stt.state['status']})")
            data = await upload.read()
            audio_bytes = data
            face_raw = form.get("face")
            segments_raw = form.get("segments")
            try:
                answer = await gpu.run(stt.transcribe, data, live.stt_prompt)
            except Exception as exc:
                raise HTTPException(422, f"Could not read the audio: {exc}")
            stt_ms = round((time.perf_counter() - t0) * 1000)
            if not answer:
                raise HTTPException(422, "Didn't catch that. Please answer again.")
        else:
            body = await request.json()
            answer = str((body or {}).get("text") or "").strip()
            face_raw = (body or {}).get("face") if isinstance(body, dict) else None
            if not answer:
                raise HTTPException(422, "Empty answer")
    except BaseException:
        live.lock.release()
        raise

    now_ms = int(time.time() * 1000)
    turn_idx = db.add_turn(session_id, "candidate", answer, station=live.station_key(now_ms))
    face = clean_face(face_raw, int(time.time() * 1000) - live.started_at_ms + 2000)
    if face:
        db.set_turn_face(session_id, turn_idx, face)
    segments = clean_segments(segments_raw, int(time.time() * 1000) - live.started_at_ms + 2000) if audio_bytes else None
    if segments:
        db.set_turn_segments(session_id, turn_idx, segments)
    if audio_bytes:
        asyncio.create_task(asyncio.to_thread(_save_answer_audio, session_id, turn_idx, audio_bytes))
    station, station_started = live.current_station(now_ms)
    queued, live.queued = live.queued, None
    to_claude = (time_note(live.options, live.started_at_ms, now_ms, station, live.plan, station_started)
                 + queue_note(queued) + answer)
    return StreamingResponse(
        speak(session_id, live, live.brain.stream(to_claude),
              [{"type": "transcript", "text": answer, "stt_ms": stt_ms, "turn_idx": turn_idx}], t0),
        media_type="application/x-ndjson",
    )


class QueueIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=300)


@app.post("/sessions/{session_id}/queue")
async def queue_question(session_id: str, body: QueueIn):
    """Ask me this next: the interviewer gets `text` with your next answer only (never stored in the
    transcript). A new one replaces the last. 404 for an unknown or not-live session, 409 once it has ended."""
    live = LIVE.get(session_id)
    if not live:
        session = db.get_session(session_id)
        if session and session.get("ended_at"):
            raise HTTPException(409, "The interview has ended")
        raise HTTPException(404, "Session is not active (ended, or the server restarted)")
    text = " ".join(body.text.split())
    if not text:
        raise HTTPException(422, "Empty question")
    live.queued = text
    live.last_active = time.monotonic()
    return {"queued": True}


@app.post("/sessions/{session_id}/end")
async def end_session(session_id: str, body: EndIn | None = None):
    """Close the Claude client, store turn timings and start the feedback report."""
    if not db.get_session(session_id):
        raise HTTPException(404, "Session not found")
    score = body.score if body else True
    await finish_session(session_id, [t.model_dump() for t in body.timeline] if body else None, score)
    return {"session_id": session_id, "ended": True, "report_status": "pending" if score else None}


@app.get("/sessions")
async def list_sessions(limit: int = 20, pack_id: str | None = None):
    return db.list_sessions(limit=max(1, min(limit, 200)), pack_id=pack_id)


@app.get("/sessions/{session_id}")
async def get_session(session_id: str):
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    report = db.get_report(session_id)
    return {
        **session,
        "has_recording": bool(session.get("recording_path")) and Path(session["recording_path"]).exists(),
        "pack": db.get_pack(session["pack_id"]),
        "turns": db.list_turns(session_id),
        "report_status": report["status"] if report else None,
    }


@app.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    """Delete a session with its transcript, report and recording."""
    if session_id in LIVE:
        raise HTTPException(409, "End the interview first")
    if session_id in REPORT_TASKS:
        raise HTTPException(409, "The report is still being written")
    if not db.get_session(session_id):
        raise HTTPException(404, "Session not found")
    path = db.delete_session(session_id)
    _remove_files([path] if path else [])
    return {"deleted": session_id}


@app.get("/sessions/{session_id}/turns")
async def session_turns(session_id: str):
    if not db.get_session(session_id):
        raise HTTPException(404, "Session not found")
    return [t | {"has_audio": (db.ANSWERS_DIR / session_id / f"{int(t['idx'])}.wav").exists()}
            for t in db.list_turns(session_id)]


def _answer_wav(session_id: str, idx: int) -> tuple[dict, dict, Path]:
    """The session row, the turn row and the WAV path of an answer. 404 if the session or the turn is missing.
    The path is built from the stored rows, never from the URL text."""
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    turn = next((t for t in db.list_turns(session["id"]) if t["idx"] == idx), None)
    if not turn:
        raise HTTPException(404, "Turn not found")
    return session, turn, db.ANSWERS_DIR / session["id"] / f"{int(turn['idx'])}.wav"


@app.get("/sessions/{session_id}/turns/{idx}/audio")
async def get_turn_audio(session_id: str, idx: int):
    """One answer's saved WAV (byte ranges supported, so seeking works). 404 when there is none."""
    _, _, path = _answer_wav(session_id, idx)
    if not path.exists():
        raise HTTPException(404, "No audio was saved for this turn")
    return FileResponse(path, media_type="audio/wav")


def _stored_sections(report: dict | None, turns: list[dict], idx: int) -> list[dict] | None:
    """The flat sections the report stored for a turn (None: no report, or one written before voice sections)."""
    answers = (report or {}).get("answers") or []
    for a in answers:
        if idx in [t["idx"] for t in delivery.answer_turns(a, answers, turns)]:
            stored = ((a.get("delivery") or {}).get("voice") or {}).get("sections")
            return None if stored is None else [s for s in stored if s.get("turn_idx") == idx]
    return None


@app.get("/sessions/{session_id}/turns/{idx}/voice")
async def get_turn_voice(session_id: str, idx: int):
    """The Voice tab's data for one answer: pitch track, usual band, segments, words and flat sections.
    Computed on demand from the WAV (an in-memory LRU of 32 serves repeat views); nothing is stored here
    except word offsets found for an older session."""
    session, turn, path = _answer_wav(session_id, idx)
    if turn["speaker"] != "candidate":
        raise HTTPException(404, "That turn is not an answer")
    out = {"duration_ms": None, "frame_ms": int(delivery.FRAME_S * 1000), "pitch_st": [], "center_hz": None, "usual": None,
           "segments": turn.get("segments"), "joins": voice.joins(turn.get("segments")), "words": turn.get("words"),
           "words_pending": False, "sections": [], "sections_stored": False, "stats": None, "reason": None}
    audio = await asyncio.to_thread(voice.load_audio, path)
    if audio is None:
        out["reason"] = "no_audio" if turn.get("segments") or path.exists() else "typed"
        return out
    baseline = db.voice_baseline(exclude_session=session["id"])
    if turn.get("words") is None:
        if LIVE or session["id"] in REPORT_TASKS:
            out["words_pending"] = True  # an interview (or this report) owns the MLX thread's time
        else:
            try:
                turn["words"] = await gpu.run(stt.words_from_wav, path)
                db.set_turn_words(session["id"], turn["idx"], turn["words"])
            except Exception as exc:  # no model yet, or bad audio: the graph still works
                log.warning("Word timestamps failed for %s turn %s: %s", session["id"], idx, exc)
        out["words"] = turn.get("words")
    track, stats = audio["track"], audio["stats"]
    pitched = track["f0_hz"][~np.isnan(track["f0_hz"])]
    centre = (baseline or {}).get("center_hz") or (float(np.median(pitched)) if len(pitched) else None)
    out.update({
        "duration_ms": audio["duration_ms"],
        "pitch_st": voice.pitch_payload(track, centre),
        "center_hz": round(centre, 1) if centre else None,
        "usual": {"p10_st": baseline["p10_st"], "p90_st": baseline["p90_st"]}
        if baseline and baseline.get("p10_st") is not None and baseline.get("p90_st") is not None else None,
        "stats": stats,
    })
    stored = _stored_sections(((db.get_report(session["id"]) or {}).get("report")), db.list_turns(session["id"]), idx)
    if stored is not None:
        out["sections"], out["sections_stored"] = stored, True
    elif stats is not None:
        out["sections"] = voice.turn_sections(track, turn, baseline)
    out["reason"] = "too_short" if stats is None else None
    return out


@app.post("/sessions/{session_id}/recording")
async def upload_recording(session_id: str, recording: UploadFile):
    if not db.get_session(session_id):
        raise HTTPException(404, "Session not found")
    folder = recordings_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{session_id}.webm"
    tmp = path.with_suffix(".part")
    with tmp.open("wb") as f:
        await asyncio.to_thread(shutil.copyfileobj, recording.file, f, 1024 * 1024)
    tmp.replace(path)
    db.set_recording(session_id, str(path))
    return {"session_id": session_id, "bytes": path.stat().st_size}


def _download_name(session: dict, ext: str) -> str:
    from datetime import datetime

    pack = db.get_pack(session["pack_id"]) or {}
    slug = re.sub(r"[^a-z0-9]+", "-", (pack.get("title") or "interview").lower()).strip("-")[:40]
    when = datetime.fromtimestamp(session["started_at"] / 1000).strftime("%Y-%m-%d-%H%M")
    return f"{slug or 'interview'}-{when}.{ext}"


@app.get("/sessions/{session_id}/recording")
async def get_recording(session_id: str, download: bool = False):
    session = db.get_session(session_id)
    if not session or not session.get("recording_path") or not Path(session["recording_path"]).exists():
        raise HTTPException(404, "No recording for this session")
    return FileResponse(
        session["recording_path"],
        media_type="video/webm",
        filename=_download_name(session, "webm") if download else None,
        content_disposition_type="attachment" if download else "inline",
    )


@app.get("/sessions/{session_id}/report")
async def get_report(session_id: str):
    if not db.get_session(session_id):
        raise HTTPException(404, "Session not found")
    report = db.get_report(session_id)
    if not report:
        return {"status": "none", "report": None, "report_md": None, "error": None}
    return {k: report.get(k) for k in ("status", "report", "report_md", "error")}


@app.post("/sessions/{session_id}/report")
async def regenerate_report(session_id: str):
    """Write the report again (one more Claude request)."""
    if not db.get_session(session_id):
        raise HTTPException(404, "Session not found")
    if session_id in LIVE:
        raise HTTPException(409, "End the interview first")
    start_report(session_id)
    return {"status": "pending"}


@app.get("/sessions/{session_id}/report.md")
async def get_report_md(session_id: str):
    session = db.get_session(session_id)
    report = db.get_report(session_id) if session else None
    if not report or not report.get("report_md"):
        raise HTTPException(404, "No report for this session yet")
    return PlainTextResponse(
        report["report_md"],
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{_download_name(session, "md")}"'},
    )
