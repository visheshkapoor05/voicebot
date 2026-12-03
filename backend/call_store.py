"""Finished calls for the Dashboard: a SQLite file plus the stereo recordings on disk.

Everything lives under DATA_DIR (default: <project>/data). That folder is the only state the app
keeps, so a server needs it on a persistent disk and in its backups:

    data/calls.db            one row per call, one row per turn
    data/recordings/<id>.wav caller on the left channel, bot on the right

Endpoints (all under /api/calls, mounted by main.py):
    POST   /api/calls                 body {call: {...}, turns: [...]}  -> {id}
    PUT    /api/calls/{id}/recording  raw audio/wav body
    GET    /api/calls                 newest first, up to 200
    GET    /api/calls/{id}/turns
    GET    /api/calls/{id}/recording
    GET    /api/calls/{id}/report     Excel report of the call
    DELETE /api/calls/{id}
"""
import json
import os
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
REC_DIR = os.path.join(DATA_DIR, "recordings")
DB_PATH = os.path.join(DATA_DIR, "calls.db")
MAX_RECORDING_BYTES = 200 * 1024 * 1024

_lock = threading.Lock()
_ready = False

SCHEMA = """
create table if not exists calls (
  id text primary key,
  created_at text not null,
  mode text, agent text, stt text, llm text, tts text, voice text,
  duration_s real, turns_count integer, cost_inr real, median_latency_ms real,
  outcome text, notes text, has_recording integer not null default 0, caller text
);
create table if not exists turns (
  call_id text not null references calls(id) on delete cascade,
  idx integer not null,
  caller text, bot text,
  stt_ms real, llm_ms real, tts_ms real, total_ms real, cost_inr real, metrics text,
  primary key (call_id, idx)
);
"""


def _db() -> sqlite3.Connection:
    global _ready
    if not _ready:
        os.makedirs(REC_DIR, exist_ok=True)
        _ready = True
        c = sqlite3.connect(DB_PATH)
        c.executescript(SCHEMA)
        if "caller" not in {row[1] for row in c.execute("pragma table_info(calls)")}:  # a calls.db made before this column
            c.execute("alter table calls add column caller text")
        c.commit()
        c.close()
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("pragma foreign_keys = on")
    return c


@contextmanager
def _conn():
    """One connection per request: commit on success, always close."""
    c = _db()
    try:
        yield c
        c.commit()
    finally:
        c.close()


class CallIn(BaseModel):
    mode: str | None = None
    agent: str | None = None
    stt: str | None = None
    llm: str | None = None
    tts: str | None = None
    voice: str | None = None
    duration_s: float | None = None
    outcome: str | None = None
    notes: dict | None = None
    caller: str | None = None  # who rang, for incoming calls


class TurnIn(BaseModel):
    caller: str | None = None
    bot: str | None = None
    stt_ms: float | None = None
    llm_ms: float | None = None
    tts_ms: float | None = None
    total_ms: float | None = None
    cost_inr: float | None = None
    metrics: dict | None = None


class SavedCall(BaseModel):
    id: str


class SaveCall(BaseModel):
    call: CallIn
    turns: list[TurnIn] = []


router = APIRouter(prefix="/api/calls", tags=["Calls"])


def _rec_path(call_id: str) -> str:
    # ids are uuid hex we generated; refuse anything else so a path can't be smuggled in
    if not call_id.isalnum():
        raise HTTPException(404, "no such call")
    return os.path.join(REC_DIR, f"{call_id}.wav")


def insert_call(call: dict, turns: list[dict], recording_path: str | None = None) -> str:
    """Saves a finished call (and its recording, if a wav path is given) and returns its id.
    Used by POST /api/calls and by the phone bridge for incoming calls."""
    cid = uuid.uuid4().hex
    lat = sorted(t["total_ms"] for t in turns if t.get("total_ms") is not None)
    notes = call.get("notes")
    has_rec = bool(recording_path and os.path.isfile(recording_path))
    with _lock, _conn() as db:
        db.execute(
            "insert into calls (id, created_at, mode, agent, stt, llm, tts, voice, duration_s, turns_count,"
            " cost_inr, median_latency_ms, outcome, notes, has_recording, caller) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, datetime.now(timezone.utc).isoformat(), call.get("mode"), call.get("agent"), call.get("stt"),
             call.get("llm"), call.get("tts"), call.get("voice"), call.get("duration_s"), len(turns),
             sum(t.get("cost_inr") or 0 for t in turns), lat[len(lat) // 2] if lat else None,
             call.get("outcome"), json.dumps(notes) if notes else None, int(has_rec), call.get("caller")),
        )
        db.executemany(
            "insert into turns (call_id, idx, caller, bot, stt_ms, llm_ms, tts_ms, total_ms, cost_inr, metrics)"
            " values (?,?,?,?,?,?,?,?,?,?)",
            [(cid, i, t.get("caller"), t.get("bot"), t.get("stt_ms"), t.get("llm_ms"), t.get("tts_ms"),
              t.get("total_ms"), t.get("cost_inr"), json.dumps(t["metrics"]) if t.get("metrics") else None)
             for i, t in enumerate(turns)],
        )
    if has_rec:
        shutil.copyfile(recording_path, _rec_path(cid))
    return cid


@router.post("", summary="Save a finished call", response_model=SavedCall)
def save_call(body: SaveCall):
    """The web app posts a call here when it ends: the call's details and one entry per turn.
    Upload the recording afterwards with `PUT /api/calls/{id}/recording`."""
    return {"id": insert_call(body.call.model_dump(), [t.model_dump() for t in body.turns])}


@router.put("/{call_id}/recording", summary="Upload a call's recording (raw audio/wav body)")
async def put_recording(call_id: str, request: Request):
    path = _rec_path(call_id)
    data = await request.body()
    if len(data) < 44 or len(data) > MAX_RECORDING_BYTES:
        raise HTTPException(400, "recording is empty or too large")
    with _lock, _conn() as db:
        if not db.execute("select 1 from calls where id = ?", (call_id,)).fetchone():
            raise HTTPException(404, "no such call")
        with open(path, "wb") as f:
            f.write(data)
        db.execute("update calls set has_recording = 1 where id = ?", (call_id,))
    return {"ok": True}


@router.get("", summary="List saved calls, newest first (up to 200)")
def list_calls():
    with _conn() as db:
        rows = db.execute("select * from calls order by created_at desc limit 200").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["notes"] = json.loads(d["notes"]) if d["notes"] else None
        d["has_recording"] = bool(d["has_recording"])
        out.append(d)
    return out


@router.get("/{call_id}/turns", summary="A call's turns with per-stage timings and cost")
def get_turns(call_id: str):
    with _conn() as db:
        rows = db.execute("select * from turns where call_id = ? order by idx", (call_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["metrics"] = json.loads(d["metrics"]) if d["metrics"] else None
        out.append(d)
    return out


@router.get("/{call_id}/recording", summary="Download a call's stereo recording (caller left, bot right)")
def get_recording(call_id: str):
    path = _rec_path(call_id)
    if not os.path.isfile(path):
        raise HTTPException(404, "no recording")
    return FileResponse(path, media_type="audio/wav")


@router.get("/{call_id}/report", summary="Excel report of a call (summary sheet and one row per turn)")
def get_report(call_id: str):
    """An .xlsx with a Call sheet (when, mode, caller, models, duration, cost, outcome, notes) and a
    Turns sheet (what was said, ears/brain/voice time, total wait and cost for each turn)."""
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Font

    _rec_path(call_id)  # validates the id
    with _conn() as db:
        c = db.execute("select * from calls where id = ?", (call_id,)).fetchone()
        rows = db.execute("select * from turns where call_id = ? order by idx", (call_id,)).fetchall()
    if c is None:
        raise HTTPException(404, "no such call")
    notes = json.loads(c["notes"]) if c["notes"] else {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Call"
    summary = [
        ("Date (UTC)", c["created_at"]), ("Type", c["mode"]), ("Caller", c["caller"] or ""), ("Agent", c["agent"]),
        ("Ears (STT)", c["stt"]), ("Brain (LLM)", c["llm"]), ("Voice (TTS)", c["tts"]),
        ("Duration (s)", c["duration_s"]), ("Turns", c["turns_count"]), ("AI cost (INR)", round(c["cost_inr"] or 0, 4)),
        ("Median wait (ms)", c["median_latency_ms"]), ("Outcome", c["outcome"] or ""),
        ("Remarks", notes.get("remarks", "")), ("Callback requested", notes.get("callback_requested", "")),
        ("Callback at", notes.get("callback_at", "")),
    ]
    for k, v in summary:
        ws.append([k, v])
        ws.cell(ws.max_row, 1).font = Font(bold=True)
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 60
    wt = wb.create_sheet("Turns")
    wt.append(["Turn", "Caller said", "Bot replied", "Ears (ms)", "Brain (ms)", "Voice (ms)", "Total wait (ms)", "Cost (INR)"])
    for cell in wt[1]:
        cell.font = Font(bold=True)
    for r in rows:
        wt.append([r["idx"] + 1, r["caller"], r["bot"], r["stt_ms"], r["llm_ms"], r["tts_ms"], r["total_ms"],
                   round(r["cost_inr"], 5) if r["cost_inr"] is not None else None])
    wt.append([])
    wt.append(["", "", "Total", "", "", "", "", round(sum((r["cost_inr"] or 0) for r in rows), 5)])
    wt.cell(wt.max_row, 3).font = Font(bold=True)
    wt.cell(wt.max_row, 8).font = Font(bold=True)
    for col, w in zip("ABCDEFGH", [6, 45, 55, 11, 11, 11, 15, 11]):
        wt.column_dimensions[col].width = w
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="call_{call_id[:8]}.xlsx"'},
    )


@router.delete("/{call_id}", summary="Delete a call and its recording")
def delete_call(call_id: str):
    path = _rec_path(call_id)
    with _lock, _conn() as db:
        db.execute("delete from calls where id = ?", (call_id,))
    if os.path.isfile(path):
        os.remove(path)
    return {"ok": True}
