"""Focused offline checks: no microphone capture, speaker playback or paid API."""
import unittest
from unittest.mock import patch, Mock

import assistant as a


class ActivationTests(unittest.TestCase):
    def test_single_knock_does_not_wake(self):
        pair = a.DoubleKnock()
        self.assertFalse(pair.feed(10))

    def test_two_knocks_wake_once(self):
        pair = a.DoubleKnock()
        self.assertFalse(pair.feed(10))
        self.assertTrue(pair.feed(10.3))
        self.assertFalse(pair.feed(10.6))

    def test_ringing_is_not_a_second_knock(self):
        pair = a.DoubleKnock()
        self.assertFalse(pair.feed(10))
        self.assertFalse(pair.feed(10.02))
        self.assertFalse(pair.feed(10.04))

    def test_separated_knocks_expire(self):
        pair = a.DoubleKnock()
        self.assertFalse(pair.feed(10))
        self.assertFalse(pair.feed(11.1))
        self.assertTrue(pair.feed(11.4))

    def test_fast_and_slow_double_knocks(self):
        for gap in (.06, .08, .13, .3):
            pair = a.DoubleKnock()
            self.assertFalse(pair.feed(10))
            self.assertTrue(pair.feed(10 + gap))

    def test_ringing_does_not_move_first_knock(self):
        pair = a.DoubleKnock()
        for instant in (10, 10.01, 10.02, 10.04):
            self.assertFalse(pair.feed(instant))
        self.assertTrue(pair.feed(10.2))

    def test_sensor_configuration_recovers_after_reset(self):
        with patch.object(a, 'SMBus') as bus_class, patch.object(a.time, 'sleep'):
            bus = bus_class.return_value
            registers = {0x0f: 0x33}
            bus.read_byte_data.side_effect = lambda address, reg: registers.get(reg, 0)
            bus.write_byte_data.side_effect = lambda address, reg, value: registers.__setitem__(reg, value)
            sensor = a.KnockSensor()
            self.assertEqual(registers[0x3a], 0x82)
            self.assertEqual(registers[0x24], 0x40)
            self.assertEqual(registers[0x2e], 0x80)
            registers[0x20] = 0
            sensor.last_check -= 6
            self.assertFalse(sensor.poll())
            self.assertEqual(registers[0x20], 0x77)
            self.assertEqual(sensor.repairs, 1)
            sensor.close()

    def test_disabled_knocks_do_not_prime_activation(self):
        with patch.object(a, 'SMBus') as bus_class, patch.object(a.time, 'sleep'):
            bus = bus_class.return_value
            bus.read_byte_data.side_effect = lambda address, reg: 0x33 if reg == 0x0f else (0x40 if reg == 0x39 else 0)
            sensor = a.KnockSensor()
            self.assertFalse(sensor.poll(enabled=False))
            self.assertFalse(sensor.poll())
            sensor.close()

    def test_fifo_preserves_fast_light_taps_between_controller_polls(self):
        import struct
        with patch.object(a, 'SMBus') as bus_class, patch.object(a.time, 'sleep'), patch.object(a.time, 'monotonic', return_value=100) as clock:
            bus = bus_class.return_value
            registers = {0x0f: 0x33, 0x2f: 0x40}
            bus.read_byte_data.side_effect = lambda address, reg: registers.get(reg, 0)
            bus.write_byte_data.side_effect = lambda address, reg, value: registers.__setitem__(reg, value)
            samples = []
            for index in range(96):
                z = 1009 if index in (8, 9, 32, 33) else 1000
                samples.append(list(struct.pack('<hhh', 0, 0, z << 4)))
            bus.read_i2c_block_data.side_effect = samples
            sensor = a.KnockSensor()
            sensor.impulse = a.TapImpulse(calibration_samples=0)
            self.assertFalse(sensor.poll())
            clock.return_value = 100.08
            self.assertFalse(sensor.poll())
            clock.return_value = 100.16
            self.assertTrue(sensor.poll())
            self.assertEqual(sensor.clicks, 2)
            sensor.close()


class LightTapTests(unittest.TestCase):
    def test_saved_noise_calibration_survives_restart(self):
        import tempfile
        import json
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory, patch.object(a.Path, 'home', return_value=Path(directory)):
            path = Path(directory) / '.config/mirror-assistant/knock-calibration.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'format':'fifo-axis-v1', 'thresholds_g':[.03, .02, .06]}))
            detector = a.KnockSensor.calibrated_detector()
            self.assertTrue(detector.calibrated)
            self.assertEqual(detector.thresholds, (.03, .02, .06))

    def test_invalid_calibration_is_relearned(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory, patch.object(a.Path, 'home', return_value=Path(directory)):
            path = Path(directory) / '.config/mirror-assistant/knock-calibration.json'
            path.parent.mkdir(parents=True)
            path.write_text('{"format":"fifo-axis-v1", "thresholds_g":[0,0,0]}')
            self.assertFalse(a.KnockSensor.calibrated_detector().calibrated)

    def trace(self, impacts):
        detector = a.TapImpulse(calibration_samples=0)
        pair = a.DoubleKnock()
        taps, pairs = [], []
        for sample in range(240):
            now = sample / 400
            value = impacts.get(sample, 0)
            if detector.feed((0, 0, 1 + value), now):
                taps.append(sample)
                if pair.feed(now):
                    pairs.append(sample)
        return taps, pairs

    def test_two_light_taps_eighty_ms_apart_activate(self):
        taps, pairs = self.trace({40: .009, 41: .009, 72: .009, 73: .009})
        self.assertEqual(taps, [41, 73])
        self.assertEqual(pairs, [73])

    def test_two_light_taps_sixty_ms_apart_activate(self):
        self.assertEqual(self.trace({40: .009, 41: .009, 64: .009, 65: .009})[1], [65])

    def test_single_tap_and_return_to_rest_are_one_impulse(self):
        self.assertEqual(self.trace({40: .009, 41: .009}), ([41], []))

    def test_ringing_from_one_tap_does_not_activate(self):
        ringing = {sample: (.025 if sample % 2 else -.025) for sample in range(40, 100)}
        self.assertEqual(self.trace(ringing), ([41], []))

    def test_small_sensor_noise_does_not_activate(self):
        self.assertEqual(self.trace({s: .001 * (s % 3 - 1) for s in range(240)}), ([], []))

    def test_slow_movement_does_not_activate(self):
        self.assertEqual(self.trace({s: s * .0005 for s in range(240)}), ([], []))

    def test_calibration_ignores_isolated_noise_spikes(self):
        import random
        random.seed(27)
        detector = a.TapImpulse(calibration_samples=800)
        events = []
        for sample in range(5000):
            noise = tuple(random.gauss(0, sigma) for sigma in (.002, .001, .004))
            if sample == 400:
                noise = (.08, -.08, .08)
            if detector.feed(tuple(v + p for v, p in zip(noise, (0, 0, 1))), sample / 400):
                events.append(sample)
        self.assertTrue(detector.calibrated)
        self.assertLess(detector.thresholds[0], .02)
        self.assertLess(detector.thresholds[1], detector.thresholds[2])
        self.assertEqual(events, [])


class RecordedKnockTests(unittest.TestCase):
    def replay(self, name):
        import json
        from pathlib import Path
        data = json.loads((Path(__file__).parent / 'testdata/knock-captures.json').read_text())
        detector = a.TapImpulse(calibration_samples=0)
        detector.thresholds = data['thresholds_g']
        compact = a.CompactTap()
        pair = a.DoubleKnock()
        accepted, activations = [], []
        for now, x, y, z in data[name]:
            xyz = (x, y, z)
            candidate = detector.feed(xyz, now)
            for instant in compact.feed(xyz, now, candidate, detector.thresholds):
                accepted.append(instant)
                if pair.feed(instant):
                    activations.append(instant)
        return accepted, activations

    def test_real_door_opening_and_closing_does_not_activate(self):
        self.assertEqual(self.replay('door'), ([], []))

    def test_every_recorded_light_tap_is_preserved(self):
        accepted, activations = self.replay('taps')
        self.assertEqual(len(accepted), 10)
        self.assertEqual(len(activations), 4)

    def test_vibration_filter_keeps_sixty_ms_double_taps(self):
        detector = a.TapImpulse(calibration_samples=0)
        compact = a.CompactTap()
        pair = a.DoubleKnock()
        count = 0
        for sample in range(200):
            xyz = (0, 0, 1.009 if sample in (40, 41, 64, 65) else 1)
            now = sample / 400
            candidate = detector.feed(xyz, now)
            for instant in compact.feed(xyz, now, candidate, detector.thresholds):
                count += int(pair.feed(instant))
        self.assertEqual(count, 1)


class AudioRecoveryTests(unittest.TestCase):
    def test_builds_mono_input_again_when_card_returns_without_remap(self):
        pcm_source = "alsa_input.platform-soc_sound.stereo-fallback"
        sources = {pcm_source}
        sinks = {"alsa_output.platform-soc_sound.stereo-fallback"}

        def pulse(*args):
            operation = args[1:]
            if operation == ("list", "short", "sources"):
                return "\n".join(f"6\t{name}\tdriver\ts32le 2ch 48000Hz\tIDLE" for name in sources)
            if operation == ("list", "short", "sinks"):
                return "\n".join(f"5\t{name}\tdriver\ts32le 2ch 48000Hz\tIDLE" for name in sinks)
            if operation[:2] == ("load-module", "module-remap-source"):
                self.assertIn(f"master={pcm_source}", operation)
                self.assertIn("master_channel_map=front-left", operation)
                sources.add("mirror_microphone")
                return "35"
            if operation[:2] == ("load-module", "module-echo-cancel"):
                self.assertIn("mirror_microphone", sources, "echo cancellation needs the mono input")
                sources.add("mirror_voice_mic")
                sinks.add("mirror_voice_speaker")
                return "36"
            self.fail(f"Unexpected PulseAudio operation: {operation}")

        with patch.object(a, "command", side_effect=pulse):
            a.EchoAudio()
        self.assertIn("mirror_voice_mic", sources)
        self.assertIn("mirror_voice_speaker", sinks)


class AudioHealthTests(unittest.TestCase):
    def test_microphone_dc_offset_is_not_treated_as_sound(self):
        import struct
        from audio_hub import remove_dc
        pcm = struct.pack('<h', -1688) * 960
        self.assertEqual(remove_dc(pcm), bytes(len(pcm)))

    def test_dc_removal_preserves_audio_variation(self):
        import struct
        from audio_hub import remove_dc
        pcm = struct.pack('<hh', -2188, -1188) * 480
        self.assertEqual(remove_dc(pcm), struct.pack('<hh', -500, 500) * 480)

    def setUp(self):
        from audio_hub import AudioHub
        self.hub = AudioHub.__new__(AudioHub)
        self.hub.error = None
        self.hub.thread = Mock()
        self.hub.thread.is_alive.return_value = True
        self.hub.keepalive = Mock()
        self.hub.keepalive.poll.return_value = None
        self.hub.last_chunk = self.hub.last_signal = 100
        self.hub.last_raw_chunk = 100
        self.hub.raw_signal_seconds = 0

    def test_live_capture_is_healthy(self):
        self.assertIsNone(self.hub.health_error(101))

    def test_stalled_capture_is_unhealthy_even_if_thread_lives(self):
        self.assertIn('stopped processing', self.hub.health_error(106))

    def test_digital_silence_is_unhealthy_even_when_capture_flows(self):
        self.hub.last_chunk = 111
        self.hub.last_raw_chunk = 111
        self.hub.raw_signal_seconds = 2
        self.assertIn('digital silence', self.hub.health_error(111))

    def test_quiet_room_does_not_restart_detector(self):
        self.hub.last_chunk = 200
        self.hub.last_raw_chunk = 200
        self.assertIsNone(self.hub.health_error(200))

    def test_raw_wake_capture_stall_is_detected(self):
        self.hub.last_chunk = 106
        self.assertIn('wake-word microphone', self.hub.health_error(106))

    def test_dead_playback_clock_requires_recovery(self):
        self.hub.keepalive.poll.return_value = 1
        self.assertIn('reference clock', self.hub.health_error(101))

    def test_reset_discards_knock_from_active_session(self):
        pair = a.DoubleKnock()
        pair.feed(10)
        pair.reset()
        self.assertFalse(pair.feed(10.3))


class ProtocolTests(unittest.TestCase):
    def test_auto_stop_after_idle_interval_without_conversation(self):
        conversation = a.Conversation("test-key", None)
        conversation.started_at = 0
        conversation.last_activity = 20
        self.assertFalse(conversation.should_close(31.9))
        self.assertTrue(conversation.should_close(32))

    def test_long_answers_do_not_have_a_two_minute_cutoff(self):
        conversation = a.Conversation("test-key", None)
        conversation.started_at = 0
        conversation.last_activity = 119
        self.assertFalse(conversation.should_close(119.9))
        self.assertFalse(conversation.should_close(120))

    def test_silent_audio_does_not_extend_the_auto_timeout(self):
        conversation = a.Conversation("test-key", None)
        conversation.started_at = 0
        conversation.last_activity = 20
        conversation.handle({"type": "session.output_audio.delta", "delta": "AAAAAA=="})
        self.assertEqual(conversation.last_activity, 20)
        self.assertTrue(conversation.should_close(50))

    def test_fragmented_swedish_voice_stop(self):
        conversation = a.Conversation("test-key", None)
        with patch.object(a, "log"):
            conversation.handle({"type": "session.input_transcript.delta", "delta": "Stäng"})
            self.assertFalse(conversation.stop_requested.is_set())
            conversation.handle({"type": "session.input_transcript.delta", "delta": " av."})
            conversation.handle_stop_command(conversation.last_user_fragment + .7)
        self.assertTrue(conversation.stop_requested.is_set())

    def test_assistant_saying_stop_does_not_stop_itself(self):
        conversation = a.Conversation("test-key", None)
        with patch.object(a, "log"):
            conversation.handle({"type": "session.output_transcript.delta", "delta": "Du kan säga stäng av."})
        self.assertFalse(conversation.stop_requested.is_set())

    def test_unrelated_words_do_not_trigger_stop(self):
        conversation = a.Conversation("test-key", None)
        with patch.object(a, "log"):
            conversation.handle({"type": "session.input_transcript.delta", "delta": "Stängningen av butiken är klockan sex."})
        self.assertFalse(conversation.stop_requested.is_set())

    def test_selected_voice_model_and_audio_format(self):
        session = a.session_start()["session"]
        self.assertEqual(session["model"], "gpt-live-1")
        self.assertEqual(session["audio"]["format"], {"type": "audio/pcm", "rate": 24000})
        self.assertEqual(session["delegation"]["type"], "client")

    def test_api_error_is_not_treated_as_speech(self):
        conversation = a.Conversation("test-key", None)
        with self.assertRaisesRegex(RuntimeError, "access_denied"):
            conversation.handle({"type": "error", "error": {"code": "access_denied", "message": "Denied"}})
        self.assertTrue(conversation.play_queue.empty())

    def test_audio_is_decoded_and_queued_without_headers(self):
        conversation = a.Conversation("test-key", None)
        conversation.handle({"type": "session.output_audio.delta", "delta": "AQACAA=="})
        self.assertEqual(conversation.play_queue.get_nowait(), b"\x01\x00\x02\x00")
        self.assertEqual(conversation.received_bytes, 4)

    def test_misaligned_samples_are_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Unaligned"):
            a.Conversation("test-key", None).handle({"type": "session.output_audio.delta", "delta": "AQ=="})

    def test_close_acknowledgment_marks_final_usage(self):
        conversation = a.Conversation("test-key", None)
        with patch.object(a, "log"):
            conversation.handle({"type": "session.closed", "usage": {"seconds": 1}})
        self.assertTrue(conversation.finalized)

    def test_idle_read_does_not_change_write_timeout(self):
        conversation = a.Conversation("test-key", None)
        conversation.ws = Mock()
        conversation.ws.sock.pending.return_value = 0
        with patch.object(a.select, "select", return_value=([], [], [])):
            self.assertIsNone(conversation.receive())
        conversation.ws.recv.assert_not_called()
        conversation.ws.settimeout.assert_not_called()

    def test_buffered_tls_event_is_received_without_waiting(self):
        conversation = a.Conversation("test-key", None)
        conversation.ws = Mock()
        conversation.ws.sock.pending.return_value = 1
        conversation.ws.recv.return_value = '{"type":"session.closed"}'
        with patch.object(a.select, "select") as select_call:
            self.assertEqual(conversation.receive()["type"], "session.closed")
        select_call.assert_not_called()

    def test_transport_close_is_not_mistaken_for_idle(self):
        conversation = a.Conversation("test-key", None)
        conversation.ws = Mock()
        conversation.ws.sock.pending.return_value = 1
        conversation.ws.recv.return_value = ""
        with self.assertRaisesRegex(RuntimeError, "final usage is unconfirmed"):
            conversation.receive()


if __name__ == "__main__":
    unittest.main()
