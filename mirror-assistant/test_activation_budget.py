"""Regression checks for activation silently stopping after thirty minutes."""
import tempfile
import unittest

from assistant_runtime import Runtime, DEFAULTS


class VoiceBudgetTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.runtime = Runtime(self.directory.name)
        self.runtime.settings['daily_voice_seconds'] = DEFAULTS['daily_voice_seconds']
        self.runtime.record_usage('today', 'voice', 'test', 1813)

    def test_default_does_not_disable_activation_after_thirty_minutes(self):
        self.assertTrue(self.runtime.voice_allowed())

    def test_explicit_daily_limit_is_preserved(self):
        self.runtime.settings['daily_voice_seconds'] = 1800
        self.assertFalse(self.runtime.voice_allowed())

    def test_usage_and_reason_are_available_for_diagnostics(self):
        self.runtime.settings['daily_voice_seconds'] = 1800
        self.assertEqual(self.runtime.voice_budget(), {
            'used_seconds': 1813, 'limit_seconds': 1800, 'allowed': False})
