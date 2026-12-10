"""Deterministic lifecycle and billing-boundary regression checks; no live devices."""
import concurrent.futures
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from unittest.mock import Mock
from types import SimpleNamespace
from datetime import datetime, timezone as utc_timezone

from assistant_runtime import Runtime,SCHEMAS,explicit_build_request
from codex_rpc import run as rpc
from codex_worker import Worker, validate_arguments
import assistant
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'modules/MMM-MirrorConversation'))
sys.path.append('/home/pi/MagicMirror/modules/MMM-MirrorConversation')


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = Runtime(self.temp.name)
        context=patch.object(self.runtime,'home_context',return_value={'available':True,'rooms':{}})
        context.start();self.addCleanup(context.stop)

    def tearDown(self):
        self.temp.cleanup()

    def test_client_delegation_has_no_paid_text_model(self):
        with patch.object(assistant, "RUNTIME", self.runtime):
            config = assistant.session_start()["session"]
        self.assertEqual(config["delegation"], {"type": "client"})
        self.assertNotIn("responses", json.dumps(config))
        self.assertFalse(self.runtime.settings["api_text_fallback"])

    def test_recent_context_is_local_without_using_the_key(self):
        with patch("assistant_runtime.request_json", side_effect=AssertionError("No network call needed")):
            self.runtime.summarize("secret-test-value", [{"role": "user", "text": "Remember the longer conversation topic"}], 0)
        self.assertIn("conversation topic", self.runtime.get("recent")["text"])
        self.assertNotIn("secret-test-value", self.runtime.get("recent")["text"])
        with self.runtime.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delegations").fetchone()[0], 0)

    def test_offline_codex_has_no_fallback_or_queued_action(self):
        result = self.runtime.codex_delegate([{"role": "user", "text": "Turn off all lights"}], "offline")
        self.assertEqual(result["status"], "blocked")
        with self.runtime.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delegations").fetchone()[0], 0)

    def test_durable_duplicate_timer_is_not_repeated(self):
        args = {"action": "timer_set", "seconds": 60, "text": "Tea"}
        first = self.runtime.dispatch("everyday", args, "same-action")
        second = Runtime(self.temp.name).dispatch("everyday", args, "same-action")
        self.assertEqual(first, second)
        self.assertEqual(len(self.runtime.everyday("timer_list")["timers"]), 1)
        self.assertEqual(self.runtime.dispatch("everyday", {**args, "seconds": 90}, "same-action")["status"], "failed")

    def test_unknown_action_after_crash_is_not_repeated(self):
        self.runtime.queue_codex("assistant", {"turns": []}, "lost")
        rpc(self.runtime, {"op": "claim", "owner": "old"})
        with self.runtime.db() as db:
            db.execute("UPDATE delegations SET updated=? WHERE id='lost'", (time.time() - 181,))
        self.assertIsNone(rpc(self.runtime, {"op": "claim", "owner": "new"})["job"])
        with self.runtime.db() as db:
            self.assertEqual(db.execute("SELECT status,payload FROM delegations WHERE id='lost'").fetchone(), ("interrupted", "{}"))

    def test_unclaimed_result_cannot_update_memory(self):
        result = rpc(self.runtime, {"op": "finish", "owner": "nobody", "id": "absent", "result": {"status": "success", "text": "Wrong"}})
        self.assertEqual(result["status"], "ignored")
        self.assertFalse(self.runtime.get("recent"))

    def test_forget_prevents_old_summary_resurrection(self):
        self.runtime.queue_codex("summary", {"epoch": 0}, "memory")
        rpc(self.runtime, {"op": "claim", "owner": "test"})
        self.runtime.everyday("forget")
        rpc(self.runtime, {"op": "finish", "owner": "test", "id": "memory", "result": {"status": "success", "text": "Old conversation"}})
        self.assertFalse(self.runtime.get("recent"))

    def test_timer_survives_runtime_restart_and_clear_screen(self):
        self.runtime.everyday("timer_set", seconds=20, text="Tea")
        self.runtime.everyday("clear_screen")
        self.assertEqual(self.runtime.scenes(), [])
        self.assertEqual(len(Runtime(self.temp.name).everyday("timer_list")["timers"]), 1)

    def test_exact_goodbyes_only(self):
        for text in ("Stop!", "stopp", "hej då", "okej hej då", "stäng av rösten", "shut down voice"):
            self.assertTrue(assistant.is_goodbye(text), text)
        for text in ('How do you say goodbye?', 'stop music', 'stop building', 'say "goodbye"', 'stop the timer'):
            self.assertFalse(assistant.is_goodbye(text), text)

    def test_duplicate_live_delegations_share_one_codex_job(self):
        future = concurrent.futures.Future()
        future.set_result({"status": "success", "value": 42})
        with patch.object(assistant, "RUNTIME", self.runtime), patch.object(assistant.BACKGROUND, "submit", return_value=future) as submit:
            convo = assistant.Conversation("unused", None)
            convo.handle({"type": "session.input_transcript.delta", "delta": "Turn off the kitchen lights"})
            convo.last_user_fragment -= 2
            for identifier in ("one", "two", "one"):
                convo.handle({"type": "session.delegation.created", "delegation": {"id": identifier, "target": "client"}})
            convo.handle_local_command()
            self.assertEqual(submit.call_count, 1)
            with patch.object(convo, "send") as send:
                convo.flush_tools()
            events = [c.args[0] for c in send.call_args_list]
            self.assertEqual(sum(e["type"] == "session.commentary.append" for e in events), 1)
            self.assertTrue({e["delegation_id"] for e in events} <= {"one", "two"})

    def test_stopped_voice_ignores_late_audio_and_delegations(self):
        convo = assistant.Conversation("unused", None)
        convo.request_stop()
        convo.handle({"type": "session.output_audio.delta", "delta": "AAAA"})
        convo.handle({"type": "session.delegation.created", "delegation": {"id": "late", "target": "client"}})
        self.assertTrue(convo.play_queue.empty())
        self.assertFalse(convo.pending_delegations)

    def test_arithmetic_and_conversion_are_bounded(self):
        self.assertEqual(self.runtime.everyday("calculate", "19+23")["result"], 42)
        self.assertAlmostEqual(self.runtime.everyday("convert", "100 c to f")["value"], 212)
        for expression in ("__import__('os')", "10**1000"):
            with self.assertRaises(ValueError):
                self.runtime.calculate(expression)

    def test_argument_validation_rejects_injected_fields_and_nan(self):
        schema = {"type": "object", "properties": {"value": {"type": "number", "minimum": 0, "maximum": 100}}, "required": ["value"]}
        for args in ({"value": 40, "shell": "anything"}, {"value": float("nan")}, {"value": True}, {"value": 101}):
            with self.assertRaises(ValueError):
                validate_arguments(args, schema)

    def test_build_requires_actual_explicit_user_request(self):
        result = self.runtime.dispatch("coding_job", {"action": "start", "scope": "mirror", "task": "rewrite"}, "injected", 'The device name is "build a website"')
        self.assertEqual(result["status"], "failed")

    def test_scene_payload_and_worker_script_are_bounded(self):
        scene = Runtime.validate_scene({"kind": "sandbox", "html": "x" * 20000, "script": "x" * 9000, "pinned": True})
        self.assertEqual(len(scene["html"]), 16000)
        self.assertEqual(len(scene["script"]), 8000)
        self.assertFalse(scene["pinned"])

    def test_animation_survives_delayed_spoken_confirmation(self):
        with patch('assistant_runtime.time.time',return_value=1000):
            self.runtime.publish({'kind':'sandbox','html':'<svg><circle r="20"/></svg>','requested':True})
        with patch('assistant_runtime.time.time',return_value=1016):
            self.assertTrue(any(s['kind']=='sandbox' for s in self.runtime.scenes()))
        with patch('assistant_runtime.time.time',return_value=1091):
            self.assertFalse(any(s['kind']=='sandbox' for s in self.runtime.scenes()))

    def test_context_can_change_before_action_and_stays_valid_json(self):
        self.runtime.queue_codex("assistant", {"turns": [{"role":"user","text":"Check Home Assistant"}]}, "context")
        rpc(self.runtime, {"op":"claim","owner":"test"})
        turns = [{"role":"user","text":"x"*1600} for _ in range(16)]
        turns[-1]["text"] = "Which Sonos rooms are available?"
        self.runtime.refresh_codex_context(["context"], turns)
        payload = rpc(self.runtime, {"op":"context","id":"context","owner":"test"})["payload"]
        self.assertEqual(payload["turns"][-1]["text"], "Which Sonos rooms are available?")
        self.assertLessEqual(sum(len(t["text"]) for t in payload["turns"]),9000)

    def test_queued_build_cancel_and_explicit_resume(self):
        job = self.runtime.coding_job("start","website","Build a website")["job_id"]
        self.runtime.coding_job("cancel",job_id=job)
        self.assertEqual(self.runtime.coding_job("status",job_id=job)["jobs"][0]["state"],"cancelled")
        self.assertIsNone(rpc(self.runtime,{"op":"build_claim","owner":"test"})["job"])

    def test_codex_discards_stale_decision_before_home_mutation(self):
        original = {"turns":[{"role":"user","text":"Turn off the lights"}]}
        latest = {"turns":[{"role":"user","text":"Actually just list the Sonos rooms; change nothing"}]}
        fake = SimpleNamespace(owner="test", infer=Mock(side_effect=[
            ({"kind":"tool","tool":"home_control","text":"","arguments_json":'{"action":"lights","operation":"off","target":"all"}'}, {}),
            ({"kind":"final","tool":"","text":"Bibliotek, Vardagsrum","arguments_json":"{}"}, {})]),
            rpc=Mock(return_value={"payload":latest}),progress=Mock(),choose_route=Mock(return_value=({"model":"gpt-6.1-sol","reasoning":"medium","category":"reasoning"},{})))
        result, usage = Worker.process(fake,{"id":"test","kind":"assistant","payload":original,"tools":[]})
        self.assertEqual(result["text"],"Bibliotek, Vardagsrum")
        self.assertEqual(usage["requests"],2)
        self.assertFalse(any(c.args[0].get("name")=="home_control" for c in fake.rpc.call_args_list))

    def test_separate_turns_do_not_reuse_running_delegations(self):
        future = concurrent.futures.Future()
        with patch.object(assistant,"RUNTIME",self.runtime),patch.object(assistant.BACKGROUND,"submit",return_value=future) as submit:
            convo=assistant.Conversation("unused",None)
            for identifier,text in (("first","Check Home Assistant"),("second","Which Sonos rooms are available?")):
                convo.handle({"type":"session.input_transcript.delta","delta":text})
                convo.last_user_fragment-=2
                convo.handle({"type":"session.delegation.created","delegation":{"id":identifier,"target":"client"}})
                convo.handle_local_command()
            self.assertEqual(submit.call_count,2)
            self.assertEqual(len(convo.submitted_jobs),2)

    def test_delayed_fragments_with_contiguous_audio_remain_one_turn(self):
        with patch.object(assistant,'RUNTIME',self.runtime):
            convo=assistant.Conversation('unused',None)
            convo.handle({'type':'session.input_transcript.delta','delta':'Kan du kolla','start_ms':0,'end_ms':500})
            convo.last_user_fragment-=5
            convo.handle({'type':'session.input_transcript.delta','delta':' hur det fungerar','start_ms':510,'end_ms':1000})
            self.assertEqual(convo.user_turn,1)
            self.assertEqual(convo.latest_user,'Kan du kolla hur det fungerar')

    def test_question_after_reply_is_new_turn_even_without_two_second_gap(self):
        convo=assistant.Conversation('unused',None)
        convo.handle({'type':'session.input_transcript.delta','delta':'Tänd lamporna','start_ms':0,'end_ms':500})
        convo.fast_turn=convo.user_turn
        convo.handle({'type':'session.output_transcript.delta','delta':'Vilket rum?','start_ms':500,'end_ms':1000})
        convo.handle({'type':'session.input_transcript.delta','delta':'I hallen','start_ms':1100,'end_ms':1500})
        self.assertEqual(convo.user_turn,2)
        self.assertNotEqual(convo.fast_turn,convo.user_turn)
        self.assertEqual(convo.latest_user,'I hallen')

    def test_old_running_control_expires_without_action_and_keeps_actual_usage(self):
        self.runtime.queue_codex("assistant",{"turns":[]},"old-control")
        rpc(self.runtime,{"op":"claim","owner":"test"})
        with self.runtime.db() as db:
            db.execute("UPDATE delegations SET created=? WHERE id='old-control'",(time.time()-901,))
        self.assertEqual(rpc(self.runtime,{"op":"context","id":"old-control","owner":"test"})["status"],"expired")
        rpc(self.runtime,{"op":"finish","id":"old-control","owner":"test","result":{"status":"blocked"},"usage":{"requests":1,"input_tokens":42}})
        with self.runtime.db() as db:
            usage=db.execute("SELECT data FROM usage WHERE id='old-control'").fetchone()
            self.assertEqual(json.loads(usage[0])["input_tokens"],42)

    def test_city_timezone_handles_different_dst_change_dates(self):
        class FixedDatetime(datetime):
            @classmethod
            def now(cls,tz=None):
                return cls(2026,10,25,12,0,tzinfo=utc_timezone.utc).astimezone(tz)
        with patch('assistant_runtime.datetime',FixedDatetime):
            sf=self.runtime.everyday('time',timezone='America/Los_Angeles')
            stockholm=self.runtime.everyday('time')
        self.assertEqual(sf['time'],'2026-10-25T05:00:00-07:00')
        self.assertEqual(stockholm['time'],'2026-10-25T13:00:00+01:00')
        self.assertEqual(self.runtime.dispatch('everyday',{'action':'time','timezone':'Invalid/Zone'},'bad-zone')['status'],'failed')

    def test_native_worker_uses_local_state_without_ssh(self):
        root=Path(self.temp.name)/'native-worker'
        root.mkdir()
        with patch('codex_worker.ROOT',root):
            worker=Worker(cli='unused-in-this-test',local=True)
        worker.local_runtime=self.runtime
        with patch('codex_worker.subprocess.run',side_effect=AssertionError('SSH must not be used')):
            result=worker.rpc({'op':'status'})
        self.assertEqual(result['backend_model'],'openai-api')
        self.assertTrue(worker.owner.startswith('pi-'))

    def test_read_failure_recovers_with_public_source_instead_of_room_question(self):
        turns={"turns":[{"role":"user","text":"Vad är det för väder utomhus?"}]}
        decisions=[
            {"kind":"tool","tool":"home_control","text":"","arguments_json":'{"action":"weather","operation":"read"}'},
            {"kind":"tool","tool":"weather","text":"","arguments_json":"{}"},
            {"kind":"final","tool":"","text":"Det är sju grader ute.","arguments_json":"{}"}]
        def response(req):
            if req["op"]=="context":return {"payload":turns}
            if req.get("name")=="home_control":return {"status":"failed","error":"Which room or device?"}
            if req.get("name")=="weather":return {"status":"success","temperature_c":7,"source":"https://open-meteo.com/"}
            return {"status":"success"}
        fake=SimpleNamespace(owner="test",infer=Mock(side_effect=[(d,{}) for d in decisions]),rpc=Mock(side_effect=response),progress=Mock(),choose_route=Mock(return_value=({"model":"gpt-6.1-sol","reasoning":"medium","category":"information","needs_current_data":True},{})))
        result,usage=Worker.process(fake,{"id":"weather","kind":"assistant","payload":turns,"tools":SCHEMAS})
        self.assertEqual(result["text"],"Det är sju grader ute.")
        self.assertEqual(usage["requests"],3)
        self.assertEqual([c.args[0]["name"] for c in fake.rpc.call_args_list if c.args[0]["op"]=="tool"][:2],["home_control","weather"])

    def test_visualization_requires_real_output_before_completion(self):
        turns={"turns":[{"role":"user","text":"Visualisera hur värdet växer"}]}
        decisions=[{"kind":"final","text":"Jag fixar det","tool":"","arguments_json":"{}"},
                   {"kind":"tool","text":"","tool":"show_scene","arguments_json":'{"kind":"chart","title":"Tillväxt","points":[1,2,4]}'},
                   {"kind":"final","text":"Här är grafen.","tool":"","arguments_json":"{}"}]
        def response(request):
            if request["op"] == "context":
                return {"payload": turns}
            self.assertEqual(request.get("name"), "show_scene")
            return {"status": "success", "displayed": "chart", "verified": True}
        fake=SimpleNamespace(owner="test",infer=Mock(side_effect=[(d,{}) for d in decisions]),rpc=Mock(side_effect=response),progress=Mock(),choose_route=Mock(return_value=({"model":"gpt-6.1-sol","reasoning":"medium","category":"visual"},{})))
        result,usage=Worker.process(fake,{"id":"visual","kind":"assistant","payload":turns,"tools":SCHEMAS})
        self.assertEqual(result["status"],"success")
        self.assertEqual(fake.infer.call_count,3)
        self.assertTrue(any(c.args[0].get("name")=="show_scene" for c in fake.rpc.call_args_list))

    def test_progress_resolves_background_job_without_identifier(self):
        self.runtime.activity('build1',kind='build',title='Skapa en webbplats',phase='Kontrollerar index.html',model='gpt-6.1-sol')
        self.runtime.activity('status-question',title='Hur går det?')
        result=self.runtime.dispatch('tasks',{'action':'status'},'status-question:0','Hur går det?')
        self.assertEqual(result['tasks'][0]['id'],'build1')
        self.assertEqual(result['tasks'][0]['phase'],'Kontrollerar index.html')
        self.assertNotIn('status-question',[t['id'] for t in result['tasks']])
        scene=self.runtime.activity_scenes()[0]
        self.assertFalse(scene['expanded'])

    def test_latest_pair_replaces_previous_turn_without_chat_history(self):
        with patch.object(assistant,'RUNTIME',self.runtime),patch.object(assistant.mirror_bridge,'emit') as emit:
            convo=assistant.Conversation('unused',None)
            convo.handle({'type':'session.input_transcript.delta','delta':'Vad är vädret?'})
            convo.handle({'type':'session.output_transcript.delta','delta':'Sju grader.'})
            convo.last_user_fragment-=3
            convo.handle({'type':'session.input_transcript.delta','delta':'Vad är klockan?'})
            convo.emit_text(force=True)
        event=emit.call_args.args[0]
        self.assertEqual(event['user'],'Vad är klockan?')
        self.assertEqual(event['assistant'],'')

    def test_natural_codex_build_prefix_and_non_build_requests(self):
        self.assertTrue(explicit_build_request('Använd Codex för att bygga en hemsida','website'))
        self.assertTrue(explicit_build_request('Använd Codex för att göra en hemsida','website'))
        self.assertTrue(explicit_build_request('Can you use Codex to build a website','website'))
        self.assertFalse(explicit_build_request('What does build a website mean?','website'))
        self.assertFalse(explicit_build_request('Vad är vädret?','mirror'))

    def test_close_clears_screen_pair_but_leaves_background_job_running(self):
        self.runtime.activity('ongoing',kind='build',phase='Kontrollerar filer')
        with patch.object(assistant,'RUNTIME',self.runtime),patch.object(assistant.mirror_bridge,'emit') as emit:
            convo=assistant.Conversation('unused',None)
            convo.latest_user='Bygg en hemsida'
            convo.latest_assistant='Jag arbetar med det'
            convo.request_stop()
        event=emit.call_args.args[0]
        self.assertEqual((event['user'],event['assistant'],event['active']),('','',False))
        self.assertEqual(self.runtime.tasks()['tasks'][0]['state'],'running')

    def test_partial_weather_forecast_keeps_valid_current_conditions(self):
        from public_tools import weather
        current={'current':{'temperature_2m':8,'time':datetime.now(utc_timezone.utc).replace(tzinfo=None).isoformat()},'utc_offset_seconds':0,'current_units':{'temperature_2m':'°C'},'daily':{'time':['2026-10-22'],'temperature_2m_min':[]}}
        with patch.object(self.runtime,'profile',return_value={'location':{'latitude':59,'longitude':18}}),patch('assistant_runtime.request_json',return_value=current):
            result=weather(self.runtime)
        self.assertEqual(result['temperature_c'],8)
        self.assertEqual(result['forecast'],[])
        self.assertNotIn('None',self.runtime.current_scene['text'])

    def test_stale_weather_is_rejected_for_provider_recovery(self):
        from public_tools import weather
        current={'current':{'temperature_2m':8,'time':'2020-01-01T00:00'},'current_units':{'temperature_2m':'°C'}}
        with patch.object(self.runtime,'profile',return_value={'location':{'latitude':59,'longitude':18}}),patch('assistant_runtime.request_json',return_value=current):
            with self.assertRaisesRegex(ValueError,'stale'):weather(self.runtime)

    def test_slow_backend_result_gets_a_fresh_voice_response_window(self):
        with patch.object(assistant,'RUNTIME',self.runtime):
            convo=assistant.Conversation('unused',None)
            convo.ws=Mock()
            now=time.monotonic()
            convo.started_at=now-40
            convo.last_activity=now-25
            result=concurrent.futures.Future()
            result.set_result({'status':'success','text':'Här är svaret','data':{'large_catalog':'x'*5000}})
            convo.tool_tasks['client-test']=result
            convo.flush_tools()
            self.assertFalse(convo.should_close(now+.1))
            self.assertTrue(convo.backend_reply_pending)
            payload=json.loads(convo.ws.send.call_args.args[0])
            self.assertIn('Här är svaret',payload['content'])
            self.assertNotIn('large_catalog',payload['content'])
            self.assertTrue(convo.should_close(now+61))

    def test_microphone_drains_backlog_without_artificial_realtime_delay(self):
        import base64
        convo=assistant.Conversation('unused',None)
        convo.ws=Mock()
        for _ in range(20):convo.mic_queue.put(b'\x01\x00'*480)
        convo.send_microphone();convo.send_microphone()
        self.assertTrue(convo.mic_queue.empty())
        self.assertEqual(convo.sent_bytes,19200)
        self.assertEqual(len(base64.b64decode(json.loads(convo.ws.send.call_args.args[0])['audio'])),9600)

    def test_each_transcript_fragment_updates_screen_immediately(self):
        with patch.object(assistant,'RUNTIME',self.runtime),patch.object(assistant.mirror_bridge,'emit') as emit:
            convo=assistant.Conversation('unused',None)
            convo.handle({'type':'session.input_transcript.delta','delta':'Släck '})
            convo.handle({'type':'session.input_transcript.delta','delta':'lamporna'})
        self.assertEqual(emit.call_args.args[0]['user'],'Släck lamporna')

    def test_ready_cue_is_short_and_has_smooth_silent_edges(self):
        import struct
        cue=assistant.ready_chime()
        self.assertGreater(len(cue)/48000,.4)
        self.assertLess(len(cue)/48000,.9)
        self.assertLessEqual(max(abs(v) for v in struct.unpack('<'+'h'*(len(cue)//2),cue)),4096)
        self.assertIs(cue,assistant.ready_chime())
        self.assertEqual(struct.unpack('<h',cue[:2])[0],0)
        self.assertEqual(struct.unpack('<h',cue[-2:])[0],0)

    def test_quick_requests_are_narrow_and_explicit(self):
        from quick_tools import intent,result_text
        name,args=intent('Stäng av lamporna i biblioteket')
        self.assertEqual((name,args['state'],args['room']),('set_lights','off','biblioteket'))
        self.assertEqual(intent('Kan du sätta på lampan i hallen?'),('set_lights',{'state':'on','room':'hallen'}))
        self.assertEqual(intent('Tänd i biblioteket')[0],'set_lights')
        self.assertEqual(intent('Men jag vill inte kolla. Vänta, kan du släcka lampan','Hall')[1]['room'],'Hall')
        self.assertEqual(intent('Dra ner rullgardinerna')[1]['target'],'bada')
        self.assertEqual(intent('Dra ner rullgardinerna')[1]['operation'],'down')
        self.assertEqual(intent('Dra ner mina rullgardiner')[1]['operation'],'down')
        self.assertEqual(intent('Ehh, hur ser vädret ut?'),('weather',{}))
        self.assertEqual(intent('Hur ser vädret ut i San Francisco?'),('weather',{'location':'san francisco'}))
        self.assertEqual(intent('Dra upp rullgardinerna')[1]['operation'],'up')
        self.assertEqual(intent('Stäng av rullgardinerna')[1]['operation'],'off')
        self.assertIsNone(intent('Säg "stäng av lamporna i biblioteket"'))
        self.assertIsNone(intent('Stäng inte av lamporna i biblioteket'))
        self.assertIsNone(intent('Stäng av lamporna i biblioteket och tänd i köket'))
        self.assertNotIn('är avstängda',result_text(name,args,{'status':'partial_failure'}))

    def test_room_lights_include_all_members_not_the_similarly_named_lamp(self):
        home=self.fake_home()
        result=home.execute({'action':'lights','operation':'off','target':'biblioteket','target_kind':'room'})
        self.assertEqual(result['count'],3)
        self.assertEqual(result['status'],'success')
        self.assertEqual(set(home.service.call_args.args[2]),{'light.biblioteket','light.fonster','light.schatull'})

    def test_both_blinds_use_only_the_two_verified_switches(self):
        home=self.fake_home()
        from home_agent import BLINDS
        result=home.execute({'action':'blinds','operation':'down','target':'bada'})
        self.assertEqual(result['status'],'success')
        self.assertEqual(home.service.call_args.args[:2],('switch','turn_on'))
        self.assertEqual(set(home.service.call_args.args[2]),set(BLINDS))

    def test_blinds_up_and_literal_off_both_turn_off(self):
        home=self.fake_home()
        for operation in ('up','off'):
            result=home.execute({'action':'blinds','operation':operation,'target':'bada'})
            self.assertEqual(result['status'],'success')
            self.assertEqual(home.service.call_args.args[:2],('switch','turn_off'))

    def test_accepted_light_command_with_unchanged_states_is_not_success(self):
        from quick_tools import result_text
        home=self.fake_home()
        home.service=Mock()
        args={'action':'lights','operation':'off','target':'biblioteket','target_kind':'room'}
        result=home.execute(args)
        self.assertEqual(result['status'],'partial_failure')
        self.assertEqual(len(result['unconfirmed']),3)
        self.assertNotIn('är avstängda',result_text('home_control',args,result))

    def test_quick_home_command_does_not_queue_codex_or_execute_twice(self):
        future=concurrent.futures.Future();future.set_result({'status':'success','text':'Bekräftat'})
        with patch.object(assistant,'RUNTIME',self.runtime),patch.object(self.runtime,'home_context',return_value={'available':True,'rooms':{'Bibliotek':{'lights':3}}}),patch.object(assistant.FAST_TOOLS,'submit',return_value=future) as fast,patch.object(assistant.BACKGROUND,'submit') as slow:
            convo=assistant.Conversation('unused',None)
            convo.send=Mock()
            convo.handle({'type':'session.input_transcript.delta','delta':'Stäng av lamporna i biblioteket'})
            convo.last_user_fragment-=1.4
            convo.pending_delegations.add('quick-request')
            convo.handle_local_command();convo.handle_local_command()
        self.assertEqual(fast.call_count,1)
        slow.assert_not_called()

    def test_silent_output_does_not_keep_voice_awake_or_finish_backend_wait(self):
        import base64
        convo=assistant.Conversation('unused',None)
        convo.last_activity=123
        convo.backend_reply_pending=True
        convo.handle({'type':'session.output_audio.delta','delta':base64.b64encode(b'\0'*960).decode()})
        self.assertEqual(convo.last_activity,123)
        self.assertTrue(convo.backend_reply_pending)

    def test_startup_sound_and_visual_start_before_failed_network(self):
        order=[]
        audio=SimpleNamespace(begin=lambda:order.append('audio'),restore=Mock())
        process=Mock();process.poll.return_value=0
        with patch('assistant.mirror_bridge.emit',side_effect=lambda e:order.append(e['type'])),patch('assistant.subprocess.Popen',side_effect=lambda *a,**k:order.append('chime') or process),patch('assistant.websocket.create_connection',side_effect=lambda *a,**k:order.append('network') or (_ for _ in ()).throw(OSError('offline'))):
            convo=assistant.Conversation('unused',audio)
            convo.run()
        self.assertLess(order.index('activation'),order.index('network'))
        self.assertLess(order.index('chime'),order.index('network'))
        self.assertLess(order.index('audio'),order.index('chime'))
        self.assertTrue(convo.audio_initialized)
        self.assertTrue(convo.play_queue.empty())
        self.assertEqual(convo.failure,'offline')

    def test_available_lamp_switch_works_with_unavailable_legacy_light(self):
        home=self.fake_home()
        home.states=[{'entity_id':'light.entre_ute','state':'unavailable','attributes':{}},{'entity_id':'switch.hall','state':'off','attributes':{'friendly_name':'Hall'}}]
        home.areas={s['entity_id']:'Hall' for s in home.states}
        result=home.execute({'action':'lights','operation':'on','target':'hallen','target_kind':'room'})
        self.assertEqual(home.service.call_args.args[:3],('switch','turn_on',['switch.hall']))
        self.assertEqual(result['status'],'partial_failure')
        self.assertEqual(result['observed']['switch.hall']['state'],'on')
        self.assertEqual(result['unconfirmed'],['light.entre_ute'])
        from quick_tools import result_text
        self.assertIn('Tänt för en lampa',result_text('set_lights',{'state':'on'},result))

    def test_lamp_context_includes_switch_and_excludes_blind(self):
        catalog={'status':'success','entities':[{'entity_id':'switch.hall','name':'Hall','area':'Hall','state':'off','role':'light'},{'entity_id':'light.old','name':'Old','area':'Hall','state':'unavailable'},{'entity_id':'switch.rollerblind_bed_closed','name':'Rullgardin 1','state':'off','role':'blind'}],'favorites':['private media data']}
        with patch.object(self.runtime,'home',return_value=catalog):
            result=Runtime.home_context(self.runtime)
        self.assertEqual(result['rooms']['Hall'],{'lights':2,'on':0,'off':1,'unavailable':1})
        self.assertNotIn('favorites',result)
        self.assertEqual(len(result['blinds']),1)

    def test_slow_tool_does_not_block_fast_status_or_duplicate_action(self):
        import threading
        entered=threading.Event();release=threading.Event()
        def slow(*args):
            entered.set();release.wait(3)
            return {'status':'success'}
        with patch.object(self.runtime,'home',side_effect=slow),concurrent.futures.ThreadPoolExecutor(2) as pool:
            running=pool.submit(self.runtime.dispatch,'set_lights',{'room':'Hall','state':'on'},'slow-light')
            self.assertTrue(entered.wait(1))
            started=time.monotonic()
            status=pool.submit(self.runtime.dispatch,'home_status',{},'status-read').result(timeout=1)
            duplicate=self.runtime.dispatch('set_lights',{'room':'Hall','state':'on'},'slow-light')
            release.set()
            self.assertEqual(running.result(timeout=2)['status'],'success')
        self.assertLess(time.monotonic()-started,1)
        self.assertEqual(status['status'],'success')
        self.assertEqual(duplicate['status'],'uncertain')

    def test_unavailable_home_never_queues_or_changes_devices(self):
        from quick_tools import execute
        self.runtime.home_context.return_value={'available':False}
        with patch.object(self.runtime,'dispatch') as dispatch:
            result=execute(self.runtime,'set_lights',{'room':'Hall','state':'on'},'offline','Tänd i hallen')
        self.assertEqual(result['status'],'blocked')
        dispatch.assert_not_called()

    def test_home_fallback_validates_entire_batch_before_mutating(self):
        import home_nlu
        invalid={'kind':'tool','tool':'home_batch','arguments_json':json.dumps({'actions':[{'tool':'set_lights','arguments':{'room':'Hall','state':'on'}},{'tool':'shell','arguments':{}}]}),'text':''}
        with patch('api_worker.APIWorker') as worker,patch.object(self.runtime,'dispatch') as dispatch:
            worker.return_value.infer.return_value=(invalid,{})
            result=home_nlu.execute(self.runtime,'Tänd i hallen och köket','batch')
        self.assertEqual(result['status'],'blocked')
        dispatch.assert_not_called()

    def test_light_state_question_never_becomes_write(self):
        from quick_tools import intent
        self.assertEqual(intent('Är lamporna på i hallen?'),('home_status',{'room':'hallen'}))

    def test_heaters_and_blinds_are_never_room_lamps(self):
        home=self.fake_home();home.sonos=set()
        self.assertTrue(home.allowed('switch.hall'))
        self.assertTrue(home.allowed('switch.motorvarmare_yttre'))
        self.assertFalse(home.legacy_entity('switch.motorvarmare_yttre'))
        self.assertFalse(any(s['entity_id'].startswith('switch.') for s in home.resolve('light','biblioteket',True,'room')))

    def fake_home(self):
        import os
        with patch.dict(os.environ,{'SUPERVISOR_TOKEN':'unit-test-only'}):
            from home_agent import Home,BLINDS
        home=Home.__new__(Home)
        home.states=[{'entity_id':i,'state':'on','attributes':{'friendly_name':n}} for i,n in [('light.biblioteket','Biblioteket'),('light.fonster','Bibliotek fönster'),('light.schatull','Bibliotek Schatull'),*BLINDS.items()]]
        home.areas={s['entity_id']:'Bibliotek' for s in home.states if s['entity_id'].startswith('light.')}
        home.refresh=Mock()
        home.favorites=[];home.favorites_at=time.time();home.events_online=False;home.sonos=set()
        def service(domain,operation,ids,extra=None):
            for s in home.states:
                if s['entity_id'] in ids:s['state']='off' if operation=='turn_off' else 'on'
        home.service=Mock(side_effect=service)
        sleeper=patch('home_agent.time.sleep');sleeper.start();self.addCleanup(sleeper.stop)
        return home


if __name__ == "__main__":
    unittest.main()
