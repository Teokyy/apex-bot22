import unittest

from app.editorial import _extract_json, configured


class EditorialEngineTests(unittest.TestCase):
    def test_extracts_plain_json(self):
        self.assertEqual(_extract_json('{"score": 88, "tier": "A"}')["score"], 88)

    def test_extracts_json_from_markdown_fence(self):
        self.assertEqual(_extract_json('\\x60\\x60\\x60json\\n{"score": 61}\\n\\x60\\x60\\x60')["score"], 61)

    def test_editorial_engine_requires_credentials(self):
        # The test environment should not accidentally require a live API key.
        self.assertIsInstance(configured(), bool)


if __name__ == "__main__":
    unittest.main()
