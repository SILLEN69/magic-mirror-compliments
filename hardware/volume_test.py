#!/usr/bin/env python3
"""Record speech and adjust a continuously streamed loop from the terminal."""
import argparse
import audioop
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import tempfile
import termios
import time
import tty

SINK = "alsa_output.platform-soc_sound.stereo-fallback"
SOURCE = "mirror_microphone"
BASE = Path.home() / "mirror-hardware"


def command(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT)


def sink_state():
    for block in command("pactl", "list", "sinks").split("Sink #"):
        if re.search(r"^\s*Name:\s*" + re.escape(SINK) + r"\s*$", block, re.M):
            line = re.search(r"^\s*Volume:(.+)$", block, re.M)
            levels = re.findall(r":\s*(\d+)\s*/", line.group(1)) if line else []
            mute = re.search(r"^\s*Mute:\s*(yes|no)", block, re.M)
            if levels and mute:
                return levels, "1" if mute.group(1) == "yes" else "0"
    raise RuntimeError("Spegelns ljudutgang hittades inte.")


def main():
    parser = argparse.ArgumentParser(description="Spela in och testa spegelns ljudvolym.")
    parser.add_argument("--seconds", type=int, default=5)
    parser.add_argument("--file", type=Path, help="Anvand befintlig inspelning")
    parser.add_argument("--max-volume", type=int, default=60, help="Testtak, standard 60; hogst 100")
    parser.add_argument("--check", action="store_true", help="Kontrollera utan att spela ljud")
    args = parser.parse_args()
    if not 1 <= args.seconds <= 30 or not 5 <= args.max_volume <= 100:
        parser.error("seconds: 1-30; max-volume: 5-100")
    os.environ["LC_ALL"] = "C"
    os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/" + str(os.getuid()))
    for tool in ("pactl", "paplay", "arecord", "sox"):
        if not shutil.which(tool):
            raise RuntimeError("Verktyget saknas: " + tool)
    levels, mute = sink_state()
    sources = command("pactl", "list", "short", "sources")
    if not any(line.split()[1] == SOURCE for line in sources.splitlines() if len(line.split()) > 1):
        raise RuntimeError("Monomikrofonen hittades inte.")
    if args.check:
        print("OK: ljudutgang, monomikrofon och verktyg. Inget ljud spelades.")
        return
    if not sys.stdin.isatty():
        raise RuntimeError("Kor i en interaktiv terminal, via SSH med -t om det behovs.")
    BASE.mkdir(exist_ok=True)
    recording = args.file.expanduser().resolve() if args.file else BASE / ("volume-" + time.strftime("%Y%m%d-%H%M%S") + ".wav")
    if not args.file:
        input(f"Tryck Enter och prata sedan i {args.seconds} sekunder: ")
        subprocess.run(["arecord", "-D", "pulse", "-r", "48000", "-f", "S32_LE", "-c", "1", "-d", str(args.seconds), str(recording)], check=True)
    if not recording.is_file():
        raise RuntimeError("Ljudfilen saknas: " + str(recording))
    print("Inspelning:", recording)
    print("+ / = : hoj 2 steg   - : sank 2 steg   mellanslag: tyst/ljud   q: avsluta")
    print(f"Start 5%, tak {args.max_volume}%. Procent ar signalniva, INTE watt eller en saker effektgrans.")
    print("Sank direkt om ljudet blir skrapigt eller forvrangt.")
    with tempfile.TemporaryDirectory(prefix="mirror-volume-") as folder:
        raw = Path(folder) / "loop.raw"
        subprocess.run(["sox", str(recording), "-t", "raw", "-e", "signed-integer", "-b", "16", "-L", "-r", "48000", "-c", "2", str(raw), "highpass", "80", "gain", "-n", "-3", "fade", "t", "0.02", "0", "0.02", "pad", "0", "0.3"], check=True)
        data = raw.read_bytes()
        if not data or len(data) % 4:
            raise RuntimeError("Tom eller ogiltig ljudfil.")
        player = None
        terminal = termios.tcgetattr(sys.stdin.fileno())
        volume, quiet = 5, False
        position = 0
        pending = b""
        try:
            # Explicit per-stream unity volume avoids restoring an old app volume.
            player = subprocess.Popen(["paplay", "--raw", "--format=s16le", "--rate=48000", "--channels=2", "--latency-msec=60", "--volume=65536", "--client-name=MirrorVolumeTest", "--stream-name=MirrorVolumeTest", "--device=" + SINK], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            os.set_blocking(player.stdin.fileno(), False)
            subprocess.run(["pactl", "set-sink-volume", SINK, "100%"], check=True)
            subprocess.run(["pactl", "set-sink-mute", SINK, "0"], check=True)
            tty.setcbreak(sys.stdin.fileno())
            print("\rNiva: 5%   ", end="", flush=True)
            while True:
                if player.poll() is not None:
                    raise RuntimeError("Uppspelningen avbrots: " + player.stderr.read().decode(errors="replace"))
                readable, writable, _ = select.select([sys.stdin], [player.stdin], [], 0.1)
                if readable:
                    keys = os.read(sys.stdin.fileno(), 32)
                    if not keys or b"q" in keys.lower():
                        break
                    for key in keys:
                        if key in (ord("+"), ord("=")):
                            volume = min(args.max_volume, volume + 2)
                        elif key == ord("-"):
                            volume = max(0, volume - 2)
                        elif key == ord(" "):
                            quiet = not quiet
                    pending = b""
                    print(f"\rNiva: {volume}% {'TYST' if quiet else '    '} (tak {args.max_volume}%)   ", end="", flush=True)
                if writable:
                    if not pending:
                        block = data[position:position + 3840]
                        position = (position + len(block)) % len(data)
                        pending = audioop.mul(block, 2, 0 if quiet else volume / 100)
                    try:
                        sent = os.write(player.stdin.fileno(), pending)
                        pending = pending[sent:]
                    except BlockingIOError:
                        pass
        finally:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, terminal)
            if player is not None:
                if player.poll() is None:
                    player.terminate()
                    try:
                        player.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        player.kill()
                        player.wait()
                player.stdin.close()
                player.stderr.close()
            restored = subprocess.run(["pactl", "set-sink-volume", SINK, *levels]).returncode == 0
            restored = subprocess.run(["pactl", "set-sink-mute", SINK, mute]).returncode == 0 and restored
            print("\nAvslutat. Tidigare systemvolym aterstalld." if restored else "\nKunde inte aterstalla systemvolymen. Kontrollera volymen manuellt.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nAvbrutet.")
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        print("Fel:", error, file=sys.stderr)
        sys.exit(1)
