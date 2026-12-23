import unittest
from unittest import mock

import numpy as np

from airglide import voice


class ThresholdTest(unittest.TestCase):
    def test_quiet_setup_does_not_make_it_strict(self):
        # 26 phrases read in one sitting scored 0.79-0.94; a real dictation later scored 0.46.
        self.assertLessEqual(voice.threshold_for([0.79, 0.9, 0.94]), 0.38)
        self.assertGreaterEqual(voice.threshold_for([0.4, 0.5]), 0.28)

    def test_old_strict_profile_is_capped_and_hotkey_is_lenient(self):
        vc = voice.VoiceCheck.__new__(voice.VoiceCheck)
        vc.threshold = min(0.6, voice.MAX_THRESHOLD)
        pcm = b"\0" * (2 * voice.RATE * 3)
        with mock.patch.object(voice.VoiceCheck, "score", return_value=0.46):
            self.assertEqual(vc.check(pcm), (True, 0.46))
        with mock.patch.object(voice.VoiceCheck, "score", return_value=0.3):
            self.assertFalse(vc.check(pcm)[0])               # mic opened by itself: strict
            self.assertTrue(vc.check(pcm, lenient=True)[0])  # they pressed Meta+Space
        with mock.patch.object(voice.VoiceCheck, "score", return_value=0.1):
            self.assertFalse(vc.check(pcm, lenient=True)[0])


if __name__ == "__main__":
    unittest.main()
