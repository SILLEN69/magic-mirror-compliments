#!/usr/bin/env python3
"""Enter an OpenAI key locally; never echo it or put it in shell history."""
import getpass
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

KEY_PATH = Path.home() / ".config/mirror-assistant/openai.key"


def main():
    if not sys.stdin.isatty():
        raise SystemExit("Run this in an interactive Pi terminal (ssh -t).")
    key = getpass.getpass("OpenAI API key (hidden): ").strip()
    if not key or any(c.isspace() for c in key):
        raise SystemExit("No valid key entered. Nothing saved.")
    request = urllib.request.Request(
        "https://api.openai.com/v1/models",
        headers={"Authorization": "Bearer " + key},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            models = {m["id"] for m in json.load(response).get("data", [])}
    except urllib.error.HTTPError as error:
        raise SystemExit(f"OpenAI returned HTTP {error.code}. Nothing saved.")
    except urllib.error.URLError:
        raise SystemExit("Could not reach OpenAI. Nothing saved.")
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(KEY_PATH.parent, 0o700)
    fd = os.open(str(KEY_PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as output:
        output.write(key + "\n")
    print("Key accepted and saved privately on this Pi.")
    print("GPT-Live model listed:", "gpt-live-1" in models)
    print("Session access and billing will be checked by the assistant's connection test.")


if __name__ == "__main__":
    main()
