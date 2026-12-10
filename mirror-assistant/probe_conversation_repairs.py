"""Synthetic speech through the real idle mirror. Restores mic routing on exit.

No home devices are changed, no real user audio is recorded. This verifies the
software path and PulseAudio output, not physical microphone/speaker acceptance.
"""
import audioop
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
import websocket

os.environ['XDG_RUNTIME_DIR']='/run/user/1000'
ROOT=Path('/home/pi/mirror-assistant/backups/conversation-repairs-20261104-202048')

def control(action):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(3);client.connect('/run/user/1000/mirror-assistant-control.sock')
        client.sendall(json.dumps({'action':action}).encode());return json.loads(client.recv(10000))

def command(*args):return subprocess.check_output(args,text=True).strip()

def rows(query,args=()):
    with sqlite3.connect('file:/home/pi/.local/share/mirror-assistant/state.sqlite3?mode=ro',uri=True) as db:return db.execute(query,args).fetchall()

def main():
    deadline=time.monotonic()+45
    while True:
        try:
            status=control('status')
            assert not status.get('active'),'Real conversation active; do not test'
            if status.get('health',{}).get('wake_ready'):break
        except OSError:
            if time.monotonic()>deadline:raise
        if time.monotonic()>deadline:raise RuntimeError('Voice daemon not ready')
        time.sleep(.25)
    profile=tempfile.TemporaryDirectory(prefix='mirror-repairs-browser-')
    browser=subprocess.Popen(['/usr/bin/chromium-browser','--headless','--no-sandbox','--disable-dev-shm-usage','--window-size=1080,1920','--remote-debugging-address=127.0.0.1','--remote-debugging-port=9233','--user-data-dir='+profile.name,'http://raspberrypi.local:8080'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    import atexit
    atexit.register(profile.cleanup)
    def stop_browser():
        if browser.poll() is None:
            browser.terminate()
            try:browser.wait(timeout=10)
            except subprocess.TimeoutExpired:browser.kill();browser.wait(timeout=5)
    atexit.register(stop_browser)
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        try:
            targets=json.load(urllib.request.urlopen('http://127.0.0.1:9233/json/list'))
            target=next(t for t in targets if t.get('type')=='page' and 'raspberrypi.local' in t.get('url',''))
            break
        except (OSError,StopIteration):time.sleep(.2)
    else:raise RuntimeError('Test frontend did not start')
    ws=websocket.create_connection(target['webSocketDebuggerUrl'],timeout=5,suppress_origin=True)
    sequence=0
    def js(expression):
        nonlocal sequence
        sequence+=1;ws.send(json.dumps({'id':sequence,'method':'Runtime.evaluate','params':{'expression':expression,'returnByValue':True,'awaitPromise':True}}))
        while True:
            event=json.loads(ws.recv())
            if event.get('id')==sequence:
                if event.get('result',{}).get('exceptionDetails'):raise RuntimeError('Native UI evaluation failed')
                return event['result']['result'].get('value')
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        try:
            if js("typeof MM !== 'undefined' && MM.getModules().some(m=>m.name==='MMM-SiriWaveLine' && m.conversation)"):break
        except (KeyError,RuntimeError):pass
        time.sleep(.2)
    else:raise RuntimeError('Mirror frontend did not initialize')
    sources={line.split()[0]:line.split()[1] for line in command('pactl','list','short','sources').splitlines()}
    captures=[]
    for block in command('pactl','list','source-outputs').split('Source Output #'):
        if 'application.name = "parec"' not in block:continue
        source=re.search(r'^\s*Source:\s*(\d+)',block,re.M)
        name=sources.get(source.group(1)) if source else None
        if name in ('mirror_voice_mic','mirror_microphone'):captures.append((block.splitlines()[0].strip(),name))
    assert len(captures)==2,'Expected daemon raw and echo-cancelled mic captures'
    request='Enable spoken progress updates in your assistant settings. Then explain in Swedish how rainbows form. Give a clear explanation in about twelve sentences. Speak the entire answer aloud.'
    clip=ROOT/'synthetic-request.wav'
    subprocess.run(['ffmpeg','-nostdin','-loglevel','error','-y','-f','lavfi','-i','flite=text='+request+':voice=slt','-af','volume=0.2,apad=pad_dur=2','-ar','24000','-ac','1',str(clip)],check=True)
    module=command('pactl','load-module','module-null-sink','sink_name=mirror_repairs_test_input')
    began=time.time();player=monitor=None;woke=False
    report={'mode':'Synthetic speech through production GPT Live and Sol; real MagicMirror web frontend in headless Chromium and PulseAudio output', 'max_text_chars':0,'max_scroll_top':0,'audible_monitor_peak':0,'tail_followed':True,'closed_naturally':False}
    last=None
    try:
        # The health check compares raw and AEC signals. Feed both consistently;
        # otherwise the real speaker in the room triggers a false AEC failure
        # while the synthetic input intentionally contains digital silence.
        for capture,original in captures:command('pactl','move-source-output',capture,'mirror_repairs_test_input.monitor')
        monitor=subprocess.Popen(['parec','--device=mirror_voice_speaker.monitor','--raw','--format=s16le','--rate=24000','--channels=1'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        os.set_blocking(monitor.stdout.fileno(),False)
        control('wake');woke=True
        deadline=time.monotonic()+35
        while time.monotonic()<deadline:
            status=control('status')
            if status.get('active') and status.get('state') not in ('idle','connecting'):break
            time.sleep(.2)
        else:raise RuntimeError('Production voice did not connect')
        print('Production voice connected; injecting synthetic request.',flush=True)
        player=subprocess.Popen(['paplay','--device=mirror_repairs_test_input',str(clip)])
        deadline=time.monotonic()+360;spoken=False;last_print=0
        while time.monotonic()<deadline:
            status=control('status')
            snapshot=js("(async()=>{await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));const c=MM.getModules().find(m=>m.name==='MMM-SiriWaveLine').conversation,b=c.assistant.body;return {state:c.state,active:c.active,user:c.userText,assistant:c.assistantText,length:c.assistantText?.length||0,top:b.scrollTop,height:b.clientHeight,total:b.scrollHeight,pendingFrame:Boolean(c.answerFrame),clamp:getComputedStyle(b).webkitLineClamp}})()")
            try:
                raw=os.read(monitor.stdout.fileno(),200000)
                raw=raw[:len(raw)//2*2]
                if raw:report['audible_monitor_peak']=max(report['audible_monitor_peak'],audioop.rms(raw,2))
            except BlockingIOError:pass
            report['max_text_chars']=max(report['max_text_chars'],snapshot['length'])
            report['max_scroll_top']=max(report['max_scroll_top'],snapshot['top'])
            if snapshot['total']>snapshot['height']+5 and snapshot['height']>0:
                if not snapshot['pendingFrame']:report['tail_followed'] &= snapshot['total']-snapshot['height']-snapshot['top']<5
                report['line_clamp']=snapshot['clamp']
            if snapshot['length']>100:spoken=True
            if time.monotonic()-last_print>12:
                print(json.dumps({k:snapshot[k] for k in ('state','length','top','height','total')}),flush=True);last_print=time.monotonic()
            if spoken and not status.get('active'):
                report['closed_naturally']=True;break
            if not spoken and not status.get('active') and time.time()-began>25:
                raise RuntimeError('Production session ended before any answer; inspect local voice usage')
            if status.get('state')=='error':raise RuntimeError('Production voice reported an error')
            last=snapshot
            time.sleep(.2)
        report['delegations']=[{'id':r[0],'status':r[1]} for r in rows('SELECT id,status FROM delegations WHERE created>=?',(began,))]
        report['tool_results']=[{'id':r[0],'status':r[1],'result':json.loads(r[2])} for r in rows('SELECT id,status,result FROM tool_results WHERE id IN (SELECT id||\':0\' FROM delegations WHERE created>=?)',(began,))]
        report['api_models']=[r[0] for r in rows("SELECT DISTINCT model FROM usage WHERE kind='api_request' AND created>=?",(began,))]
        report['last_user']=last.get('user','') if last else ''
        report['passed']=report['max_scroll_top']>0 and report['tail_followed'] and report['audible_monitor_peak']>65 and report['closed_naturally'] and report['api_models']==['gpt-6.1-sol'] and any(t['result'].get('spoken_progress') is True for t in report['tool_results'])
        ROOT.joinpath('production-voice-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
        print(json.dumps(report,ensure_ascii=False),flush=True)
        assert report['passed'],'Production acceptance check failed; inspect report'
    finally:
        if player and player.poll() is None:player.terminate();player.wait(timeout=5)
        try:
            if woke and control('status').get('active'):control('stop')
        except OSError:pass
        if monitor:monitor.terminate();monitor.wait(timeout=5)
        for capture,original in captures:
            subprocess.run(['pactl','move-source-output',capture,original],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        subprocess.run(['pactl','unload-module',module],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        ws.close();clip.unlink(missing_ok=True)
        browser.terminate();browser.wait(timeout=10)
        print('Original microphone routing restored.',flush=True)

if __name__=='__main__':main()
