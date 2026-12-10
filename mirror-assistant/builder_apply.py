"""Apply only a known mirror file manifest, preserving concurrent user edits."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

from codex_builder import MIRROR_FILES


def health():
    try:
        urllib.request.urlopen("http://raspberrypi.local:8080/", timeout=2).close()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect("/run/user/1000/mirror-assistant-control.sock")
            client.sendall(b'{"action":"status"}')
            return json.loads(client.recv(10000)).get("ok", False)
    except Exception:
        return False


def main(request):
    identifier = request["id"]
    if not re.fullmatch(r"[a-f0-9-]{8,40}", identifier):
        raise ValueError("Invalid build identifier")
    stage = Path.home() / "mirror-assistant/staging" / ("build-" + identifier)
    files = request["files"]
    if not files:
        return {"status": "success", "backup": "No files changed"}
    for name, original in files.items():
        if name not in MIRROR_FILES or (stage / name).is_symlink():
            raise ValueError("File outside the deployment manifest")
        target = Path(MIRROR_FILES[name])
        if hashlib.sha256(target.read_bytes()).hexdigest() != original:
            raise RuntimeError("Live file changed since staging; user edits preserved")
        if name.endswith(".py"):
            subprocess.run(["python3", "-m", "py_compile", str(stage / name)], check=True)
        elif name.endswith(".js"):
            subprocess.run(["node", "--check", str(stage / name)], check=True)
    backup = Path.home() / "mirror-assistant/backups" / ("codex-build-" + identifier)
    backup.mkdir(mode=0o700)
    for name in files:
        shutil.copy2(MIRROR_FILES[name], backup / name)
    try:
        for name in files:
            shutil.copy2(stage / name, MIRROR_FILES[name])
        if any(name.endswith(".py") for name in files):
            subprocess.run(["python3", "-c", "import sys,unittest;sys.path.insert(0,'/home/pi/mirror-assistant');sys.path.append('/home/pi/mirror-assistant/staging/core-20261022');r=unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromNames(['test_runtime','test_assistant','test_mirror_bridge','test_activation_budget','test_api_worker']));sys.exit(not r.wasSuccessful())"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=40)
        subprocess.run(["pm2", "restart", "mm"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            time.sleep(2)
            if health():
                time.sleep(3)
                if health():
                    return {"status": "success", "backup": str(backup)}
        raise RuntimeError("Startup health check failed")
    except Exception:
        for name in files:
            shutil.copy2(backup / name, MIRROR_FILES[name])
        subprocess.run(["pm2", "restart", "mm"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        raise


if __name__ == "__main__":
    try:
        data = sys.stdin.buffer.read(20001)
        if len(data) > 20000:
            raise ValueError("Deployment manifest too large")
        print(json.dumps(main(json.loads(data))))
    except Exception as error:
        print(json.dumps({"status": "failed", "error": str(error)[:250]}))
        raise SystemExit(1)
