#!/usr/bin/env bash
# Called from the installer with a fresh virtual environment.
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
cd "$1"
py=.venv/bin/python
tflite=2.13.0
if [[ $("$py" -c 'import sys; print(sys.version_info.minor)') == 11 ]]; then tflite=2.14.0; fi
index=()
if [[ $(dpkg --print-architecture) == armhf ]]; then
    index=(--extra-index-url https://www.piwheels.org/simple)
fi
"$py" -m pip install --only-binary=:all: "${index[@]}" 'numpy==1.26.4' "tflite-runtime==$tflite" tqdm requests 'websocket-client>=1.5,<2'
# TFLite only. Avoid the optional ONNX and model training stack.
"$py" -m pip install --ignore-installed --only-binary=:all: --no-deps 'openwakeword==0.6.0'
oww=$("$py" -c 'import importlib.util as u;print(next(iter(u.find_spec("openwakeword").submodule_search_locations)))')
[[ "$oww" == "$PWD/.venv/"* ]] || { echo "openWakeWord måste ligga i den nya miljön." >&2; exit 1; }
sed -i 's/\r$//' "$oww/__init__.py"
patch --batch --forward -d "$oww" -p1 < "$src/hardware/openwakeword-arm32.patch"
mkdir -p "$oww/resources/models"
(
    cd "$oww/resources/models"
    for model in embedding_model hey_jarvis_v0.1 melspectrogram; do
        curl -fsSL --retry 3 "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/$model.tflite" -o "$model.tflite"
    done
    sha256sum --check <<'HASHES'
c0aea21eb84a4ce90a08c870da41b7a7173b45269e6a3207c71d67c40f3a59d8  embedding_model.tflite
14bff778604985e1b5c19f0f7bbe477a69cf281d8db34b232b3b972411f710e2  hey_jarvis_v0.1.tflite
96fa0adccb6e8cf95cb14465409a1a2898ee4a96a85bb9ed3c7eb0e68bf163e8  melspectrogram.tflite
HASHES
)
"$py" - <<'PY'
import assistant, api_worker, audio_hub, tool_server, openwakeword
from openwakeword.model import Model
Model(wakeword_models=[openwakeword.MODELS['hey_jarvis']['model_path']], inference_framework='tflite')
print("Väckordet är inläst.")
PY
