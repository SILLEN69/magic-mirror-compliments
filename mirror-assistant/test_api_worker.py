"""Offline production-protocol checks; no paid requests or real devices."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import assistant
from api_worker import APIWorker, SOL, usage_data
from assistant_runtime import Runtime


class APIWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = Runtime(self.temp.name)
        self.runtime.tool_socket_path = str(Path(self.temp.name) / "tools.sock")
        self.worker = APIWorker(runtime=self.runtime, key="test-key")

    def completion(self, decision, identifier):
        return {"id": identifier, "status": "completed", "usage": {"input_tokens": 1000, "output_tokens": 100,
                "input_tokens_details": {"cached_tokens": 500}, "output_tokens_details": {"reasoning_tokens": 40}},
                "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(decision)}]}]}

    def fake_transport(self, responses):
        client = Mock()
        def post(*args, **kwargs):
            result = Mock()
            result.status_code = 200
            result.__enter__ = Mock(return_value=result)
            result.__exit__ = Mock(return_value=False)
            result.iter_lines.return_value = iter([b'data: ' + json.dumps({"type": "response.completed", "response": next(responses)}).encode()])
            return result
        client.post.side_effect = post
        self.worker.clients.session = client
        return client

    def test_sol_only_has_no_router_inference(self):
        for kind in ("assistant", "summary", "build"):
            route, usage = self.worker.choose_route(kind, {"task": "deep research"})
            self.assertEqual(route["model"], SOL)
            self.assertEqual(usage, {})
        with self.assertRaises(ValueError):
            self.worker.infer("test", model="gpt-6-astra")

    def test_streamed_api_result_records_usage_and_disables_storage(self):
        decision = {"kind": "final", "text": "Tre.", "tool": "", "arguments_json": "{}"}
        client = self.fake_transport(iter([self.completion(decision, "resp_test")]))
        actual, usage = self.worker.infer("test")
        self.assertEqual(actual, decision)
        self.assertAlmostEqual(usage["estimated_usd"], .00205)
        body = client.post.call_args.kwargs["json"]
        self.assertEqual(body["model"], SOL)
        self.assertFalse(body["store"])
        self.assertNotIn("tools", body)
        with self.runtime.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM usage WHERE kind='api_request'").fetchone()[0], 1)

    def test_claim_infer_typed_tool_continue_and_finish_without_codex(self):
        from tool_server import start
        server = start(self.runtime, self.runtime.tool_socket_path)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.worker.rpc({"op": "heartbeat", "owner": self.worker.owner})
        self.runtime.queue_codex("assistant", {"turns": [{"role": "user", "text": "Vad är 7 + 6?"}]}, "job-test")
        job = self.worker.rpc({"op": "claim", "owner": self.worker.owner})["job"]
        tool = {"kind": "tool", "text": "", "tool": "everyday", "arguments_json": json.dumps({"action": "calculate", "text": "7+6"})}
        final = {"kind": "final", "text": "7 + 6 blir 13.", "tool": "", "arguments_json": "{}"}
        self.fake_transport(iter([self.completion(tool, "resp_tool"), self.completion(final, "resp_final")]))
        with patch("subprocess.Popen", side_effect=AssertionError("No Codex or other process allowed")):
            result, usage = self.worker.process(job)
        self.assertEqual(result["status"], "success")
        self.assertIn("13", result["text"])
        self.worker.rpc({"op": "finish", "owner": self.worker.owner, "id": "job-test", "result": result, "usage": usage})
        with self.runtime.db() as db:
            self.assertEqual(db.execute("SELECT status FROM delegations WHERE id='job-test'").fetchone()[0], "completed")
            self.assertEqual(db.execute("SELECT count(*) FROM tool_results").fetchone()[0], 2)
        self.assertEqual(self.runtime.get("api_bridge")["billing"], "OpenAI API")

    def test_reasoning_tokens_are_not_billed_twice(self):
        data = usage_data({"usage": {"input_tokens": 0, "output_tokens": 1000,
                            "output_tokens_details": {"reasoning_tokens": 900}}})
        self.assertAlmostEqual(data["estimated_usd"], .01)

    def test_search_progress_tracks_actual_stream_start_and_completion(self):
        decision={"kind":"final","text":"Klart.","tool":"","arguments_json":"{}"}
        response=Mock(status_code=200)
        response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        events=[{"type":"response.web_search_call.in_progress"},{"type":"response.web_search_call.searching"},
                {"type":"response.web_search_call.completed"},
                {"type":"response.completed","response":self.completion(decision,"resp_search_progress")}]
        response.iter_lines.return_value=iter([b'data: '+json.dumps(event).encode() for event in events])
        self.worker.clients.session=Mock(post=Mock(return_value=response))
        callback=Mock()
        self.worker.infer('test',allow_search=True,on_event=callback)
        self.assertEqual([call.args[0]['stage'] for call in callback.call_args_list],['started','started','completed'])

    def test_cost_target_never_disables_voice_or_work(self):
        self.runtime.record_usage("spent", "api_request", SOL, data={"estimated_usd": 100})
        self.assertGreater(self.runtime.cost_estimate()["total_usd"], 20)
        self.assertFalse(self.runtime.cost_estimate()["hard_limit"])
        self.assertTrue(self.runtime.voice_allowed())

    def test_memory_is_local_and_forgetting_invalidates_old_writes(self):
        self.runtime.summarize("unused", [{"role": "user", "text": "Please remember the current discussion."}], 0)
        self.assertIn("discussion", self.runtime.memory_context())
        self.runtime.everyday("forget")
        self.runtime.summarize("unused", [{"role": "user", "text": "An older completed conversation."}], 0)
        self.assertNotIn("older completed conversation", self.runtime.memory_context())
        self.assertIsNone(self.runtime.get("recent"))
        with self.runtime.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delegations").fetchone()[0], 0)


class ConversationEndingTests(unittest.TestCase):
    def conversation(self):
        with patch.object(assistant, "RUNTIME", None):
            conversation = assistant.Conversation("test-key", None)
        conversation.started_at = 0
        conversation.last_activity = 0
        return conversation

    def test_bye_jarvis_is_not_confused_with_a_mention_or_other_task(self):
        for text in ("Bye Jarvis!", "Goodbye, Jarvis.", "Hej då Jarvis", "Tack, det var allt."):
            self.assertTrue(assistant.is_goodbye(text), text)
        for text in ('Vad betyder "bye Jarvis"?', "Säg bye Jarvis på franska", "Stäng av lamporna", "Tack"):
            self.assertFalse(assistant.is_goodbye(text), text)

    def test_fragmented_goodbye_waits_for_settled_input(self):
        conversation = self.conversation()
        with patch.object(assistant, "log"):
            conversation.handle({"type": "session.input_transcript.delta", "delta": "Bye"})
            conversation.handle({"type": "session.input_transcript.delta", "delta": " Jarvis."})
        conversation.handle_stop_command(conversation.last_user_fragment + .2)
        self.assertFalse(conversation.stop_requested.is_set())
        conversation.handle_stop_command(conversation.last_user_fragment + .7)
        self.assertTrue(conversation.stop_requested.is_set())

    def test_idle_never_cuts_off_queued_audio_or_running_direct_tool(self):
        conversation = self.conversation()
        conversation.play_queue.put(b"\xff\x1f" * 480)
        self.assertFalse(conversation.should_close(300))
        conversation.play_queue.get()
        conversation.tool_tasks["direct-test"] = Mock(done=lambda: False)
        self.assertFalse(conversation.should_close(300))
        conversation.tool_tasks.clear()
        conversation.last_speaker_activity = 299
        self.assertFalse(conversation.should_close(300))
        self.assertTrue(conversation.should_close(312))

    def test_long_unicode_answers_reach_live_in_full_with_bounded_appends(self):
        conversation = self.conversation()
        conversation.send = Mock()
        content = "Åäö and a detailed answer. " * 300
        conversation.send_result(content, "delegation-test")
        events = []
        while len("".join(event["content"].split(": ", 1)[1] for event in events)) < len(content):
            previous = len(events)
            conversation.flush_tools()
            events = [call.args[0] for call in conversation.send.call_args_list]
            self.assertGreater(len(events), previous, "Queued long answer stopped making progress")
        self.assertTrue(all(event['type']=='session.thinking.append' for event in events))
        for event in events[:-1]:conversation.handle({'type':'session.thinking.appended','client_event_id':event['event_id']})
        self.assertEqual(conversation.send.call_count,len(events))
        conversation.handle({'type':'session.thinking.appended','client_event_id':events[-1]['event_id']})
        events = [call.args[0] for call in conversation.send.call_args_list]
        self.assertEqual("".join(event["content"].split(': ',1)[1] for event in events[:-1]), content)
        self.assertTrue(all(event['type']=='session.thinking.append' for event in events[:-1]))
        self.assertEqual(events[-1]['type'],'session.commentary.append')
        self.assertTrue(all(len(event["content"].encode("utf-8")) <= 500 for event in events))
        self.assertTrue(all(event["delegation_id"] == "delegation-test" for event in events))


if __name__ == "__main__":
    unittest.main()
