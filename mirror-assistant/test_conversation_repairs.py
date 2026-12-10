"""Behavior, progress and full-HA regression checks; no live devices or API."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import threading
import unittest
from unittest.mock import Mock, patch

import assistant
from assistant_runtime import Runtime
from tool_server import changes_state

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'modules/MMM-MirrorConversation'))
sys.path.append('/home/pi/MagicMirror/modules/MMM-MirrorConversation')
with patch.dict(os.environ, {'SUPERVISOR_TOKEN':'unit-test-only'}):
    from home_agent import Home, public_data


class Repairs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = Runtime(self.temp.name)
        self.runtime.settings_path = Path(self.temp.name)/'settings.json'

    def test_explicit_whole_house_lights_and_correction_use_the_light_shortcut(self):
        from quick_tools import intent
        expected = ("set_lights", {"room": "all", "state": "off"})
        self.assertEqual(intent("Stäng av alla lampor i hela huset"), expected)
        self.assertEqual(intent("Please turn off all the lights in the house"), expected)
        self.assertEqual(intent("Stäng av dem istället", previous_user="Bring up alla lampor i huset"), expected)
        self.assertEqual(intent("Nej, stäng av dem istället", previous_user="Tänd alla lampor"), expected)
        self.assertEqual(intent("Stäng av alla lampor i huset via Home Assistant"), expected)
        self.assertEqual(intent("Kan du släcka alla lampor i huset?"), expected)
        self.assertIsNone(intent("Stäng av dem istället", previous_user="Visa lamporna i hallen"))
        self.assertIsNone(intent("Stäng av alla lampor förutom i hallen"))
        self.assertIsNone(intent("Släck alla lampor?", last_room="Hall"))
        self.assertIsNone(intent("Stäng inte av alla lampor"))
        self.assertIsNone(intent("Stäng av alla lampor i hela huset? Är det vad du föreslår?"))

    def test_recorded_lighting_conversation_uses_only_direct_tools(self):
        from quick_tools import execute
        with patch.object(assistant, "RUNTIME", self.runtime), patch.object(assistant.BACKGROUND, "submit") as slow, patch.object(assistant.FAST_TOOLS, "submit") as fast:
            conversation = assistant.Conversation("unused", None)
            for turn, (spoken, name, args) in enumerate((
                ("Stäng av, allan, på det huset", "clarify_lights", {"state": "off"}),
                ("Ja", "set_lights", {"state": "off", "room": "all"}),
                (" Okej, sätt på lamporna igen", "set_lights", {"state": "on", "room": "all"}),
                ("Vi kan sätta på dem igen", "set_lights", {"state": "on", "room": "all"}),
            )):
                conversation.handle({"type": "session.input_transcript.delta", "delta": spoken})
                conversation.last_user_fragment -= 3
                conversation.pending_delegations.add(str(turn))
                conversation.handle_local_command()
                self.assertEqual(fast.call_args.args[2:4], (name, args))
            self.assertEqual(fast.call_count, 4)
            slow.assert_not_called()
        result = execute(None, "clarify_lights", {"state": "off"}, "test", "")
        self.assertIn("släcka alla lampor", result["text"])

    def test_natural_lighting_variants_and_scope(self):
        from quick_tools import intent
        for phrase in ("Jarvis, släck lamporna i hela huset nu tack", "Släck hela huset",
                       "Stäng av all belysning hemma", "Please switch all the lights off"):
            self.assertEqual(intent(phrase), ("set_lights", {"room": "all", "state": "off"}), phrase)
        self.assertIsNone(intent("Vi kan sätta på dem igen"))
        self.assertEqual(intent("Vi kan sätta på dem igen", previous_scope="Hall"),
                         ("set_lights", {"room": "Hall", "state": "on"}))
        for phrase in ("Stäng av hela huset", "Släck alla lampor förutom i köket", "Släck inte hela huset"):
            self.assertIsNone(intent(phrase))

    def test_whole_house_correction_replaces_general_delegation(self):
        with patch.object(assistant, "RUNTIME", self.runtime), patch.object(assistant.FAST_TOOLS, "submit") as fast, patch.object(assistant.BACKGROUND, "submit") as slow:
            conversation = assistant.Conversation("unused", None)
            conversation.handle({"type": "session.input_transcript.delta", "delta": "Bring up alla lampor i huset"})
            conversation.last_user_fragment -= 3
            conversation.handle({"type": "session.input_transcript.delta", "delta": "Stäng av dem istället"})
            conversation.last_user_fragment -= 2
            conversation.pending_delegations.add("lights-correction")
            conversation.handle_local_command()
            conversation.handle_local_command()
        fast.assert_called_once()
        self.assertEqual(fast.call_args.args[2:4], ("set_lights", {"room": "all", "state": "off"}))
        slow.assert_not_called()

    def test_whole_house_lighting_uses_one_verified_exact_action(self):
        from quick_tools import execute
        output = {"light.one": "off", "switch.trappa_nere": "off",
                  "switch.bibliotek": "off", "switch.exempel_lamputtag": "off",
                  "light.two": "unavailable"}
        written = []

        def home(args, **kwargs):
            if args["action"] == "catalog":
                return {"status": "success", "capabilities": ["full_home_assistant_v1"],
                        "entities": [{"entity_id": k, "role": "light", "state": v} for k, v in output.items() if k.startswith("light.")]
                        + [{"entity_id": "switch.motorvarmare", "role": "heater", "state": "on"},
                           {"entity_id": "light.exempel_lamputtag", "role": "light", "state": "on"}]}
            if args["operation"] == "entities":
                return {"status": "success", "entities": [{"entity_id": k} for k in output if k.startswith("switch.")]}
            written.append((args["domain"], args["service"], set(args["entity_ids"])))
            return {"status": "submitted", "accepted": True, "observed": [
                {"entity_id": k, "state": output[k]} for k in args["entity_ids"]]}

        with patch.object(self.runtime, "home", side_effect=home):
            result = execute(self.runtime, "set_lights", {"room": "all", "state": "off"},
                             "demo-lights", "Släck alla lampor")
        self.assertEqual(written, [("homeassistant", "turn_off", set(output))])
        self.assertEqual(result["status"], "partial_failure")
        self.assertEqual(result["unconfirmed"], ["light.two"])
        self.assertIn("4 lampor", result["text"])

    def test_live_session_can_send_buffered_microphone_audio_before_speaker_ready(self):
        import base64
        import queue
        capture = queue.Queue()
        capture.put(b"\x01\x00" * 480)
        hub = Mock(error=None)
        hub.subscribe.return_value = capture
        conversation = assistant.Conversation("unused", None, hub=hub)
        conversation.ws = Mock()
        conversation.activated_at = time.monotonic()
        conversation.send_microphone()
        packet = json.loads(conversation.ws.send.call_args.args[0])
        self.assertEqual(packet["type"], "session.input_audio.append")
        self.assertEqual(base64.b64decode(packet["audio"]), b"\x01\x00" * 480)
        self.assertIn("first_microphone_send_ms", conversation.voice_metrics)

    def test_progress_preference_changes_without_build_and_survives_reload(self):
        with patch.object(self.runtime, 'coding_job', side_effect=AssertionError('No build')):
            result=self.runtime.dispatch('assistant_settings',{'action':'update','spoken_progress':False},'preference')
        self.assertEqual(result,{'status':'success','spoken_progress':False})
        other=Runtime(self.temp.name);other.settings_path=self.runtime.settings_path
        self.assertFalse(other.assistant_settings()['spoken_progress'])
        self.assertEqual(self.runtime.settings_path.stat().st_mode & 0o777,0o600)
        self.assertEqual(self.runtime.dispatch('assistant_settings',{'action':'update','spoken_progress':'yes'},'bad')['status'],'failed')

    def test_true_progress_is_paced_deduplicated_and_not_from_previous_turn(self):
        with patch.object(assistant,'RUNTIME',self.runtime):
            conversation=assistant.Conversation('unused',None)
            conversation.ws=Mock()
            identifier=conversation.session_id+'-delegation-real'
            conversation.submitted_jobs.add(identifier)
            conversation.job_turns[identifier]=conversation.user_turn
            self.runtime.activity(identifier,phase='Söker på webben')
            with self.runtime.db() as db:db.execute('UPDATE activity SET created=?,updated=? WHERE id=?',(time.time()-10,time.time()-2,identifier))
            conversation.emit_progress(time.monotonic())
            event=json.loads(conversation.ws.send.call_args.args[0])
            self.assertEqual(event['type'],'session.commentary.append')
            self.assertEqual(event['delegation_id'],'delegation-real')
            self.assertEqual(conversation.ws.send.call_count,2)
            conversation.emit_progress(time.monotonic()+3)
            self.assertEqual(conversation.ws.send.call_count,2)
            conversation.emit_progress(time.monotonic()+20)
            self.assertEqual(conversation.ws.send.call_count,4)
            conversation.user_turn+=1
            conversation.spoken_phases.clear()
            conversation.emit_progress(time.monotonic()+40)
            self.assertEqual(conversation.ws.send.call_count,4)

    def test_voice_style_allows_real_vocal_backchannels_without_status_scripts(self):
        with patch.object(assistant,'RUNTIME',self.runtime),patch.object(self.runtime,'home_context',return_value={}):
            prompt=assistant.session_start()['session']['instructions']
        self.assertIn('hörbara småljud',prompt)
        self.assertIn('Kort överlapp är okej',prompt)
        self.assertIn('När uppgiften och svaret är klara: var tyst',prompt)

    def test_unconfigured_room_goes_to_discovery_instead_of_failed_direct_command(self):
        with patch.object(assistant,'RUNTIME',self.runtime),patch.object(self.runtime,'home_context',return_value={'rooms':{'Vardagsrum Soffa':{},'Vardagsrum Fönster':{}}}),patch.object(assistant.FAST_TOOLS,'submit') as submit:
            conversation=assistant.Conversation('unused',None)
            conversation.latest_user='Stäng av alla lampor i vardagsrummet'
            conversation.last_user_fragment=time.monotonic()-2
            conversation.handle_local_command()
            self.assertEqual(conversation.general_home_turn,conversation.user_turn)
            submit.assert_not_called()

    def test_disabled_or_completed_task_sends_no_spoken_progress(self):
        self.runtime.assistant_settings('update',False)
        with patch.object(assistant,'RUNTIME',self.runtime):
            conversation=assistant.Conversation('unused',None);conversation.ws=Mock()
            identifier=conversation.session_id+'-real'
            conversation.submitted_jobs.add(identifier);conversation.job_turns[identifier]=0
            self.runtime.activity(identifier,phase='Söker på webben',state='completed')
            conversation.emit_progress(time.monotonic()+20)
            conversation.ws.send.assert_not_called()

    def test_old_bridge_blocks_generic_control_honestly(self):
        with patch.object(self.runtime,'home',return_value={'status':'success','capabilities':['strict_entity_selection_v1']}) as home:
            result=self.runtime.dispatch('home_assistant',{'action':'call_service','domain':'switch','service':'turn_on','entity_ids':['switch.motorvarmare']},'generic')
        self.assertEqual(result['status'],'blocked');self.assertEqual(home.call_count,1)
        self.assertTrue(changes_state('home_assistant',{'action':'call_service'}))
        self.assertFalse(changes_state('home_assistant',{'action':'services'}))

    def test_microphone_backlog_obeys_live_rate_without_sleeping(self):
        conversation=assistant.Conversation('unused',None);conversation.ws=Mock()
        # Keep a saturated input queue while advancing a fake monotonic clock.
        for tick in range(101):
            with patch('assistant.time.monotonic',return_value=100+tick/10):
                while not conversation.mic_queue.full():conversation.mic_queue.put(b'\1\0'*480)
                for _ in range(10):conversation.send_microphone()
            self.assertLessEqual(conversation.sent_bytes,48000*(2+tick/10*1.05)+2)
        self.assertGreater(conversation.sent_bytes,48000*11)

    def test_temporary_full_microphone_queue_does_not_kill_session(self):
        import queue
        conversation=assistant.Conversation('unused',None)
        conversation.hub=Mock(error=None);conversation.hub_input=queue.Queue()
        conversation.hub_input.put(b'\1\0'*480)
        while not conversation.mic_queue.full():conversation.mic_queue.put(b'\0'*960)
        worker=threading.Thread(target=conversation.capture_audio)
        worker.start()
        try:
            time.sleep(.6)
            self.assertTrue(conversation.errors.empty())
            self.assertTrue(worker.is_alive())
            conversation.mic_queue.get()
        finally:
            conversation.worker_stop.set();worker.join(timeout=2)
        self.assertFalse(worker.is_alive())

    def home(self):
        home=Home.__new__(Home)
        home.states=[{'entity_id':'switch.motorvarmare','state':'off','attributes':{'friendly_name':'Motorvärmare'}},
                     {'entity_id':'climate.house','state':'heat','attributes':{'temperature':21}}]
        home.areas={};home.sonos=set();home.refresh=Mock()
        return home

    def test_discover_all_domains_without_reclassifying_heaters_as_lamps(self):
        home=self.home()
        self.assertTrue(home.allowed('switch.motorvarmare'))
        self.assertTrue(home.allowed('lock.front_door'))
        self.assertFalse(home.allowed('../token'))
        self.assertFalse(home.legacy_entity('switch.motorvarmare'))
        self.assertEqual(home.full_access({'operation':'entities','query':'motorvärmare'})['entities'][0]['entity_id'],'switch.motorvarmare')

    def test_nonlighting_and_mixed_commands_reach_full_registry(self):
        from quick_tools import intent
        for request in ('Sätt på motorvärmarna','Tänd motorvärmaren','Tänd TV:n','Tänd lamporna och starta motorvärmarna'):
            self.assertIsNone(intent(request),request)
        self.assertEqual(intent('Tänd i biblioteket')[0],'set_lights')

    def test_discovered_switch_service_verifies_observed_state(self):
        home=self.home()
        registry=[{'domain':'switch','services':{'turn_on':{'fields':{}}}}]
        def api(path,data=None):
            if path=='services':return registry
            if path=='services/switch/turn_on':
                self.assertEqual(data,{'entity_id':['switch.motorvarmare']})
                home.states[0]['state']='on'
                return []
            self.fail(path)
        with patch('home_agent.ha',side_effect=api):
            result=home.full_access({'operation':'call_service','domain':'switch','service':'turn_on','entity_ids':['switch.motorvarmare']})
        self.assertEqual(result['status'],'success');self.assertTrue(result['verified'])

    def test_unverified_long_action_is_only_submitted_and_unknown_target_never_called(self):
        home=self.home()
        registry=[{'domain':'climate','services':{'set_temperature':{'fields':{'temperature':{}}}}}]
        with patch('home_agent.ha',side_effect=[registry,[]]) as api:
            result=home.full_access({'operation':'call_service','domain':'climate','service':'set_temperature','entity_ids':['climate.house'],'data_json':'{"temperature":22}'})
        self.assertEqual(result['status'],'submitted');self.assertFalse(result['verified'])
        with patch('home_agent.ha') as api:
            with self.assertRaises(ValueError):home.full_access({'operation':'call_service','entity_ids':['switch.invented']})
            api.assert_not_called()

    def test_ha_credentials_never_leave_metadata_or_service_results(self):
        output=public_data({'access_token':'dont-return','nested':{'password':'private','temperature':22},'url':'http://host/image?authSig=private','label':'unit-test-only'})
        self.assertEqual(output,{'nested':{'temperature':22},'url':'[private URL omitted]','label':'[redacted]'})


if __name__=='__main__':unittest.main()
