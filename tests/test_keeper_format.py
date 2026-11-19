"""The Colab reviewer accepts an invitation to act in either question or command form."""

import unittest

from acceptance_external import invites_player_action


class KeeperFormatTests(unittest.TestCase):
    def test_direct_and_interrogative_invitations(self):
        self.assertTrue(invites_player_action("第1轮：魏岚行动。请决定下一步。"))
        self.assertTrue(invites_player_action("魏岚，你打算接近门口吗？"))

    def test_question_punctuation_alone_does_not_ask_for_player_action(self):
        self.assertFalse(invites_player_action("门外有人吗？"))
        self.assertFalse(invites_player_action("主持人决定敲门。"))
