#!/usr/bin/env bash
# First installation on an existing Raspberry Pi MagicMirror².
set -euo pipefail
umask 077
src=$(cd "$(dirname "$0")" && pwd)
mm=$HOME/MagicMirror
config=$mm/config/config.js
app=$HOME/mirror-assistant
modules=(MMM-MirrorConversation MMM-SiriWaveLine)
fail() { echo "$*" >&2; exit 1; }
[[ $EUID != 0 ]] || fail "Kör som samma användare som startar MagicMirror, utan sudo."
[[ -d $mm/modules && -f $config && ! -L $config && -w $config ]] || fail "Behöver en skrivbar, vanlig fil i $config."
[[ ! -e $config.template && ! -e $config.template.js ]] || fail "Du använder config.js.template. Följ den manuella guiden."
for target in "$app" "${modules[@]/#/$mm/modules/}"; do
    [[ ! -e $target && ! -L $target ]] || fail "$target finns redan. Inget har skrivits över."
done
command -v node >/dev/null || fail "Öppna en terminal med samma Node.js som MagicMirror."
/usr/bin/python3 -c 'import sys; sys.exit(not (9 <= sys.version_info.minor <= 11 and sys.version_info.major == 3))' ||
    fail "Den här versionen av TFLite kräver Python 3.9–3.11."
work=$(mktemp -d "$mm/config/.jarvis.XXXXXXXX")
created=()
cleanup() {
    local rc=$?
    if [[ -f $work/next/config.js ]]; then
        for target in "${created[@]}"; do rm -rf -- "$target"; done
    fi
    rm -rf -- "$work"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
mkdir "$work/next"
cp "$config" "$work/config.js"
chmod 600 "$work/config.js"
if ! node -e 'require.resolve("acorn", {paths: [process.argv[1]]})' "$mm" 2>/dev/null; then
    npm install --prefix "$work" --ignore-scripts --no-audit --no-fund acorn@8.14.0
fi
NODE_PATH="$work/node_modules" node "$src/scripts/config.cjs" "$work/config.js" "$work/next/config.js"
node --check "$work/next/config.js"

missing=()
for pkg in python3-venv python3-smbus pulseaudio-utils sox patch curl libopenblas0-pthread; do
    if [[ $(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || :) != "install ok installed" ]]; then
        missing+=("$pkg")
    fi
done
if (( ${#missing[@]} )); then
    echo "Följande systempaket behövs: ${missing[*]}"
    sudo apt-get update
    sudo apt-get install --no-remove -y "${missing[@]}"
fi
pactl list short sources | awk '{print $2}' | grep -Fx 'alsa_input.platform-soc_sound.stereo-fallback' >/dev/null ||
    fail "Hittar inte I²S-mikrofonen. Kontrollera ljudkort och PulseAudio enligt README."
pactl list short sinks | awk '{print $2}' | grep -Fx 'alsa_output.platform-soc_sound.stereo-fallback' >/dev/null ||
    fail "Hittar inte I²S-utgången. Kontrollera ljudkort och PulseAudio enligt README."
/usr/bin/python3 - <<'PY'
from smbus import SMBus
bus = SMBus(1)
try:
    for address in (0x18, 0x19):
        try:
            if bus.read_byte_data(address, 0x0f) == 0x33:
                break
        except OSError:
            pass
    else:
        raise SystemExit("Hittar ingen LIS3DH på I²C-buss 1. Kontrollera kopplingen.")
finally:
    bus.close()
PY

mkdir "$app"
created+=("$app")
cp "$src"/mirror-assistant/{*.py,worker-config.json,start.sh} "$app/"
cp -R "$src/mirror-assistant/testdata" "$app/"
/usr/bin/python3 -m venv --system-site-packages "$app/.venv"
bash "$src/scripts/voice.sh" "$app"
if [[ ! -s $HOME/.config/mirror-assistant/openai.key ]]; then
    "$app/.venv/bin/python" "$app/setup_key.py"
fi
touch "$app/.manage-api-worker"
for module in "${modules[@]}"; do
    mkdir "$mm/modules/$module"
    created+=("$mm/modules/$module")
    cp -R "$src/modules/$module/." "$mm/modules/$module/"
done
cmp -s "$config" "$work/config.js" || fail "config.js har ändrats under installationen. Försök igen."
mkdir -p "$HOME/.config/mirror-assistant"
backup=$(mktemp "$HOME/.config/mirror-assistant/config.js.XXXXXXXX")
cp "$work/config.js" "$backup"
chmod 600 "$backup"
echo "Säkerhetskopia: $backup"
chmod --reference="$config" "$work/next/config.js"
mv "$work/next/config.js" "$config"
echo "Klart! Starta om MagicMirror som vanligt. Låt ramen stå still i tio sekunder och säg Hey Jarvis."
