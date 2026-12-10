"""Owner-only typed tools, including registered HA services. No host shell."""
import json
import os
from pathlib import Path
import socketserver
import threading
import time


def changes_state(name,args):
    if name == "assistant_settings":return args.get("action") == "update"
    if name == "home_assistant":return args.get("action") == "call_service"
    if name in ('set_lights','set_blinds','home_request'):return True
    if name=="home_control":
        return args.get("action") not in ("catalog","calendar","weather") and args.get("operation") not in ("status","read","favorites","now_playing")
    if name=="everyday":
        return args.get("action") not in ("time","calculate","convert","timer_list")
    if name=="coding_job":
        return args.get("action")!="status"
    if name=="tasks":return args.get("action")=="cancel"
    return False


def start(runtime, socket_path=None):
    path = Path(socket_path) if socket_path else Path("/run/user") / str(os.getuid()) / "mirror-runtime-tools.sock"
    if path.exists():
        if not path.is_socket():
            raise RuntimeError("Unexpected runtime tool path")
        path.unlink()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(30)
            try:
                raw = self.rfile.readline(32001)
                if len(raw) > 32000:
                    raise ValueError("Tool request too large")
                request = json.loads(raw)
                receipt = request.get("visual_ack")
                if isinstance(receipt, str) and len(receipt) == 32:
                    result = {"status":"success" if runtime.acknowledge_visual(receipt) else "not_found"}
                    self.wfile.write((json.dumps(result) + "\n").encode())
                    return
                with runtime.db() as db:
                    row = db.execute("SELECT payload,created FROM delegations WHERE id=? AND owner=? AND status='running' AND kind='assistant'",
                                     (request.get("job"), request.get("owner"))).fetchone()
                if not row:
                    raise ValueError("An active claimed assistant request is required")
                age=time.time()-row[1]
                if age>900 or age>90 and changes_state(request.get("name"),request.get("arguments",{})):
                    raise ValueError("This control request has expired; no action executed")
                payload = json.loads(row[0])
                user_turns=[t["text"] for t in payload.get("turns",[]) if t.get("role")=="user"]
                user_text=user_turns[-1] if user_turns else ""
                from assistant_runtime import normalize
                if normalize(user_text).strip(".! ") in ("ja","yes","gor det","do it","precis","okej","ok") and len(user_turns)>1:
                    user_text=user_turns[-2]+"\n"+user_text
                index = request.get("index")
                if not isinstance(index, int) or not 0 <= index < 16:
                    raise ValueError("Tool action limit exceeded")
                result = runtime.dispatch(request.get("name"), request.get("arguments", {}), request["job"] + ":" + str(index), user_text, voice_scope=payload.get("voice_scope"))
            except Exception as error:
                result = {"status": "failed", "error": str(error)[:250]}
            self.wfile.write((json.dumps(result, ensure_ascii=False) + "\n").encode())

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

    server = Server(str(path), Handler)
    os.chmod(path, 0o600)
    threading.Thread(target=server.serve_forever, daemon=True, name="mirror-typed-tools").start()
    return server
