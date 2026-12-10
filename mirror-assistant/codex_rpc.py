"""Fixed SSH entry point for the signed-in Windows Codex worker. JSON only."""
import json
import os
import socket
import sys
import time
from assistant_runtime import Runtime, SCHEMAS


def run(runtime, request):
    op = request.get("op")
    now = time.time()
    api = request.get("backend") == "openai-api"
    bridge_key = "api_bridge" if api else "codex_bridge"
    billing = "OpenAI API" if api else "ChatGPT/Codex"
    if op == "claim":
        owner = str(request.get("owner", ""))[:80]
        if not owner:
            raise ValueError("Worker identity required")
        if not api:
            runtime.set(bridge_key, {"at": now, "owner": owner, "location":request.get("location","windows"), "billing": billing, "api_fallback": False})
        with runtime.db() as db:
            if api and not db.execute("SELECT 1 FROM delegations WHERE status='queued' LIMIT 1").fetchone():
                return {"job": None}
            db.execute("BEGIN IMMEDIATE")
            # A lost worker must never silently repeat a potentially completed action.
            db.execute("UPDATE delegations SET status='interrupted',result=?,payload='{}',updated=? WHERE status='running' AND updated<?",
                       (json.dumps({"status": "interrupted", "error": "Worker stopped; inspect actual state before repeating actions."}), now, now - 180))
            db.execute("DELETE FROM delegations WHERE created<?", (now - 86400,))
            db.execute("UPDATE delegations SET status='blocked',result=?,payload='{}',updated=? WHERE kind='assistant' AND status='queued' AND created<?",
                       (json.dumps({"status": "blocked", "error": "Request expired before the API worker picked it up; no action was executed." if api else "Request expired before Codex picked it up; no action was executed."}), now, now - 900))
            row = db.execute("SELECT id,kind,payload FROM delegations WHERE status='queued' ORDER BY CASE kind WHEN 'assistant' THEN 0 ELSE 1 END,created LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE delegations SET status='running',updated=?,owner=? WHERE id=?", (now, owner, row[0]))
        if row and row[1]=="assistant":
            runtime.activity(row[0],state="running",phase="Sol bearbetar frågan")
        return {"job": {"id": row[0], "kind": row[1], "payload": json.loads(row[2]), "tools": SCHEMAS} if row else None}
    if op == "finish":
        result = request.get("result", {})
        identifier, owner = request["id"], request["owner"]
        if not isinstance(result, dict) or len(json.dumps(result)) > 100000:
            raise ValueError("Invalid result")
        with runtime.db() as db:
            owned = db.execute("SELECT kind,created FROM delegations WHERE id=? AND owner=?",(identifier,owner)).fetchone()
        if not owned:
            return {"status":"ignored","reason":"Unclaimed job"}
        # Account for completed inference even when its control request expired.
        runtime.record_usage(identifier,("api_" if api else "codex_")+owned[0],request.get("usage",{}).get("primary_model",runtime.settings["codex_model"]),data=request.get("usage",{}))
        with runtime.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT kind,payload FROM delegations WHERE id=? AND owner=? AND status IN ('running','cancel_requested')", (identifier, owner)).fetchone()
            if not row:
                return {"status": "ignored", "reason": "Unclaimed or already finished job"}
            payload = json.loads(row[1])
            if row[0] == "summary" and result.get("status") == "success":
                epoch = db.execute("SELECT value FROM kv WHERE key='memory_epoch'").fetchone()
                if payload.get("epoch", 0) == (json.loads(epoch[0]) if epoch else 0):
                    db.execute("INSERT OR REPLACE INTO kv VALUES ('recent',?)", (json.dumps({"at": owned[1], "text": str(result.get("text", ""))[:2000]}),))
            status = {"cancelled":"cancelled","blocked":"blocked","failed":"failed"}.get(result.get("status"), "completed")
            db.execute("UPDATE delegations SET status=?,result=?,payload='{}',updated=? WHERE id=?", (status, json.dumps(result), now, identifier))
        if owned[0]=="assistant":
            state="completed" if result.get("status")=="success" else "waiting" if result.get("status")=="needs_input" else "cancelled" if result.get("status")=="cancelled" else "blocked" if result.get("status")=="blocked" else "failed"
            detail=result.get("text") or result.get("message") or result.get("question") or result.get("error") or ""
            runtime.activity(identifier,state=state,phase="Klart" if state=="completed" else "Behöver mer information" if state=="waiting" else "Avbrutet" if state=="cancelled" else "Kunde inte slutföra",result=detail)
        return {"status": "success"}
    if op == "tool":
        # The daemon owns scene state and action deduplication; this process does not.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(30)
            client.connect(getattr(runtime,"tool_socket_path","/run/user/" + str(os.getuid()) + "/mirror-runtime-tools.sock"))
            client.sendall((json.dumps(request) + "\n").encode())
            data = bytearray()
            while b"\n" not in data and len(data) <= 250000:
                chunk = client.recv(65536)
                if not chunk:
                    break
                data.extend(chunk)
            return json.loads(data)
    if op == "context":
        with runtime.db() as db:
            row = db.execute("SELECT payload,created FROM delegations WHERE id=? AND owner=? AND status='running'", (request["id"], request["owner"])).fetchone()
            if row and now-row[1]>900:
                db.execute("UPDATE delegations SET status='blocked',payload='{}',result=? WHERE id=?", (json.dumps({"status":"blocked","error":"The control request expired; no further action was executed."}),request["id"]))
                return {"status":"expired"}
        return {"payload": json.loads(row[0])} if row else {"status": "unavailable"}
    if op=="activity":
        identifier=request["id"]
        with runtime.db() as db:
            active=db.execute("SELECT 1 FROM delegations WHERE id=? AND owner=? AND status='running'",(identifier,request["owner"])).fetchone()
        if not active and runtime.get("builder_owner_"+identifier)!=request["owner"]:
            raise ValueError("An active owned task is required")
        runtime.activity(identifier,kind=request.get("kind"),title=request.get("title",""),state=request.get("state","running"),phase=request.get("phase",""),model=request.get("model",""),result=request.get("result",""))
        return {"status":"success"}
    if op == "heartbeat":
        owner = str(request.get("owner", ""))[:80]
        runtime.set(bridge_key, {"at": now, "owner": owner, "location":request.get("location","windows"), "billing": billing, "api_fallback": False})
        with runtime.db() as db:
            db.execute("UPDATE delegations SET updated=? WHERE owner=? AND status='running'", (now, owner))
            if api:
                db.execute("UPDATE delegations SET status='interrupted',result=?,payload='{}',updated=? WHERE status='running' AND updated<?",
                           (json.dumps({"status":"interrupted","error":"Worker stopped; inspect current state before retrying."}),now,now-180))
                db.execute("UPDATE delegations SET status='cancelled',payload='{}',updated=? WHERE status='cancel_requested' AND updated<?",
                           (now,now-180))
        return {"status": "success"}
    if op == "build_claim":
        owner = str(request.get("owner", ""))[:80]
        if not owner:
            raise ValueError("Worker identity required")
        with runtime.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE jobs SET status='interrupted',result='Worker stopped; staged files and checkpoint retained.' WHERE status='running' AND updated<?", (now - 180,))
            row = db.execute("SELECT id,scope,task,session_id FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE jobs SET status='running',updated=? WHERE id=?", (now, row[0]))
                db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", ("builder_owner_" + row[0], json.dumps(owner)))
        if row:
            runtime.activity(row[0],kind="build",title=row[2],state="running",phase="Sol tar sig an byggjobbet")
        return {"job": {"id": row[0], "scope": row[1], "task": row[2], "session_id": row[3]} if row else None}
    if op == "build_state":
        identifier, owner = request["id"], request["owner"]
        if runtime.get("builder_owner_" + identifier) != owner:
            raise ValueError("Unclaimed build")
        with runtime.db() as db:
            row = db.execute("SELECT status FROM jobs WHERE id=?", (identifier,)).fetchone()
            state = request.get("state", "running")
            if state not in ("running", "completed", "failed", "blocked", "cancelled", "interrupted"):
                raise ValueError("Unsupported build state")
            if row and row[0] == "cancel_requested" and state == "running":
                return {"status": "cancel_requested"}
            db.execute("UPDATE jobs SET status=?,updated=?,result=?,session_id=CASE WHEN ?='' THEN session_id ELSE ? END WHERE id=?",
                       (state, now, str(request.get("result", ""))[:2000], request.get("session_id", ""), request.get("session_id", ""), identifier))
        if state != "running" and request.get("usage"):
            runtime.record_usage("build-" + identifier, "api_build" if api else "codex_build", request["usage"].get("primary_model",runtime.settings["codex_model"]), data=request["usage"])
        if state!="running":
            runtime.activity(identifier,kind="build",state=state,phase="Byggjobbet är klart" if state=="completed" else "Byggjobbet avbrutet" if state=="cancelled" else "Byggjobbet behöver åtgärdas",result=str(request.get("result",""))[:4000])
        return {"status": state}
    if op == "status":
        return runtime.admin_status()
    raise ValueError("Unsupported worker operation")


if __name__ == "__main__":
    try:
        data = sys.stdin.buffer.read(32001)
        if len(data) > 32000:
            raise ValueError("Request too large")
        result = run(Runtime(), json.loads(data))
    except Exception as error:
        result = {"status": "failed", "error": str(error)[:250]}
    print(json.dumps(result, ensure_ascii=False))
