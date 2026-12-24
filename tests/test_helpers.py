import unittest

from app.main import (
    clean, plain, relevant_anime, classify_anime, is_russian,
    score_news, extract_tags, entry_age_hours, editorial_summary, extract_post_title, discord_preview, format_caption,
)


class NewsMudsTests(unittest.TestCase):
    def test_clean_removes_tracking_parameters(self):
        self.assertEqual(clean("https://Example.com/news/?utm_source=x#top"), "https://example.com/news")

    def test_plain_removes_html_and_normalizes_whitespace(self):
        self.assertEqual(plain("<b>News</b>   body"), "News body")

    def test_announcement_is_relevant(self):
        self.assertTrue(relevant_anime("New anime adaptation announced for popular manga", "The TV anime will premiere in October."))

    def test_review_is_filtered(self):
        self.assertFalse(relevant_anime("Anime episode 4 review", "Our impressions and recap."))

    def test_merch_is_filtered(self):
        self.assertFalse(relevant_anime("New anime figure announced", "A collectible figure goes on sale."))

    def test_manga_is_classified(self):
        self.assertEqual(classify_anime("New manga gets final chapter", ""), ("📚 МАНГА", "#Манга"))

    def test_russian_detection(self):
        self.assertTrue(is_russian("Новый сезон официально анонсирован"))
        self.assertFalse(is_russian("New season officially announced"))

    def test_high_value_game_announcement_scores(self):
        self.assertGreaterEqual(score_news("gaming", "New RPG sequel officially announced with first trailer", "The new game gets a release date."), 70)

    def test_game_review_is_filtered_and_discount_is_scored(self):
        self.assertEqual(score_news("gaming", "Our review of the latest PC game", "A detailed review and benchmark."), 0)
        self.assertGreaterEqual(score_news("gaming", "Steam discount sale this weekend", "Huge discount on games."), 50)

    def test_game_hashtag_contains_franchise(self):
        tags = extract_tags("gaming", "Cyberpunk 2077 expansion release date announced", "Дата выхода дополнения")
        self.assertIn("#Cyberpunk2077", tags)
        self.assertIn("#Релиз", tags)

    def test_anime_hashtag_contains_series(self):
        tags = extract_tags("anime", "Frieren Season 2 officially announced", "Второй сезон Фрирен")
        self.assertIn("#Frieren", tags)
        self.assertIn("#Аниме", tags)

    def test_editorial_summary_is_short_and_does_not_repeat_article(self):
        summary = "Первый важный факт. Второй важный факт. Третий подробный факт. Четвёртый факт."
        rendered = editorial_summary(summary, "anime")
        self.assertIn("<b>⚡ Главное</b>", rendered)
        self.assertIn("Первый важный факт.", rendered)
        self.assertIn("Второй важный факт.", rendered)
        self.assertNotIn("Дополнительные подробности", rendered)
        self.assertNotIn("Третий подробный факт.", rendered)
        self.assertIn("__TELEGRAPH_LINK__", rendered)

    def test_telegram_summary_removes_repeated_headline(self):
        rendered = editorial_summary(
            "Новый трейлер уже вышел. В нём показали главного героя и дату премьеры.",
            "anime", title="Новый трейлер уже вышел"
        )
        self.assertNotIn("Новый трейлер уже вышел", rendered)
        self.assertIn("В нём показали главного героя", rendered)

    def test_telegram_caption_includes_editorial_context(self):
        rendered = format_caption(
            "anime", "Anime News Network", "Новый сезон анонсирован",
            "Студия подтвердила продолжение. Премьера состоится осенью.",
            "New season announced", "https://example.com/news",
            editorial_reason="Подтверждён официальный анонс нового сезона."
        )
        self.assertIn("⚡ Главное", rendered)
        self.assertIn("💡 <b>Почему важно</b>", rendered)
        self.assertIn("Подтверждён официальный анонс", rendered)

    def test_post_title_skips_rubric_label(self):
        caption = "<b>✨ АНИМЕ</b>\n\n<b>Цуномаки Ватаме выпускает новую песню</b>"
        self.assertEqual(extract_post_title(caption), "Цуномаки Ватаме выпускает новую песню")

    def test_discord_preview_removes_repeated_headline(self):
        caption = ("<b>✨ АНИМЕ</b>\n\n"
                   "<b>Меня принесли в жертву вампиру, но вместо этого он меня портит!</b>\n\n"
                   "<b>Коротко</b>\n"
                   "Меня принесли в жертву вампиру, но вместо этого он меня портит! "
                   "Манга положила конец манге Square Enix UP! __TELEGRAPH_LINK__")
        title, body = discord_preview(caption)
        self.assertIn("Меня принесли в жертву вампиру", title)
        self.assertNotIn("Меня принесли в жертву вампиру", body)
        self.assertIn("Манга положила конец", body)

    def test_discord_preview_strips_rubric_before_duplicate_headline(self):
        caption = ("<b>🏢 ЗА КАДРОМ СТУДИЙ</b>\\n\\n"
                   "<b>Studio Trigger разрабатывает новый оригинальный аниме-фильм, "
                   "ориентированный на мировую аудиторию</b>\\n\\n"
                   "Studio Trigger разрабатывает новый оригинальный аниме-фильм, "
                   "ориентированный на мировую аудиторию. Проект находится в разработке.")
        title, body = discord_preview(caption)
        self.assertIn("Studio Trigger разрабатывает новый оригинальный", title)
        self.assertNotIn("Studio Trigger разрабатывает новый оригинальный", body)
        self.assertIn("Проект находится в разработке.", body)

    def test_discord_preview_compacts_birthday_digest(self):
        caption = ("<b>Chopper Tony Tony</b>\n"
                   "🎂 АНИМЕ-КАЛЕНДАРЬ: ДНИ РОЖДЕНИЯ ПЕРСОНАЖЕЙ 24.12.2026 · "
                   "персонажи, чья дата рождения указана на AniList — ONE PIECE, Naruto...")
        title, body = discord_preview(caption)
        self.assertIn("Дни рождения персонажей", title)
        self.assertIn("24.12", title)
        self.assertLessEqual(len(body), 180)
        self.assertNotIn("Chopper Tony Tony", title)

    def test_stale_item_age(self):
        from datetime import datetime, timezone, timedelta
        from time import gmtime
        old = (datetime.now(timezone.utc) - timedelta(days=3)).timetuple()
        self.assertGreater(entry_age_hours({"published_parsed": old}), 48)
        self.assertIsNone(entry_age_hours({}))


if __name__ == "__main__":
    unittest.main()
