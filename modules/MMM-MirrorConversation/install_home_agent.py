"""Run once inside the existing HA SSH add-on to update its running bridge.

No credentials are printed or transferred. The process keeps its existing
environment, source location and startup configuration. A backup is retained.
"""
import datetime
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import urllib.request


def install():
    candidates = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():continue
        try:
            argv = [part.decode() for part in (proc/'cmdline').read_bytes().split(b'\0') if part]
            if not argv or 'python' not in Path(argv[0]).name:continue
            cwd = (proc/'cwd').resolve()
            for arg in argv[1:]:
                if not arg.endswith('.py'):continue
                source = Path(arg) if Path(arg).is_absolute() else cwd/arg
                if source.is_file() and 'mirror-home-agent.lock' in source.read_text():
                    candidates.append((proc, argv, cwd, source))
        except (OSError, ValueError, UnicodeError):continue
    if len(candidates) != 1:
        raise RuntimeError('Could not identify one running mirror bridge. Open the terminal in the same SSH add-on where the bridge runs; nothing changed.')
    proc, argv, cwd, source = candidates[0]
    environment = dict(part.decode().split('=',1) for part in (proc/'environ').read_bytes().split(b'\0') if b'=' in part)
    if not environment.get('SUPERVISOR_TOKEN'):
        raise RuntimeError('The existing bridge has no Supervisor environment; nothing changed.')
    with urllib.request.urlopen('http://raspberrypi.local:8080/MMM-MirrorConversation/home/agent-source', timeout=15) as response:
        updated = response.read(200001)
    if len(updated)>200000 or b'full_home_assistant_v1' not in updated:
        raise RuntimeError('Unexpected bridge source; nothing changed.')
    compile(updated, str(source), 'exec')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = source.with_name(source.name+'.backup-'+stamp)
    backup.write_bytes(source.read_bytes());backup.chmod(0o600)
    temporary = source.with_name(source.name+'.update')
    temporary.write_bytes(updated);temporary.chmod(0o600)
    os.replace(temporary, source)
    pid = int(proc.name)
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        try:os.kill(pid, 0)
        except ProcessLookupError:break
        try:
            if (proc/'stat').read_text().split(') ',1)[1].split()[0]=='Z':break
        except (OSError,IndexError):pass
        time.sleep(.1)
    else:
        os.replace(backup, source)
        raise RuntimeError('Old bridge did not stop. Source restored; no second bridge started.')
    log_path = source.with_name('mirror-home-agent.log')
    descriptor = os.open(log_path, os.O_WRONLY|os.O_CREAT|os.O_APPEND, 0o600)
    with os.fdopen(descriptor,'ab') as output:
        child = subprocess.Popen(argv, cwd=cwd, env=environment, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=output, stderr=output)
    time.sleep(2)
    if child.poll() is not None:
        # Another existing supervisor may have restarted the same bridge first.
        print('Source updated. Check the mirror bridge status; another process may own the bridge lock.')
    else:
        print('Home Assistant bridge updated and running. Credentials stayed inside HA. Backup:', backup)


if __name__ == '__main__':
    try:install()
    except Exception as error:
        # Fixed errors only: never print environment, credentials or HTTP bodies.
        print('Update could not finish:', str(error) if isinstance(error, RuntimeError) else type(error).__name__)
        sys.exit(1)
