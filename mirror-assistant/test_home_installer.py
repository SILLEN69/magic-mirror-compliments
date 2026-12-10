"""Exercise backup, replace, stop and restart on a disposable local process."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'modules/MMM-MirrorConversation'))
sys.path.append('/home/pi/MagicMirror/modules/MMM-MirrorConversation')
from install_home_agent import install


class Installer(unittest.TestCase):
    def test_existing_path_environment_and_backup_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'disposable_bridge.py'
            marker=Path(directory)/'started'
            original=b'# mirror-home-agent.lock\nimport time\nwhile True: time.sleep(1)\n'
            source.write_bytes(original)
            environment={**os.environ,'SUPERVISOR_TOKEN':'unit-test-only','MIRROR_INSTALL_TEST_MARKER':str(marker)}
            old=subprocess.Popen([sys.executable,str(source)],env=environment,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            created=[]
            real_popen=subprocess.Popen
            replacement=b'''# mirror-home-agent.lock full_home_assistant_v1
import os,time
from pathlib import Path
assert os.environ['SUPERVISOR_TOKEN']=='unit-test-only'
Path(os.environ['MIRROR_INSTALL_TEST_MARKER']).write_text('restarted')
while True:time.sleep(1)
'''
            def start(*args,**kwargs):
                child=real_popen(*args,**kwargs);created.append(child);return child
            try:
                time.sleep(.1)
                with patch('install_home_agent.urllib.request.urlopen',return_value=io.BytesIO(replacement)),patch('install_home_agent.subprocess.Popen',side_effect=start):
                    install()
                self.assertEqual(source.read_bytes(),replacement)
                self.assertEqual(next(Path(directory).glob('*.backup-*')).read_bytes(),original)
                self.assertEqual(marker.read_text(),'restarted')
                self.assertEqual(source.stat().st_mode & 0o777,0o600)
                self.assertEqual(len(created),1)
            finally:
                for child in [old,*created]:
                    if child.poll() is None:child.terminate()
                    child.wait(timeout=5)


if __name__=='__main__':unittest.main()
