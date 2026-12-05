import unittest

from app.rubrics import classify_game_rubric, matches_game_rubric, is_anniversary_material


class GameRubricTests(unittest.TestCase):
    def test_ai_used_for_dlc_writing_is_industry_not_patch_notes(self):
        title = "Crusader Kings 3 director used AI to write Silk and Silver DLC content"
        summary = "The game director admitted that the writing quality was below standards."
        self.assertEqual(classify_game_rubric(title, summary), "game_studios")
        self.assertFalse(matches_game_rubric("game_updates", title, summary))

    def test_real_patch_notes_are_updates(self):
        self.assertEqual(classify_game_rubric("Patch notes: update 2.4 is live"), "game_updates")

    def test_trailer_is_game_radar(self):
        self.assertEqual(classify_game_rubric("New gameplay trailer revealed"), "game_radar")

    def test_release_date_is_release_rubric(self):
        self.assertEqual(classify_game_rubric("The game releases on December 12"), "game_releases")

    def test_esports_is_separate(self):
        self.assertEqual(classify_game_rubric("CS2 tournament grand final schedule"), "esports")

    def test_game_name_alone_does_not_make_an_esports_story(self):
        self.assertEqual(classify_game_rubric(
            "CS2 developer announces new anti-cheat technology"
        ), "game_studios")

    def test_dlc_word_alone_does_not_make_patch_notes(self):
        self.assertEqual(classify_game_rubric(
            "Studio reveals story details for upcoming DLC"
        ), "game_studios")

    def test_new_tv_adaptation_is_not_a_this_day_anniversary(self):
        self.assertFalse(is_anniversary_material(
            "Manga receives a TV anime adaptation announcement",
            "The production committee confirmed the new series."
        ))

    def test_explicit_anniversary_can_enter_this_day_rubric(self):
        self.assertTrue(is_anniversary_material(
            "On this day in anime: series premiered 20 years ago"
        ))

    def test_opinion_without_event_is_not_forced_into_rubric(self):
        self.assertIsNone(classify_game_rubric("Why I think this game is overrated"))


if __name__ == "__main__":
    unittest.main()
