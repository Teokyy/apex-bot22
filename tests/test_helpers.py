import unittest

from app.main import clean, plain, relevant_anime, classify_anime, is_russian


class NewsMudsTests(unittest.TestCase):
    def test_clean_removes_tracking_parameters(self):
        self.assertEqual(
            clean("https://Example.com/news/?utm_source=x#top"),
            "https://example.com/news",
        )

    def test_plain_removes_html_and_normalizes_whitespace(self):
        self.assertEqual(plain("<b>News</b>   body"), "News body")

    def test_announcement_is_relevant(self):
        self.assertTrue(relevant_anime(
            "New anime adaptation announced for popular manga",
            "The TV anime will premiere in October.",
        ))

    def test_review_is_filtered(self):
        self.assertFalse(relevant_anime(
            "Anime episode 4 review",
            "Our impressions and recap.",
        ))

    def test_merch_is_filtered(self):
        self.assertFalse(relevant_anime(
            "New anime figure announced",
            "A collectible figure goes on sale.",
        ))

    def test_manga_is_classified(self):
        self.assertEqual(
            classify_anime("New manga gets final chapter", ""),
            ("📚 МАНГА", "#Манга"),
        )

    def test_russian_detection(self):
        self.assertTrue(is_russian("Новый сезон официально анонсирован"))
        self.assertFalse(is_russian("New season officially announced"))


if __name__ == "__main__":
    unittest.main()
