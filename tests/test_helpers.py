import unittest
from app.main import clean, format_post

class NewsMudsTests(unittest.TestCase):
    def test_clean_removes_tracking_parameters(self):
        self.assertEqual(clean("https://Example.com/news/?utm_source=x&ref=home#top"), "https://example.com/news")

    def test_format_post_escapes_title_and_keeps_source_link(self):
        post = format_post("Test Source", {"title": "<script>alert(1)</script>", "summary": "<b>News</b> body", "link": "https://example.com/a?utm_source=x"})
        self.assertIn("&lt;script&gt;", post)
        self.assertIn("Test Source", post)
        self.assertIn('href="https://example.com/a"', post)
        self.assertNotIn("<script>", post)

if __name__ == "__main__":
    unittest.main()
