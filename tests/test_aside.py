import unittest

from bridge.client import BridgeError, render_speech
from server import prose_only


class SpeechExportTests(unittest.TestCase):
    def test_separate_authored_aside_is_reversible_for_story(self):
        line = "我把值夜员拉上船。"
        posted = render_speech(line, "这一轮（总算）赶上了")
        self.assertIn("赶上了", posted)
        self.assertEqual(prose_only(posted), line)
        self.assertEqual(render_speech(line), line)

    def test_invalid_aside_cannot_invalidate_story_boundaries(self):
        line = "钟声停了。"
        self.assertEqual(prose_only(render_speech(line, "）未对齐")), line)
        with self.assertRaises(BridgeError):
            render_speech(line, ["不是文字"])
