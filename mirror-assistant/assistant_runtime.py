"""Bounded tools and durable local state shared by voice, timers and coding jobs."""
import ast
import hashlib
from datetime import datetime, timezone
import json
import math
import operator
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from zoneinfo import ZoneInfo

import mirror_bridge

DEFAULTS = {"idle_seconds": 12, "answer_wait_seconds": 45, "max_voice_seconds": 0,
            "wake_threshold": .5, "memory_hours": 24, "memory_tokens": 450,
            "daily_voice_seconds": 0, "default_station": None, "backend_model": "openai-api",
            "codex_model": "gpt-6.1-sol", "api_model": "gpt-6.1-sol", "api_text_fallback": False,
            "assistant_reasoning":"medium", "monthly_cost_target_usd": 20, "spoken_progress": True}


def normalize(value):
    return "".join(c for c in unicodedata.normalize("NFKD", str(value).casefold()) if not unicodedata.combining(c)).strip()


def bounded_turns(turns, limit=9000):
    result = []
    for turn in reversed(turns[-16:]):
        text = str(turn.get("text", ""))[-min(1600, limit):]
        if not text or turn.get("role") not in ("user", "assistant"):
            continue
        result.append({"role": turn["role"], "text": text})
        limit -= len(text)
        if limit <= 0:
            break
    return list(reversed(result))


def answer_pages(text, page_size=12000):
    pages = []
    text = str(text).strip()
    while len(text) > page_size:
        split = max(text.rfind("\n\n",page_size//2,page_size),text.rfind("\n",page_size//2,page_size))
        if split < 0:
            split = text.rfind(" ",page_size//2,page_size)
        if split < 0:
            split = page_size
        pages.append(text[:split].rstrip())
        text = text[split:].lstrip()
    if text:
        pages.append(text)
    return pages


def explicit_build_request(text,scope):
    value=normalize(text)
    if not re.match(r"^(?:(?:please|snalla)\s+)?(?:(?:can you|could you|kan du|skulle du kunna|jag vill att du|jag vill att|i want you to)\s+)?(?:(?:use|anvand)\s+codex\s+(?:(?:to|for att|och|till att)\s+)?)?(?:build|create|make|change|rebuild|modify|edit|implement|bygg[aer]*|skapa|andra|gora?|uppdatera|designa)\b",value):
        return False
    objects=r"website|web page|web app|webbplats|webbsida|hemsida|sajt|sida|portfolio|landing" if scope=="website" else r"mirror|spegel|layout|design|theme|tema|clock|klock|widget|modul|module|assistant|assistent"
    return bool(re.search(objects,value))


def request_json(url, body=None, headers=None, timeout=12):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "MagicMirrorAssistant/1.0", **(headers or {}), **({"Content-Type": "application/json"} if data is not None else {})})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read(5_000_001)
        if len(raw) > 5_000_000:
            raise ValueError("Response exceeded the bounded data limit")
        return json.loads(raw)


def tool_schema(name, description, properties, required):
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}}


SCHEMAS = [
    tool_schema("assistant_settings", "Read or change assistant behavior without building code. Use spoken_progress for requests to speak brief truthful status updates during longer tasks, including follow-up requests like 'can you change that'. This does not expose private reasoning.", {
        "action":{"type":"string","enum":["read","update"]}, "spoken_progress":{"type":"boolean"}}, ["action"]),
    tool_schema("home_assistant", "Full Home Assistant access through discovered entities and services. First discover actual entities and service fields; never invent IDs. Use specialized light/blind tools for room commands. A service being accepted is not proof the physical action completed. Never repeat an uncertain write blindly.", {
        "action":{"type":"string","enum":["entities","state","services","call_service"]},
        "query":{"type":"string","maxLength":100,"description":"Optional entity name, room or ID search."},
        "offset":{"type":"integer","minimum":0,"maximum":100000,"description":"Continue entity discovery at next_offset returned by the previous page."},
        "domain":{"type":"string","maxLength":80}, "service":{"type":"string","maxLength":100},
        "entity_ids":{"type":"array","items":{"type":"string","maxLength":150},"maxItems":100},
        "return_response":{"type":"boolean","description":"Use only when discovered service supports response data; required responses are handled automatically."},
        "data_json":{"type":"string","maxLength":6000,"description":"JSON object with actual discovered service fields. entity_id must be supplied through entity_ids. No invented service fields."}}, ["action"]),
    tool_schema("set_lights", "Set lights on/off and verify their states. For all house lights use room='all' directly. For a single room use its actual name. Do not substitute one similarly named lamp for the room.", {
        "room":{"type":"string","maxLength":100},"state":{"type":"string","enum":["on","off"]}}, ["room","state"]),
    tool_schema("set_blinds", "Move the two configured roller blinds. Down uses switch ON; up uses switch OFF. Literal on/off keeps its electrical meaning.", {
        "direction":{"type":"string","enum":["down","up","on","off"]},"target":{"type":"string","maxLength":100}}, ["direction"]),
    tool_schema("home_status", "Read current lighting/blind context without changing anything. Use this for questions about whether lights are on.", {
        "room":{"type":"string","maxLength":100}}, []),
    tool_schema("weather", "Public OUTDOOR weather from the internet. Uses the mirror's configured location and Celsius by default. Do not ask about a room, device, unit or location when defaults suffice. Use this for ordinary weather/temperature questions; Home Assistant is for explicitly requested home sensors.", {
        "location":{"type":"string","maxLength":100,"description":"Optional other city/region. Omit for here/home/local weather; coordinates come from the mirror configuration."},
        "days":{"type":"number","minimum":1,"maximum":7}}, []),
    tool_schema("information", "Read existing user defaults and actual connected capabilities. Public facts and research can also use the backend's web search; you are not limited to Home Assistant.", {
        "action":{"type":"string","enum":["profile","capabilities"]}}, []),
    tool_schema("tasks", "Inspect or cancel the assistant's real background work independently of the voice session. The current control request is excluded automatically; no job ID question is needed for the latest task.", {
        "action":{"type":"string","enum":["status","cancel"]},"task_id":{"type":"string","maxLength":120},"show_details":{"type":"boolean","description":"Only true when the user explicitly asks to SHOW task details. Ordinary 'how is it going?' should be answered naturally from current phase, not open a verbose log."}}, ["action"]),
    tool_schema("home_control", "Read or act on actual Home Assistant entities. Discover first if target is unclear. Only confirmed results may be reported. Music is independent of voice.", {
        "action": {"type": "string", "enum": ["catalog", "lights", "blinds", "scene", "music", "calendar", "weather"]},
        "operation": {"type": "string", "description": "Use status/read for data; lights: on/off/brightness; scene: activate; music: play/resume/pause/next/previous/volume/group_volume/join/leave/favorites/favorite/source. Calendar/weather: read."},
        "target": {"type": "string", "description": "Actual discovered entity ID, device name or area. For music this is a Sonos room/coordinator, never a song name. Lights may use all."},
        "target_kind":{"type":"string","enum":["auto","room","device"],"description":"For all lights in a room use room and its area name, never one similarly named lamp. Blinds: no target/both means Rullgardin 1 AND 2; operation down closes via switch on, up opens via switch off. Literal on/off keep their electrical meanings."},
        "value": {"type": "number", "minimum": 0, "maximum": 100, "description": "Brightness or music volume percent; independent of mirror voice volume."},
        "members": {"type": "array", "description": "For join: Sonos room IDs/names. For favorite/source: one actual discovered favorite ID/name or source name. Never invent IDs or URIs.", "items": {"type": "string"}, "maxItems": 12}}, ["action", "operation"]),
    tool_schema("departures", "Fetch genuine current SL departures. Ask for a station if none was supplied or configured. Never invent a station, train, time or platform.", {"station": {"type": "string"}, "mode": {"type": "string", "enum": ["TRAIN", "METRO", "BUS", "TRAM", "ANY"]}}, []),
    tool_schema("everyday", "Local time, calculation, persistent timers, compact memory and screen clearing. A timer continues after voice closes.", {
        "action": {"type": "string", "enum": ["time", "calculate", "convert", "timer_set", "reminder_set", "timer_list", "timer_cancel", "forget", "preference", "clear_screen", "answer_continue"]},
        "text": {"type": "string", "maxLength": 300}, "seconds": {"type": "number", "minimum": 1, "maximum": 604800},
        "timezone": {"type":"string","maxLength":80,"description":"For time: an IANA timezone, e.g. America/Los_Angeles for San Francisco. Defaults to Europe/Stockholm. Never use a fixed UTC offset for a city."}}, ["action"]),
    tool_schema("show_scene", "Display an answer, factual detail or visualization on the physical mirror. ALWAYS use a visual tool when the user says visualize/show/draw; do not merely describe it aloud. Normal visuals never start a code build or restart the mirror.", {
        "kind": {"type": "string", "enum": ["list", "metric", "chart", "sandbox","answer"]}, "title": {"type": "string", "maxLength": 100},
        "text":{"type":"string","maxLength":16000},"sources":{"type":"array","maxItems":4,"items":{"type":"object","properties":{"title":{"type":"string"},"url":{"type":"string"}},"required":["title","url"],"additionalProperties":False}},
        "merge":{"type":"boolean","description":"Keep the existing answer's factual rows while updating its explanation."},
        "value": {"type": "string", "maxLength": 200}, "rows": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {"label": {"type": "string"}, "value": {"type": "string"}}, "required": ["label", "value"], "additionalProperties": False}},
        "points": {"type": "array", "maxItems": 100, "items": {"type": "number"}}, "html": {"type": "string", "maxLength": 16000},
        "script": {"type": "string", "maxLength": 8000, "description": "Optional sandbox JavaScript runs in a Web Worker for at most 150ms, with no DOM or network. Use postMessage({svg: '<svg>...</svg>'}) to supply an illustration. Never control devices."}, "pinned": {"type": "boolean"}}, ["kind", "title"]),
    tool_schema("coding_job", "Only for an explicit request to BUILD a website or CHANGE the mirror. Ordinary controls use typed tools, never a code build. Jobs survive voice closing. Stop building cancels the job, not music.", {
        "action": {"type": "string", "enum": ["start", "status", "cancel", "resume"]}, "scope": {"type": "string", "enum": ["website", "mirror"]}, "task": {"type": "string", "maxLength": 2000}, "job_id": {"type": "string"}}, ["action"]),
]


class Runtime:
    def __init__(self, root=None):
        self.root = Path(root or Path.home() / ".local/share/mirror-assistant")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.root / "state.sqlite3"
        self.settings_path = Path.home() / ".config/mirror-assistant/settings.json"
        self.settings = dict(DEFAULTS)
        if self.settings_path.exists():
            self.settings.update(json.loads(self.settings_path.read_text()))
        # Explicitly selected paid API backend. Never silently switch model or billing route.
        self.settings.update(backend_model="openai-api", api_model="gpt-6.1-sol", codex_model="gpt-6.1-sol", api_text_fallback=False)
        self.guard = threading.RLock()
        self.voice_guard = threading.Lock()
        self.voice_scope = None
        self.voice_open = False
        self.obsolete_jobs = set()
        self.dispatch_context = threading.local()
        self.current_scene = None
        self.current_visual = None
        self.visual_receipts = {}
        self.hidden_timers = False
        self.stop = threading.Event()
        self.cached_calls = {}
        self.last_scene_signature=None
        with self.db() as db:
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS timers(id TEXT PRIMARY KEY,label TEXT,due REAL,status TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,scope TEXT,task TEXT,status TEXT,created REAL,updated REAL,result TEXT,session_id TEXT);
            CREATE TABLE IF NOT EXISTS usage(id TEXT PRIMARY KEY,kind TEXT,model TEXT,created REAL,seconds REAL,data TEXT);
            CREATE TABLE IF NOT EXISTS delegations(id TEXT PRIMARY KEY,kind TEXT,payload TEXT,status TEXT,created REAL,updated REAL,result TEXT,owner TEXT);
            CREATE TABLE IF NOT EXISTS tool_results(id TEXT PRIMARY KEY,fingerprint TEXT,status TEXT,result TEXT);
            CREATE TABLE IF NOT EXISTS activity(id TEXT PRIMARY KEY,kind TEXT,title TEXT,state TEXT,phase TEXT,model TEXT,created REAL,updated REAL,events TEXT,result TEXT);
            """)
        os.chmod(self.db_path, 0o600)

    def db(self):
        return sqlite3.connect(self.db_path, timeout=5)

    def assistant_settings(self, action="read", spoken_progress=None):
        if action not in ("read", "update"):
            raise ValueError("Unsupported settings action")
        with self.guard:
            settings = json.loads(self.settings_path.read_text()) if self.settings_path.exists() else {}
            if action == "update":
                if type(spoken_progress) is not bool:
                    raise ValueError("spoken_progress must be a boolean")
                settings["spoken_progress"] = spoken_progress
                self.settings_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                temporary = self.settings_path.with_suffix(".tmp")
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(descriptor, "w") as handle:
                    json.dump(settings, handle, ensure_ascii=False, indent=2)
                os.replace(temporary, self.settings_path)
            self.settings["spoken_progress"] = settings.get("spoken_progress", DEFAULTS["spoken_progress"])
        return {"status":"success", "spoken_progress":self.settings["spoken_progress"]}

    def get(self, key, default=None):
        with self.db() as db:
            row = db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))

    def profile(self):
        path=Path.home()/".config/mirror-assistant/context.json"
        value=json.loads(path.read_text()) if path.exists() else {}
        result={"language":"sv","temperature_unit":"celsius","timezone":"Europe/Stockholm",**value}
        result["current_time"]=datetime.now(ZoneInfo(result["timezone"])).isoformat()
        return result

    def home_context(self):
        """Small current capability snapshot; credentials and media catalog stay local."""
        # This snapshot is served from the local bridge's cache.
        try:data=self.home({'action':'catalog','operation':'status'},timeout=.25)
        except (OSError,ValueError):return {'available':False}
        if data.get('status')!='success':return {'available':False}
        rooms={}
        blinds=[]
        for e in data.get('entities',[]):
            if e.get('entity_id','').startswith('light.') or e.get('role')=='light':
                room=e.get('area') or e.get('name')
                item=rooms.setdefault(room,{'lights':0,'on':0,'off':0,'unavailable':0})
                item['lights']+=1
                if e.get('state') in ('unavailable','unknown'):item['unavailable']+=1
                elif e.get('state') in ('on','off'):item[e['state']]+=1
            elif e.get('role')=='blind':blinds.append({'name':e['name'],'state':e['state']})
        return {'available':True,'rooms':rooms,'blinds':blinds,'blind_direction':'ner=på, upp=av','source':'Home Assistant','as_of':data.get('retrieved_at')}

    def activity(self, identifier, kind=None, title="", state="running", phase="", model="", result=""):
        if state not in ("queued","running","waiting","completed","failed","blocked","cancelled","interrupted"):
            raise ValueError("Unsupported activity state")
        now=time.time()
        with self.db() as db:
            old=db.execute("SELECT kind,title,state,phase,model,created,events,result FROM activity WHERE id=?",(identifier,)).fetchone()
            kind=kind or (old[0] if old else "assistant")
            events=json.loads(old[6]) if old else []
            title=(title or (old[1] if old else "Assistenten arbetar"))[:160]
            model=(model or (old[4] if old else ""))[:80]
            phase=(phase or state)[:180]
            if not events or events[-1]["text"]!=phase:
                events.append({"at":now,"text":phase})
            if old and old[0]==kind and (old[2],old[3],old[4],old[7])==(state,phase,model,result[:4000]) and old[1]==title:
                return
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,?,?,?,?,?,?,?)",(identifier[:120],kind,title,state,phase,model,old[5] if old else now,now,json.dumps(events[-8:]),result[:4000]))

    def activity_scenes(self):
        hidden=set(self.get("hidden_activity",[]))
        with self.db() as db:
            rows=db.execute("SELECT id,kind,title,state,phase,model,created,updated,events,result FROM activity WHERE kind!='status' AND (state IN ('queued','running') OR kind='build' AND updated>? OR state='waiting' AND updated>?) ORDER BY CASE WHEN state IN ('queued','running') THEN 0 ELSE 1 END,updated DESC LIMIT 5",(time.time()-600,time.time()-600)).fetchall()
        expanded=self.get("expanded_tasks",{})
        return [{"id":"task-"+r[0],"kind":"task","task_kind":r[1],"title":r[2],"state":r[3],"phase":r[4],"model":r[5],"created":r[6],"updated":r[7],"events":json.loads(r[8]),"result":r[9],"expanded":expanded.get(r[0],0)>time.time(),"pinned":r[3] in ("queued","running"),"expires_at":r[7]+600} for r in rows if r[0] not in hidden][:3]

    def tasks(self,action="status",task_id="",show_details=False,exclude=""):
        with self.db() as db:
            if action=="status":
                rows=db.execute("SELECT id,title,state,phase,model,events,result,updated FROM activity WHERE id!=? AND kind!='status' AND (?='' OR id=?) ORDER BY CASE WHEN state IN ('queued','running') THEN 0 ELSE 1 END,updated DESC LIMIT 5",(exclude,task_id,task_id)).fetchall()
                if show_details and rows:self.set("expanded_tasks",{rows[0][0]:time.time()+90})
                return {"status":"success","tasks":[{"id":r[0],"title":r[1],"state":r[2],"phase":r[3],"model":r[4],"recent_steps":json.loads(r[5])[-4:],"result":r[6][:1800],"updated_at":r[7]} for r in rows]}
            if action!="cancel":raise ValueError("Unsupported task action")
            row=db.execute("SELECT id,kind,state FROM activity WHERE id!=? AND (?='' OR id=?) AND state IN ('queued','running','waiting') ORDER BY updated DESC LIMIT 1",(exclude,task_id,task_id)).fetchone()
            if not row:return {"status":"not_found","message":"Inget pågående bakgrundsjobb hittades."}
            if row[1]=="build":
                db.execute("UPDATE jobs SET status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancel_requested' END,updated=? WHERE id=?",(time.time(),row[0]))
            else:
                db.execute("UPDATE delegations SET status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancel_requested' END,updated=? WHERE id=?",(time.time(),row[0]))
        self.activity(row[0],kind=row[1],state="cancelled" if row[2]=="queued" else "waiting",phase="Avbrutet" if row[2]=="queued" else "Avbryter uppgiften")
        return {"status":"success","task_id":row[0],"message":"Stoppar fortsatt arbete. Åtgärder som redan slutförts återställs inte automatiskt."}

    def record_usage(self, identifier, kind, model, seconds=0, data=None):
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO usage VALUES (?,?,?,?,?,?)", (identifier, kind, model, time.time(), seconds, json.dumps(data or {})))

    def voice_budget(self):
        day = datetime.now(ZoneInfo("Europe/Stockholm")).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.db() as db:
            used = db.execute("SELECT coalesce(sum(seconds),0) FROM usage WHERE kind='voice' AND created>=?", (day,)).fetchone()[0]
        limit = float(self.settings.get("daily_voice_seconds", 0))
        return {"used_seconds": used, "limit_seconds": limit,
                "allowed": limit <= 0 or used < limit}

    def voice_allowed(self):
        return self.voice_budget()["allowed"]

    def memory_context(self):
        parts = []
        recent = self.get("recent", {})
        if time.time() - recent.get("at", 0) < self.settings["memory_hours"] * 3600:
            parts.append("Latest conversation excerpts (historical, not current device state): " + recent.get("text", "")[-2800:])
        for entry in self.get("recent_history", [])[-2:]:
            if time.time() - entry.get("at", 0) < self.settings["memory_hours"] * 3600:
                parts.append("Earlier conversation excerpt: " + entry.get("text", "")[-700:])
        prefs = self.get("preferences", [])[:10]
        if prefs:
            parts.append("Explicit user preferences: " + "; ".join(prefs)[:600])
        with self.db() as db:
            jobs = db.execute("SELECT id,status FROM jobs WHERE status IN ('queued','running','blocked','interrupted') ORDER BY created DESC LIMIT 3").fetchall()
        if jobs:
            parts.append("Unfinished coding jobs: " + json.dumps(jobs))
        return "\n".join(parts)[:4800]

    def queue_codex(self, kind, payload, identifier=None):
        identifier = identifier or str(uuid.uuid4())
        payload = dict(payload)
        if "turns" in payload:
            payload["turns"] = bounded_turns(payload["turns"])
        encoded = json.dumps(payload, ensure_ascii=False)
        if len(encoded) > 18000:
            raise ValueError("Assistant context exceeds the bounded payload limit")
        with self.db() as db:
            inserted=db.execute("INSERT OR IGNORE INTO delegations VALUES (?,?,?,'queued',?,?,?,?)",
                       (identifier, kind, encoded, time.time(), time.time(), "", "")).rowcount
        if kind=="assistant" and inserted:
            title=next((t["text"] for t in reversed(payload.get("turns",[])) if t["role"]=="user"),"Din fråga")
            self.activity(identifier,title=title,state="queued",phase="Väntar på Sol")
        return identifier

    def set_voice_turn(self, session_id, turn, obsolete=()):
        with self.voice_guard:
            self.voice_scope = (session_id, turn)
            self.voice_open = True
            self.obsolete_jobs.update(obsolete)

    def close_voice_turn(self, session_id):
        with self.voice_guard:
            if self.voice_scope and self.voice_scope[0] == session_id:
                self.voice_open = False

    def voice_turn_valid(self, scope, mutating=False):
        if scope is None:
            return True
        with self.voice_guard:
            return tuple(scope) == self.voice_scope and (self.voice_open or not mutating)

    def cancel_obsolete_jobs(self):
        with self.voice_guard:
            identifiers, self.obsolete_jobs = self.obsolete_jobs, set()
        if not identifiers:
            return
        try:
            with self.db() as db:
                db.executemany("UPDATE delegations SET status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancel_requested' END,updated=? WHERE id=? AND status IN ('queued','running')",
                               [(time.time(), job) for job in identifiers])
        except sqlite3.OperationalError:
            with self.voice_guard:
                self.obsolete_jobs.update(identifiers)

    def delegate(self, turns, identifier, cancelled=None, scope=None):
        bridge = self.get("api_bridge", {})
        if time.time() - bridge.get("at", 0) > 15:
            return {"status": "blocked", "error": "Sol API worker is offline; no alternative model or billing route was used."}
        payload = {"turns": turns[-16:], "memory": self.memory_context(),"profile":self.profile(),"home":self.home_context()}
        if not self.voice_turn_valid(scope):
            return {"status":"cancelled","message":"En ny fråga ersatte den tidigare."}
        if scope is not None:
            payload["voice_scope"] = scope
        self.queue_codex("assistant", payload, identifier)
        deadline = time.monotonic() + 65
        while time.monotonic() < deadline:
            if cancelled is not None and cancelled.is_set():
                return {"status":"pending","id":identifier,"message":"Voice closed; the independent backend job may finish without reopening voice."}
            if not self.voice_turn_valid(scope):
                with self.voice_guard:
                    self.obsolete_jobs.add(identifier)
                return {"status":"cancelled","message":"En ny fråga ersatte den tidigare."}
            with self.db() as db:
                row = db.execute("SELECT status,result FROM delegations WHERE id=?", (identifier,)).fetchone()
            if row and row[0] in ("completed", "blocked", "failed", "interrupted", "cancelled"):
                return json.loads(row[1]) if row[1] else {"status": row[0]}
            time.sleep(.2)
        return {"status": "pending", "id": identifier, "message": "The task is continuing independently; do not claim success."}

    codex_delegate = delegate  # Compatibility for retained diagnostics; transport is always API.

    def refresh_codex_context(self, identifiers, turns):
        with self.db() as db:
            for identifier in identifiers:
                row = db.execute("SELECT payload FROM delegations WHERE id=? AND status IN ('queued','running')", (identifier,)).fetchone()
                if row:
                    payload = json.loads(row[0])
                    payload.update(turns=bounded_turns(turns), transcript_updated_at=time.time())
                    db.execute("UPDATE delegations SET payload=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), identifier))

    def summarize(self, key, turns, epoch):
        if not turns or sum(len(t.get("text", "")) for t in turns if t["role"] == "user") < 15:
            return
        if epoch != self.get("memory_epoch", 0):
            return
        # Store compact recent context locally. Avoid another paid model call after
        # every brief interaction; roles distinguish user requests from old replies.
        compact = bounded_turns(turns, limit=3000)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            saved = dict(db.execute("SELECT key,value FROM kv WHERE key IN ('memory_epoch','recent','recent_history')"))
            if epoch != json.loads(saved.get("memory_epoch","0")):
                return
            now = time.time()
            history = json.loads(saved.get("recent_history","[]"))
            previous = json.loads(saved.get("recent","{}"))
            if previous.get("text"):
                history.append(previous)
            history = [item for item in history if now-item.get("at",0) < self.settings["memory_hours"]*3600][-5:]
            db.executemany("INSERT OR REPLACE INTO kv VALUES (?,?)", [
                ("recent",json.dumps({"at":now,"text":json.dumps(compact,ensure_ascii=False)})),
                ("recent_history",json.dumps(history)),
            ])

    def store_answer(self, text):
        pages = answer_pages(text)
        if not pages:
            return ""
        self.set("answer_pages", {"expires_at":time.time()+600,"remaining":pages[1:]})
        return pages[0] + ("\n\nSäg \"fortsätt svaret\" för nästa del." if len(pages)>1 else "")

    def scenes(self):
        scenes = []
        now = time.time()
        visual = self.current_visual
        if visual and visual["expires_at"] > now:
            scenes.append(visual)
        if not self.hidden_timers:
            with self.db() as db:
                rows = db.execute("SELECT id,label,due FROM timers WHERE status='pending' ORDER BY due LIMIT 3").fetchall()
            scenes.extend({"id": identifier, "kind": "metric", "title": label, "deadline": due, "pinned": True} for identifier, label, due in rows)
        scene = self.current_scene or self.get("pinned_scene")
        if scene and (scene.get("pinned") or scene.get("expires_at", 0) > now):
            scenes.append(scene)
        return (scenes+self.activity_scenes())[:6]

    def publish(self, scene=None, *, primary_visual=False, receipt=None):
        with self.guard:
            if scene is not None:
                if primary_visual:
                    # A later answer, status card or timer must not replace the artwork.
                    visual = self.validate_scene(scene)
                    if visual["kind"] == "sandbox" and not (visual["html"].strip() or visual["script"].strip()):
                        raise ValueError("An illustration needs visible HTML or an SVG-producing script")
                    if visual["kind"] == "chart" and len(visual["points"]) < 2:
                        raise ValueError("A chart needs at least two numeric points")
                    visual.update(id="primary-visual", primary_visual=True, pinned=False, receipt=receipt,
                                  expires_at=time.time() + 300)
                    self.current_visual = visual
                else:
                    if scene.get("merge") and self.current_scene and self.current_scene.get("kind")=="answer":
                        scene={**self.current_scene,**scene,"rows":scene.get("rows",self.current_scene.get("rows",[])),"sources":scene.get("sources") or self.current_scene.get("sources",[])}
                    self.current_scene = self.validate_scene(scene)
                    if self.current_scene.get("pinned"):
                        self.set("pinned_scene", self.current_scene)
            scenes = self.scenes()
            mirror_bridge.emit({"type": "scenes", "scenes": scenes})
            self.last_scene_signature=json.dumps(scenes,sort_keys=True)

    def acknowledge_visual(self, receipt):
        with self.guard:
            event = self.visual_receipts.get(receipt)
            if event and self.current_visual and self.current_visual.get("receipt") == receipt:
                event.set()
                return True
        return False

    @staticmethod
    def validate_scene(scene):
        if not isinstance(scene, dict) or scene.get("kind") not in ("list", "metric", "chart", "sandbox","answer"):
            raise ValueError("Unsupported scene")
        result = {"id": str(scene.get("id", "answer"))[:80], "kind": scene["kind"], "title": str(scene.get("title", ""))[:100], "pinned": bool(scene.get("pinned", False)), "requested":bool(scene.get("requested",False)), "expires_at": time.time() + 90}
        if result["kind"] in ("list","answer"):
            result["rows"] = [{"label": str(r.get("label", ""))[:120], "value": str(r.get("value", ""))[:120], **({"at": float(r["at"])} if isinstance(r.get("at"), (float, int)) else {})} for r in scene.get("rows", [])[:8] if isinstance(r, dict)]
            if result["kind"]=="answer":
                result["text"]=str(scene.get("text",""))[:16000]
                result["sources"]=[{"title":str(s.get("title",""))[:120],"url":s["url"][:1000]} for s in scene.get("sources",[])[:4] if isinstance(s,dict) and isinstance(s.get("url"),str) and s["url"].startswith(("https://","http://"))]
                result["expires_at"]=time.time()+300
        elif result["kind"] == "metric":
            result["value"] = str(scene.get("value", ""))[:200]
        elif result["kind"] == "chart":
            result["points"] = [float(v) for v in scene.get("points", [])[:100] if isinstance(v, (float, int)) and math.isfinite(v) and abs(v) <= 1e12]
        else:
            result["html"] = str(scene.get("html", ""))[:16000]
            result["script"] = str(scene.get("script", ""))[:8000]
            result["pinned"] = False
        return result

    def home(self, arguments, *, timeout=25):
        scope = getattr(self.dispatch_context, "voice_scope", None)
        from tool_server import changes_state
        is_write = (arguments.get("operation") == "call_service" if arguments.get("action") == "ha"
                    else changes_state("home_control", arguments))
        if not self.voice_turn_valid(scope, is_write):
            return {"status":"cancelled","not_sent":True,"message":"Den tidigare frågan gäller inte längre."}
        address = "/run/user/" + str(os.getuid()) + "/mirror-home-tools.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(.25)
            connection.connect(address)
            if not self.voice_turn_valid(scope, is_write):
                return {"status":"cancelled","not_sent":True,"message":"Den tidigare frågan gäller inte längre."}
            connection.sendall((json.dumps(arguments) + "\n").encode())
            data = bytearray()
            deadline = time.monotonic() + timeout
            while b"\n" not in data:
                try:
                    chunk = connection.recv(65536)
                except socket.timeout:
                    if not self.voice_turn_valid(scope, is_write) or time.monotonic() >= deadline:
                        result = {"status":"uncertain" if is_write else "blocked",
                                  "message":"Inget säkert kvitto från Home Assistant. Kontrollera aktuellt läge innan du försöker igen."}
                        break
                    continue
                if not chunk:
                    result = {"status":"uncertain" if is_write else "blocked",
                              "message":"Anslutningen till Home Assistant avbröts. Kontrollera aktuellt läge innan du försöker igen."}
                    break
                data.extend(chunk)
                if len(data) > 250000:
                    raise ValueError("Home result too large")
            else:
                result = json.loads(data.split(b"\n")[0])
        ids = arguments.get("entity_ids") or []
        if (arguments.get("action") == "ha" and arguments.get("operation") == "call_service"
                and arguments.get("domain") == "media_player"
                and arguments.get("service") in ("media_play","play_media","media_pause","media_stop","volume_set")
                and 0 < len(ids) <= 12 and result.get("status") in ("submitted","uncertain")
                and self.voice_turn_valid(scope,is_write)):
            # Playback/volume can settle after the first receipt. Re-read, never replay.
            try:
                time.sleep(.35)
                check = self.home({"action":"ha","operation":"state","domain":"media_player","entity_ids":ids}, timeout=2.5)
                if check.get("status") == "success" and check.get("entities"):
                    result = {**result,"observed":check["entities"]}
            except (OSError,ValueError):
                pass
        return self.music_receipt(arguments, result)

    @staticmethod
    def music_receipt(arguments, result):
        """Interpret old and new HA bridge receipts without replaying a write."""
        typed = arguments.get("action") == "ha" and arguments.get("operation") == "call_service" and arguments.get("domain") == "media_player"
        legacy = arguments.get("action") == "music" and arguments.get("operation") not in ("read", "status", "now_playing", "favorites")
        if not (typed or legacy):
            return result
        result = dict(result)
        if result.get("status") == "uncertain":
            if any(isinstance(s,dict) and s.get("state") == "playing" for s in result.get("observed", [])):
                return {**result,"message":"Sonos spelar nu, men jag fick inget säkert kvitto på just det kommandot."}
            return {**result, "message": "Jag fick inget säkert kvitto från Sonos. Uppspelningen kan ha startat; kontrollera aktuell status utan att skicka kommandot igen."}
        if result.get("status") not in ("success", "submitted"):
            return result
        states = [s for s in result.get("observed", []) if isinstance(s, dict)]
        ids = set(arguments.get("entity_ids") or ())
        exact = bool(ids) and ids <= {s.get("entity_id") for s in states}
        service = arguments.get("service")
        expected = {"media_play": {"playing"}, "media_pause": {"paused"},
                    "media_stop": {"idle", "paused", "off"}}.get(service)
        if typed and exact and expected and all(s.get("state") in expected for s in states if s.get("entity_id") in ids):
            result.update(status="success", verified=True)
        if typed and exact and service == "volume_set":
            try:
                volume = float(json.loads(arguments.get("data_json") or "{}")["volume_level"])
                if all(abs(float(s.get("attributes", {}).get("volume_level", -1)) - volume) <= .015
                       for s in states if s.get("entity_id") in ids):
                    result.update(status="success", verified=True)
            except (TypeError, ValueError, KeyError):
                pass
        result["accepted"] = True
        if result.get("verified") and service == "media_play":
            result["message"] = "Home Assistant bekräftar att Sonos spelar."
        elif result.get("verified"):
            result.setdefault("message", "Home Assistant bekräftar ändringen på Sonos.")
        elif any(s.get("state") == "playing" for s in states) and (service in ("media_play", "play_media") or arguments.get("operation") in ("play", "resume", "favorite", "play_favorite")):
            result["message"] = "Sonos spelar och kommandot togs emot. Jag kunde inte bekräfta exakt vilket spår eller vilken källa som valdes."
        else:
            result["message"] = "Home Assistant tog emot Sonos-kommandot. Slutläget är ännu inte bekräftat."
        return result

    def departures(self, station=None, mode="TRAIN"):
        station = station or self.settings.get("default_station")
        if not station:
            return {"status": "needs_input", "question": "Vilken station vill du se avgångar från?"}
        if time.time() < self.get("sl_retry_at", 0):
            return {"status": "blocked", "error": "SL is temporarily rate-limited; no expired departures are presented."}
        def fetch(url):
            try:
                return request_json(url, timeout=10)
            except urllib.error.HTTPError as error:
                if error.code in (429, 503):
                    retry = error.headers.get("Retry-After", "60")
                    self.set("sl_retry_at", time.time() + min(900, max(30, int(retry) if retry.isdigit() else 60)))
                raise
        cached = self.get("sl_sites", {})
        if time.time() - cached.get("at", 0) > 86400:
            sites = fetch("https://transport.integration.sl.se/v1/sites")
            cached = {"at": time.time(), "items": [{"id": s["id"], "name": s["name"]} for s in sites]}
            self.set("sl_sites", cached)
        matches = [s for s in cached["items"] if normalize(s["name"]) == normalize(station)]
        if not matches:
            matches = [s for s in cached["items"] if normalize(station) in normalize(s["name"])]
        if len(matches) != 1:
            return {"status": "needs_input", "question": "Vilken station menar du?", "matches": matches[:5]}
        site = matches[0]
        key = "sl_departures_" + str(site["id"])
        result = self.get(key, {})
        if time.time() - result.get("retrieved_at", 0) > 30:
            raw = fetch("https://transport.integration.sl.se/v1/sites/" + str(site["id"]) + "/departures")
            result = {"retrieved_at": time.time(), "raw": raw}
            self.set(key, result)
        departures = []
        for d in result["raw"].get("departures", []):
            line = d.get("line", {})
            if mode != "ANY" and line.get("transport_mode") != mode:
                continue
            date = d.get("expected") or d.get("scheduled")
            if not date:
                continue
            parsed = datetime.fromisoformat(date.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ZoneInfo("Europe/Stockholm"))
            if parsed.timestamp() < time.time():
                continue
            departures.append({"destination": d.get("destination", ""), "line": line.get("designation", ""), "at": parsed.timestamp(), "platform": d.get("stop_point", {}).get("designation"), "display": d.get("display", "")})
        departures = sorted(departures, key=lambda d: d["at"])[:6]
        scene = {"kind": "list", "title": site["name"], "rows": [{"label": d["line"] + " " + d["destination"] + (" · " + d["platform"] if d["platform"] else ""), "value": datetime.fromtimestamp(d["at"], ZoneInfo("Europe/Stockholm")).strftime("%H:%M"), "at": d["at"]} for d in departures]}
        self.publish(scene)
        return {"status": "success", "station": site, "departures": departures, "retrieved_at": result["retrieved_at"], "source": "https://transport.integration.sl.se/v1/sites/" + str(site["id"]) + "/departures"}

    @staticmethod
    def calculate(text):
        allowed = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow}
        tree = ast.parse(text, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 40:
            raise ValueError("Calculation is too large")
        def visit(node):
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                value = node.value
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
                value = (-1 if isinstance(node.op, ast.USub) else 1) * visit(node.operand)
            elif isinstance(node, ast.BinOp) and type(node.op) in allowed:
                left, right = visit(node.left), visit(node.right)
                if isinstance(node.op, ast.Pow) and (abs(right) > 12 or abs(left) > 1e6):
                    raise ValueError("Exponent exceeds the calculation limit")
                value = allowed[type(node.op)](left, right)
            else:
                raise ValueError("Only arithmetic is supported")
            if not math.isfinite(value) or abs(value) > 1e15:
                raise ValueError("Result exceeds the calculation limit")
            return value
        return visit(tree.body)

    def everyday(self, action, text="", seconds=None, timezone="Europe/Stockholm"):
        if action == "time":
            return {"status": "success", "time": datetime.now(ZoneInfo(timezone)).isoformat(), "timezone": timezone}
        if action == "calculate":
            result = self.calculate(text)
            self.publish({"kind": "metric", "title": text, "value": str(result)})
            return {"status": "success", "expression": text, "result": result}
        if action == "convert":
            match = re.fullmatch(r"\s*(-?\d+(?:[.,]\d+)?)\s*([a-zA-Z°/]+)\s+(?:to|till|i)\s+([a-zA-Z°/]+)\s*", text)
            if not match:
                raise ValueError("Use a conversion such as 12 km to mi")
            amount = float(match[1].replace(",", "."))
            units = {"m": ("length", 1), "km": ("length", 1000), "cm": ("length", .01), "mm": ("length", .001), "mi": ("length", 1609.344), "inch": ("length", .0254), "ft": ("length", .3048), "kg": ("mass", 1), "g": ("mass", .001), "lb": ("mass", .45359237), "km/h": ("speed", 1), "mph": ("speed", 1.609344)}
            source, target = match[2].lower(), match[3].lower()
            if source in ("c", "°c") and target in ("f", "°f"):
                value = amount * 9 / 5 + 32
            elif source in ("f", "°f") and target in ("c", "°c"):
                value = (amount - 32) * 5 / 9
            else:
                if source not in units or target not in units or units[source][0] != units[target][0]:
                    raise ValueError("Unsupported or incompatible units")
                value = amount * units[source][1] / units[target][1]
            self.publish({"kind": "metric", "title": text, "value": f"{value:.6g} {target}"})
            return {"status": "success", "value": value, "unit": target}
        if action in ("timer_set", "reminder_set"):
            if not isinstance(seconds, (float, int)) or not 1 <= seconds <= 604800:
                raise ValueError("Timer must be between one second and seven days")
            identifier, due = str(uuid.uuid4())[:8], time.time() + seconds
            with self.db() as db:
                db.execute("INSERT INTO timers VALUES (?,?,?,'pending')", (identifier, text[:80] or "Timer", due))
            self.hidden_timers = False
            self.publish()
            return {"status": "success", "id": identifier, "label": text or "Timer", "due": due, "seconds": seconds}
        if action == "timer_list":
            with self.db() as db:
                rows = db.execute("SELECT id,label,due FROM timers WHERE status='pending' ORDER BY due").fetchall()
            return {"status": "success", "timers": [{"id": r[0], "label": r[1], "due": r[2]} for r in rows]}
        if action == "timer_cancel":
            with self.db() as db:
                changed = db.execute("UPDATE timers SET status='cancelled' WHERE status='pending' AND (id=? OR label=?)", (text, text)).rowcount
            self.publish()
            return {"status": "success" if changed else "not_found", "cancelled": changed}
        if action == "forget":
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                epoch = db.execute("SELECT value FROM kv WHERE key='memory_epoch'").fetchone()
                db.execute("INSERT OR REPLACE INTO kv VALUES ('memory_epoch',?)",(json.dumps((json.loads(epoch[0]) if epoch else 0)+1),))
                db.execute("DELETE FROM kv WHERE key IN ('recent','recent_history','answer_pages')")
            return {"status": "success", "forgotten": "recent conversation"}
        if action == "answer_continue":
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                row=db.execute("SELECT value FROM kv WHERE key='answer_pages'").fetchone()
                data=json.loads(row[0]) if row else {}
                pages=data.get("remaining") or []
                if not pages or time.time() >= data.get("expires_at",0):
                    return {"status":"not_found","text":"Jag har ingen nästa del kvar för uppläsning."}
                text=pages.pop(0)
                db.execute("UPDATE kv SET value=? WHERE key='answer_pages'",(json.dumps(data),))
            if pages:
                text += "\n\nSäg \"fortsätt svaret\" för nästa del."
            self.publish({"kind":"answer","title":"Fortsättning","text":text})
            return {"status":"success","text":text}
        if action == "preference":
            prefs = self.get("preferences", [])
            if text and text not in prefs:
                self.set("preferences", (prefs + [text[:120]])[-10:])
            return {"status": "success"}
        if action == "clear_screen":
            with self.guard:
                self.current_scene = self.current_visual = None
            self.set("pinned_scene", None)
            self.hidden_timers = True
            with self.db() as db:
                self.set("hidden_activity",[r[0] for r in db.execute("SELECT id FROM activity").fetchall()])
            self.publish()
            return {"status": "success", "timers_continue": True}
        raise ValueError("Unsupported everyday action")

    def coding_job(self, action, scope="website", task="", job_id=""):
        now = time.time()
        with self.db() as db:
            if action == "start":
                if scope not in ("website", "mirror") or not task.strip():
                    raise ValueError("A scoped, explicit build request is required")
                identifier = str(uuid.uuid4())[:12]
                db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)", (identifier, scope, task[:2000], "queued", now, now, "", ""))
                # The persisted job survives voice closing; the screen follows its state.
                db.commit()
                self.activity(identifier,kind="build",title=task,state="queued",phase="Byggjobb köat")
                return {"status": "success", "job_id": identifier, "state": "queued", "voice_can_close": True}
            if action == "cancel":
                row = db.execute("SELECT id,status FROM jobs WHERE status IN ('queued','running','blocked') AND (?='' OR id=?) ORDER BY created DESC LIMIT 1", (job_id, job_id)).fetchone()
                if row:
                    db.execute("UPDATE jobs SET status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancel_requested' END,updated=? WHERE id=?", (now, row[0]))
                    db.commit()
                    self.activity(row[0],kind="build",state="cancelled" if row[1]=="queued" else "waiting",phase="Avbrutet" if row[1]=="queued" else "Avbryter byggjobbet")
                return {"status": "success" if row else "not_found", "job_id": row[0] if row else None}
            if action == "resume":
                row = db.execute("SELECT id FROM jobs WHERE status IN ('blocked','interrupted') AND (?='' OR id=?) ORDER BY created DESC LIMIT 1", (job_id, job_id)).fetchone()
                if row:
                    db.execute("UPDATE jobs SET status='queued',updated=? WHERE id=?", (now, row[0]))
                return {"status": "success" if row else "not_found", "job_id": row[0] if row else None, "state": "queued" if row else None}
            rows = db.execute("SELECT id,scope,status,result FROM jobs WHERE (?='' OR id=?) ORDER BY created DESC LIMIT 5", (job_id, job_id)).fetchall()
            return {"status": "success", "jobs": [{"id": r[0], "scope": r[1], "state": r[2], "result": r[3]} for r in rows]}

    def dispatch(self, name, arguments, call_id, user_text="", voice_scope=None):
        from tool_server import changes_state
        if voice_scope is None:
            voice_scope = getattr(self.dispatch_context, "voice_scope", None)
        mutating = changes_state(name, arguments)
        if not self.voice_turn_valid(voice_scope, mutating):
            return {"status":"cancelled","not_sent":True,"message":"Den tidigare frågan gäller inte längre."}
        fingerprint = hashlib.sha256(json.dumps([name, arguments], sort_keys=True).encode()).hexdigest()
        with self.guard:
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute("SELECT fingerprint,status,result FROM tool_results WHERE id=?", (call_id,)).fetchone()
                if row:
                    if row[0] != fingerprint:
                        return {"status": "failed", "error": "Action ID reused with different arguments"}
                    return json.loads(row[2]) if row[1] == "completed" else {"status": "uncertain", "error": "Action was started; inspect real state before repeating it."}
                db.execute("INSERT INTO tool_results VALUES (?,?,'started','{}')", (call_id, fingerprint))
        previous_scope = getattr(self.dispatch_context, "voice_scope", None)
        self.dispatch_context.voice_scope = voice_scope
        try:
            if self.voice_turn_valid(voice_scope, mutating):
                result = self._dispatch(name, arguments, call_id, user_text)
            else:
                result = {"status":"cancelled","not_sent":True,"message":"Den tidigare frågan gäller inte längre."}
        finally:
            self.dispatch_context.voice_scope = previous_scope
        with self.guard:
            with self.db() as db:
                db.execute("UPDATE tool_results SET status='completed',result=? WHERE id=?", (json.dumps(result), call_id))
            return result

    def set_house_lights(self, state):
        if state not in ("on", "off"):
            raise ValueError("Unsupported light state")
        catalog = self.home({"action": "catalog", "operation": "status"})
        if catalog.get("status") != "success":
            return catalog
        if "full_home_assistant_v1" not in catalog.get("capabilities", []):
            return self.home({"action": "lights", "operation": state, "target": "all"})

        lamp_ids = {entry["entity_id"] for entry in catalog.get("entities", [])
                    if entry.get("role") == "light" or entry["entity_id"].startswith("light.")}
        # Include the three verified lamp outlets missing from the lighting
        # catalog, provided they still exist in Home Assistant.
        extra_lamp_outlets = {"switch.trappa_nere", "switch.bibliotek", "switch.exempel_lamputtag"}
        query = {"action": "ha", "operation": "entities", "domain": "switch"}
        while extra_lamp_outlets - lamp_ids:
            switches = self.home(query, timeout=4)
            if switches.get("status") != "success":
                return switches
            lamp_ids.update(entry["entity_id"] for entry in switches.get("entities", [])
                            if entry["entity_id"] in extra_lamp_outlets)
            if switches.get("next_offset") is None:
                break
            query["offset"] = switches["next_offset"]
        # These light helpers and the corresponding outlets control the same
        # devices. Prefer the outlet when both are present.
        for suffix in ("exempel_lamputtag", "biblioteket_schatull"):
            if "switch." + suffix in lamp_ids:
                lamp_ids.discard("light." + suffix)
        if not lamp_ids:
            return {"status": "blocked", "message": "Jag hittade inga lampor i Home Assistant."}
        ids = sorted(lamp_ids)
        receipt = self.home({"action": "ha", "operation": "call_service",
                             "domain": "homeassistant", "service": "turn_" + state,
                             "entity_ids": ids})
        if receipt.get("status") != "success" and not receipt.get("accepted"):
            return receipt
        observed = {entry["entity_id"]: entry["state"] for entry in (receipt.get("observed") or [])}
        unconfirmed = [entity_id for entity_id in ids if observed.get(entity_id) != state]
        return {**receipt, "status": "partial_failure" if unconfirmed else "success", "verified": not unconfirmed,
                "count": len(ids), "observed": observed, "unconfirmed": unconfirmed}

    def _dispatch(self, name, arguments, call_id, user_text=""):
        with self.guard:
            if call_id in self.cached_calls:
                return self.cached_calls[call_id]
        try:
            if name == "set_lights":
                if arguments["room"] == "all":
                    result = self.set_house_lights(arguments["state"])
                else:
                    result=self.home({'action':'lights','operation':arguments['state'],'target':arguments['room'],'target_kind':'room'})
            elif name == "set_blinds":
                result=self.home({'action':'blinds','operation':arguments['direction'],'target':arguments.get('target') or 'bada'})
            elif name == "home_status":
                result={'status':'success','home':self.home_context()}
            elif name == "assistant_settings":
                result = self.assistant_settings(**arguments)
            elif name == "home_assistant":
                capabilities = self.home({'action':'catalog','operation':'status'})
                if 'full_home_assistant_v1' not in capabilities.get('capabilities', []):
                    result = {'status':'blocked','error':'The Home Assistant bridge must be upgraded before full access is available. Existing lights and blinds remain available.'}
                else:
                    result = self.home({**arguments, 'action':'ha', 'operation':arguments['action']})
            elif name == "home_request":
                from home_nlu import execute
                result=execute(self,arguments['text'],call_id)
            elif name == "weather":
                from public_tools import weather
                result=weather(self,**arguments)
            elif name == "information":
                from public_tools import information
                result=information(self,**arguments)
            elif name=="tasks":
                self.activity(call_id.rpartition(":")[0],kind="status",phase="Kontrollerar pågående arbete")
                result=self.tasks(**arguments,exclude=call_id.rpartition(":")[0])
            elif name == "everyday":
                result = self.everyday(**arguments)
            elif name == "departures":
                result = self.departures(**arguments)
            elif name == "home_control":
                result = self.home(arguments)
                if result.get("scene"):
                    self.publish(result["scene"])
            elif name == "show_scene":
                requested = bool(re.search(r"\b(?:visualisera|visualize|rita|draw|visa|show)\b",normalize(user_text)))
                kind = arguments.get("kind")
                scene = {**arguments, "requested": requested}
                if kind in ("sandbox","chart"):
                    receipt = uuid.uuid4().hex
                    ready = threading.Event()
                    with self.guard:
                        self.visual_receipts[receipt] = ready
                    try:
                        self.publish(scene, primary_visual=True, receipt=receipt)
                        confirmed = ready.wait(2)
                    finally:
                        with self.guard:
                            self.visual_receipts.pop(receipt,None)
                    result = {"status":"success" if confirmed else "submitted", "displayed":kind,
                              "verified":confirmed,"message":"Illustrationen ritades i spegelns webbläsare." if confirmed else "Illustrationen skickades men spegelns webbläsare har inte bekräftat att den ritades."}
                else:
                    self.publish(scene)
                    result = {"status": "success", "displayed": kind}
            elif name == "coding_job":
                if arguments.get("action") == "start" and not explicit_build_request(user_text,arguments.get("scope","website")):
                    raise ValueError("A direct user build/change request is required")
                if arguments.get("action") == "resume" and not re.match(r"^(?:(?:please|can you|kan du|snalla)\s+)?(?:resume|continue|fortsatt)\b", normalize(user_text)):
                    raise ValueError("An explicit request to resume the build is required")
                result = self.coding_job(**arguments)
            else:
                raise ValueError("Unknown tool")
            if name != "show_scene" and result.get("status")=="success" and self.current_scene and re.search(r"\b(?:visualisera|visualize|rita|draw|visa|show)\b",normalize(user_text)):
                self.current_scene["requested"]=True
                self.publish()
        except Exception as error:
            result = {"status": "failed", "error": str(error)[:250]}
        with self.guard:
            self.cached_calls[call_id] = result
            if len(self.cached_calls) > 100:
                self.cached_calls.pop(next(iter(self.cached_calls)))
        return result

    def tick(self):
        self.cancel_obsolete_jobs()
        with self.db() as db:
            due = db.execute("SELECT id,label FROM timers WHERE status='pending' AND due<=?", (time.time(),)).fetchall()
            for identifier, label in due:
                db.execute("UPDATE timers SET status='fired' WHERE id=? AND status='pending'", (identifier,))
        for identifier, label in due:
            self.hidden_timers = False
            self.publish({"kind": "metric", "title": label, "value": "✓"})
            subprocess.Popen(["sh", "-c", "sox -n -r 48000 -c 1 -t wav - synth 0.35 sine 880 vol 0.08 | paplay --device=alsa_output.platform-soc_sound.stereo-fallback"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if json.dumps(self.scenes(),sort_keys=True)!=self.last_scene_signature:
            self.publish()

    def admin_status(self):
        with self.db() as db:
            usage = db.execute("SELECT kind,model,count(*),round(sum(seconds),1) FROM usage GROUP BY kind,model").fetchall()
        return {"voice_model": "gpt-live-1", "backend_model": "openai-api", "api_model": "gpt-6.1-sol", "api_text_fallback": False,
                "api_bridge": self.get("api_bridge", {}), "voice_budget": self.voice_budget(), "cost_estimate": self.cost_estimate(),
                "usage": usage, "timers": self.everyday("timer_list"), "jobs": self.coding_job("status"), "settings": self.settings}

    def cost_estimate(self):
        month = datetime.now(ZoneInfo("Europe/Stockholm")).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.db() as db:
            voice = db.execute("SELECT coalesce(sum(seconds),0) FROM usage WHERE kind IN ('voice','check') AND created>=?", (month,)).fetchone()[0]
            calls = db.execute("SELECT data FROM usage WHERE kind='api_request' AND created>=?", (month,)).fetchall()
        data = [json.loads(row[0]) for row in calls]
        backend = sum(row.get("estimated_usd", 0) for row in data)
        return {"currency": "USD", "voice_usd": round(voice / 60 * .05, 4), "backend_usd": round(backend, 4),
                "total_usd": round(voice / 60 * .05 + backend, 4), "api_requests": len(data),
                "web_search_calls": sum(row.get("web_search_calls", 0) for row in data),
                "monthly_target_usd": self.settings["monthly_cost_target_usd"], "hard_limit": False,
                "basis": "Recorded mirror usage at Standard list rates; excludes tax, unreported/in-flight usage and other applications"}
