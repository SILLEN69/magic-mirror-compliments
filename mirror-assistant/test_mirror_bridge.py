import unittest
from unittest.mock import patch
import mirror_bridge as bridge


class VisualTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.patcher = patch.object(bridge, "emit", side_effect=self.events.append)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_wake_is_visible_but_idle_is_not(self):
        visual = bridge.Visual()
        self.assertEqual(self.events[-1]["state"], "connecting")
        self.assertTrue(self.events[-1]["active"])
        visual.close()
        self.assertEqual(self.events[-1], {"type": "visual", "state": "idle", "active": False, "level": 0})

    def test_speaker_level_owns_speaking_state_through_its_tail(self):
        visual = bridge.Visual()
        visual.ready = True
        visual.output(3000, now=10)
        visual.tick(force=True, now=10.1)
        self.assertEqual(self.events[-1]["state"], "speaking")
        self.assertAlmostEqual(self.events[-1]["level"], .6)
        visual.output(0, now=10.2)
        visual.tick(force=True, now=10.3)
        self.assertEqual(self.events[-1]["state"], "listening")
        self.assertEqual(self.events[-1]["level"], 0)

    def test_input_and_thinking_use_measured_level_then_zero(self):
        visual = bridge.Visual()
        visual.ready = True
        visual.input(1200, now=10)
        visual.tick(force=True, now=10.1)
        self.assertEqual(self.events[-1]["state"], "listening")
        self.assertEqual(self.events[-1]["level"], .5)
        visual.tick(force=True, now=10.5)
        self.assertEqual(self.events[-1]["state"], "thinking")
        self.assertEqual(self.events[-1]["level"], 0)

    def test_late_controller_tick_cannot_reopen_closed_visual(self):
        visual = bridge.Visual()
        visual.connected()
        visual.close()
        count = len(self.events)
        visual.tick(force=True)
        self.assertEqual(len(self.events), count)


if __name__ == "__main__":
    unittest.main()
