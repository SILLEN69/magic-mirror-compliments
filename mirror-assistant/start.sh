#!/bin/bash
set -e
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
exec python3 /home/pi/mirror-assistant/assistant.py "$@"
