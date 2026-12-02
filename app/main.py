import asyncio
import html
import logging
import os
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit, urljoin

import aiohttp
import feedparser
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiohttp import web

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("newsmuds")

TOKEN = os.getenv("BOT_TOKEN", "")
ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
CHANNELS = {
    "anime": os.getenv("ANIME_CHANNEL", "@animuds"),
    "gaming": os.getenv("GAMING_CHANNEL", "@gamemuds"),
}
DB = os.getenv("DATABASE_PATH", "/data/news.db")
INTERVAL = max(5, int(os.getenv("POLL_INTERVAL_MINUTES", "15")))
LIMIT = max(1, int(os.getenv("MAX_POSTS_PER_FEED", "2")))
TRANSLATE = os.getenv("TRANSLATE_TO_RUSSIAN", "true").lower() not in ("0", "false", "no")
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=25, connect=10)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; NewsMuds/1.0; +https://github.com/Teokyy/apex-bot22)"}

# Narrow feeds: news, not reviews, shopping, games or general entertainment.
FEEDS = {
    "anime": [
        ("Anime News Network", "https://www.animenewsnetwork.com/news/rss.xml?ann-edition=w"),
        ("MyAnimeList", "https://myanimelist.net/rss/news.xml"),
        ("Anime Corner", "https://animecorner.me/feed/"),
    ],
    "gaming": [
        ("Gematsu", "https://www.gematsu.com/feed"),
        ("PC Gamer", "https://www.pcgamer.com/rss/"),
        ("Steam", "https://store.steampowered.com/feeds/news.xml"),
    ],
}
PAUSED = {"anime": False, "gaming": False}

# Editorial policy for AniMuds: announcements, release dates, trailers, casting,
# new seasons, adaptations, manga milestones and anime films.
ANIME_INCLUDE = re.compile(
    r"\b(anime|manga|manhwa|manhua|tv anime|anime film|anime movie|"
    r"season\s*[2-9]|[2-9](?:nd|rd|th)\s+season|"
    r"release date|airs|airing|debut|"
    r"trailer|teaser|pv\b|promo|new video|"
    r"cast|staff|visual|key visual|theme song|opening theme|ending theme|"
    r"final chapter|last chapter|serialization|serialized|manga creator|"
    r"hiatus|returns to|resumes|volume \d+|film reveals|movie reveals)\b|"
    r"announc\w*|adapt\w*|premier\w*",
    re.I,
)
ANIME_EXCLUDE = re.compile(
    r"\b(review|reviews|episode \d+|recap|impressions|"
    r"figure|figures|merch|merchandise|collaboration cafe|"
    r"giveaway|sale|discount|ranking|poll|survey|"
    r"gameplay|video game|mobile game|game launches|"
    r"cosplay|fan art|fanart|advertisement|sponsored|"
    r"box set|blu-ray sale|dvd sale|soundtrack release)\b",
    re.I,
)
ANIME_STRONG = re.compile(
    r"\b(new season|season\s*[2-9]|[2-9](?:nd|rd|th)\s+season|"
    r"gets a tv anime|anime adaptation|adaptation|"
    r"release date|debut|trailer|teaser|new video|"
    r"cast|staff|key visual|anime film|anime movie|"
    r"final chapter|manga returns|resumes serialization)\b|"
    r"announc\w*|adapt\w*|premier\w*",
    re.I,
)

def db():
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.execute("CREATE TABLE IF NOT EXISTS seen (url TEXT PRIMARY KEY, channel TEXT, posted TEXT)")
    conn.commit()
    return conn

def clean(url):
    p = urlsplit((url or "").strip())
    query = "&".join(
        part for part in p.query.split("&")
        if part and not part.lower().startswith(("utm_", "fbclid=", "gclid="))
    )
    return urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), query, ""))

def plain(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", value, flags=re.I | re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()

def is_russian(text):
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", text or "")
    if not letters:
        return True
    cyrillic = sum(1 for ch in letters if ch.lower() in "абвгдеёжзийклмнопрстуфхцчшщъыьэюя")
    return cyrillic / len(letters) > 0.35

async def google_translate(session, text):
    params = {"client": "gtx", "sl": "auto", "tl": "ru", "dt": "t", "q": text}
    async with session.get(
        "https://translate.googleapis.com/translate_a/single",
        params=params, headers=HEADERS, timeout=HTTP_TIMEOUT
    ) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise ValueError("Unexpected Google Translate response")
    translated = "".join(part[0] for part in data[0] if part and isinstance(part[0], str)).strip()
    if not translated:
        raise ValueError("Google Translate returned empty text")
    if len(re.findall(r"[A-Za-z]{3,}", text)) >= 3 and len(text) > 35 and not is_russian(translated):
        raise ValueError("Google Translate did not return Russian text")
    return translated

async def mymemory_translate(session, text):
    # Backup provider; its free endpoint has a short per-request text limit.
    chunks = [text[i:i + 450] for i in range(0, len(text), 450)]
    translated = []
    for chunk in chunks:
        params = {"q": chunk, "langpair": "en|ru"}
        async with session.get(
            "https://api.mymemory.translated.net/get",
            params=params, headers=HEADERS, timeout=HTTP_TIMEOUT
        ) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        result = data.get("responseData", {}).get("translatedText", "")
        result = html.unescape(result).strip()
        if not result or int(data.get("responseStatus", 0)) != 200:
            raise ValueError("MyMemory translation failed")
        translated.append(result)
    return " ".join(translated)

async def translate_ru(session, value):
    text = plain(value)
    if not text or not TRANSLATE or is_russian(text):
        return text
    errors = []
    for provider in (google_translate, mymemory_translate):
        try:
            result = await provider(session, text[:4000])
            if is_russian(result):
                return result
            errors.append(f"{provider.__name__}: result does not look Russian")
        except Exception as exc:
            errors.append(f"{provider.__name__}: {exc}")
    raise RuntimeError("Translation failed: " + "; ".join(errors))

def image_url(entry):
    candidates = []
    for item in entry.get("media_content", []) or []:
        if item.get("url"):
            candidates.append(item["url"])
    for item in entry.get("media_thumbnail", []) or []:
        if item.get("url"):
            candidates.append(item["url"])
    for item in entry.get("enclosures", []) or []:
        if item.get("href") and (item.get("type", "").startswith("image/") or re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", item["href"], re.I)):
            candidates.append(item["href"])
    contents = entry.get("content") or []
    content_text = contents[0].get("value", "") if contents else ""
    raw = entry.get("summary") or entry.get("description") or content_text
    match = re.search(r"""<img[^>]+src=["']([^"']+)""", str(raw), re.I)
    if match:
        candidates.append(match.group(1))
    for candidate in candidates:
        if candidate.startswith("//"):
            candidate = "https:" + candidate
        if candidate.startswith(("https://", "http://")):
            return candidate
    return None

async def page_image(session, link):
    try:
        async with session.get(link, headers=HEADERS, timeout=HTTP_TIMEOUT, allow_redirects=True) as response:
            if response.status >= 400:
                return None
            page = await response.text(errors="ignore")
        patterns = (
            r"""<meta[^>]+property=["']og:image["'][^>]+content=["']([^"']+)""",
            r"""<meta[^>]+content=["']([^"']+)["'][^>]+property=["']og:image["']""",
            r"""<meta[^>]+name=["']twitter:image["'][^>]+content=["']([^"']+)""",
        )
        for pattern in patterns:
            match = re.search(pattern, page, re.I)
            if match:
                candidate = urljoin(link, html.unescape(match.group(1)))
                if candidate.startswith(("https://", "http://")):
                    return candidate
    except Exception:
        log.debug("Could not extract article image: %s", link, exc_info=True)
    return None

def classify_anime(title, summary):
    text = (title + " " + summary).lower()
    if re.search(r"\b(manga|manhwa|manhua|comic|chapter|volume|serialization|mangaka)\b|манг|манхв|маньхв", text):
        return "📚 МАНГА", "#Манга"
    if re.search(r"\b(live.action|live action|adapted into a film|live.action film)\b|игров.*экранизац", text):
        return "🎥 ЭКРАНИЗАЦИЯ", "#Экранизация"
    if re.search(r"\b(film|movie|theatrical|box office)\b|полнометражн|фильм", text):
        return "🎬 АНИМЕ-ФИЛЬМ", "#АнимеФильм"
    if re.search(r"\b(trailer|teaser|pv\b|promo|new video|key visual)\b|трейлер|тизер|постер", text):
        return "🎞 ТРЕЙЛЕР ИЛИ ВИЗУАЛ", "#Трейлер"
    return "✨ АНИМЕ", "#Аниме"

def relevant_anime(title, summary):
    text = (title + " " + summary).strip()
    if ANIME_EXCLUDE.search(text):
        return False
    if not ANIME_INCLUDE.search(text):
        return False
    return bool(ANIME_STRONG.search(title) or ANIME_STRONG.search(summary))

async def format_anime_post(session, source, entry):
    original_title = plain(entry.get("title")) or "Новость об аниме"
    original_summary = plain(entry.get("summary") or entry.get("description"))
    title = await translate_ru(session, original_title)
    summary = await translate_ru(session, original_summary[:900]) if original_summary else ""
    if not summary:
        summary = "Появилась новая информация. Подробности — в оригинальном материале."
    category, hashtag = classify_anime(original_title, original_summary)
    title = html.escape(title[:180])
    summary = html.escape(summary[:480])
    link = html.escape(clean(entry.get("link", "")), quote=True)
    # Native Telegram editorial structure: short rubric, headline, concise lead,
    # topic hashtags, and a clearly attributed source link.
    caption = (
        f"<b>{category}</b>\n\n"
        f"<b>{title}</b>\n\n"
        f"{summary}\n\n"
        f"{hashtag} #Новости\n"
        f"<i>Источник: {html.escape(source)}</i> · <a href=\"{link}\">Подробнее</a>"
    )
    photo = image_url(entry)
    if not photo and link:
        photo = await page_image(session, clean(entry.get("link", "")))
    return caption, photo

async def format_gaming_post(session, source, entry):
    original_title = plain(entry.get("title")) or "Игровая новость"
    original_summary = plain(entry.get("summary") or entry.get("description"))
    title = await translate_ru(session, original_title)
    summary = await translate_ru(session, original_summary[:900]) if original_summary else "Подробности — в оригинальном материале."
    link = html.escape(clean(entry.get("link", "")), quote=True)
    caption = (
        f"<b>🎮 ИГРОВЫЕ НОВОСТИ</b>\n\n"
        f"<b>{html.escape(title[:220])}</b>\n\n"
        f"{html.escape(summary[:650])}\n\n"
        f"#Игры #Новости\n"
        f"<i>Источник: {html.escape(source)}</i> · <a href=\"{link}\">Подробнее</a>"
    )
    photo = image_url(entry)
    if not photo and link:
        photo = await page_image(session, clean(entry.get("link", "")))
    return caption, photo

async def poll(bot, key, session):
    if PAUSED[key]:
        return
    conn = db()
    try:
        posted_total = 0
        for source, feed_url in FEEDS[key]:
            if posted_total >= LIMIT:
                break
            try:
                feed = await asyncio.to_thread(feedparser.parse, feed_url)
                if getattr(feed, "bozo", False):
                    log.warning("RSS parse warning for %s: %s", source, getattr(feed, "bozo_exception", None))
                for entry in feed.entries:
                    link = clean(entry.get("link", ""))
                    if not link or conn.execute("SELECT 1 FROM seen WHERE url=?", (link,)).fetchone():
                        continue
                    title = plain(entry.get("title"))
                    summary = plain(entry.get("summary") or entry.get("description"))
                    if key == "anime" and not relevant_anime(title, summary):
                        # Record irrelevant items so they are not reconsidered forever.
                        conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (link, key, datetime.now(timezone.utc).isoformat()))
                        conn.commit()
                        continue
                    try:
                        if key == "anime":
                            caption, photo = await format_anime_post(session, source, entry)
                        else:
                            caption, photo = await format_gaming_post(session, source, entry)
                    except Exception:
                        # Do not silently publish English text when translation fails.
                        log.exception("Translation/formatting failed; skipping item: %s", link)
                        continue
                    try:
                        if photo:
                            try:
                                await bot.send_photo(CHANNELS[key], photo=photo, caption=caption[:1024])
                            except Exception:
                                log.exception("Photo could not be sent; using article preview")
                                await bot.send_message(CHANNELS[key], caption, disable_web_page_preview=False)
                        else:
                            await bot.send_message(CHANNELS[key], caption, disable_web_page_preview=False)
                    except Exception:
                        log.exception("Telegram publish failed: %s", link)
                        continue
                    conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (link, key, datetime.now(timezone.utc).isoformat()))
                    conn.commit()
                    posted_total += 1
                    if posted_total >= LIMIT:
                        break
            except Exception:
                log.exception("RSS source failed: %s", source)
    finally:
        conn.close()

async def worker(bot, session):
    while True:
        for key in ("anime", "gaming"):
            try:
                await poll(bot, key, session)
            except Exception:
                log.exception("Polling failed: %s", key)
        await asyncio.sleep(INTERVAL * 60)

def admin(message):
    return bool(message.from_user and message.from_user.id in ADMINS)

async def start(message):
    await message.answer(
        "NewsMuds: AniMuds публикует отобранные анонсы, даты премьер, трейлеры, новости манги и фильмов. "
        "Иностранные новости переводятся на русский; если перевод не удался, публикация пропускается."
    )

async def show_id(message):
    await message.answer("Твой Telegram ID: " + str(message.from_user.id if message.from_user else "неизвестен"))

async def sources(message):
    if not admin(message):
        return
    lines = ["AniMuds:"] + [f"• {name}: {url}" for name, url in FEEDS["anime"]] + ["", "GameMuds:"] + [f"• {name}: {url}" for name, url in FEEDS["gaming"]]
    await message.answer("\n".join(lines), disable_web_page_preview=True)

async def status(message):
    if admin(message):
        await message.answer(
            "AniMuds: " + ("пауза" if PAUSED["anime"] else "активен") +
            "\nGameMuds: " + ("пауза" if PAUSED["gaming"] else "активен") +
            "\nПеревод на русский: " + ("включён" if TRANSLATE else "выключен")
        )

async def pause(message):
    if not admin(message):
        return
    target = (message.text or "").partition(" ")[2].strip().lower() or "all"
    if target in ("anime", "animuds", "all"):
        PAUSED["anime"] = True
    if target in ("gaming", "gamemuds", "all"):
        PAUSED["gaming"] = True
    await message.answer("Пауза: " + target)

async def resume(message):
    if not admin(message):
        return
    target = (message.text or "").partition(" ")[2].strip().lower() or "all"
    if target in ("anime", "animuds", "all"):
        PAUSED["anime"] = False
    if target in ("gaming", "gamemuds", "all"):
        PAUSED["gaming"] = False
    await message.answer("Возобновлено: " + target)

async def testpost(message):
    if not admin(message):
        return
    target = (message.text or "").partition(" ")[2].strip().lower() or "all"
    targets = []
    if target in ("anime", "animuds", "all"):
        targets.append(("anime", "AniMuds"))
    if target in ("gaming", "gamemuds", "all"):
        targets.append(("gaming", "GameMuds"))
    if not targets:
        await message.answer("Использование: /testpost anime, /testpost gaming или /testpost all")
        return
    for key, label in targets:
        await message.bot.send_message(
            CHANNELS[key],
            "<b>ТЕСТОВАЯ ПУБЛИКАЦИЯ NEWSMUDS</b>\n\nБот подключён к каналу. Это проверочный пост — его можно удалить."
        )
    await message.answer("Тестовая публикация отправлена: " + ", ".join(label for _, label in targets))

async def test_translation(message):
    if not admin(message):
        return
    sample = "The second season of the anime has been officially announced. A new trailer reveals the October 2027 premiere."
    try:
        async with aiohttp.ClientSession() as session:
            result = await translate_ru(session, sample)
        await message.answer("<b>Проверка перевода:</b>\n" + html.escape(result))
    except Exception as exc:
        log.exception("Translation test failed")
        await message.answer("Перевод сейчас не работает: " + html.escape(str(exc))[:700])

async def health(_):
    return web.json_response({"status": "ok", "bot_configured": bool(TOKEN), "translation_enabled": TRANSLATE})

async def main():
    db().close()
    app = web.Application()
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080"))).start()
    if not TOKEN:
        log.warning("BOT_TOKEN missing; health-only mode")
        await asyncio.Event().wait()
        return
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = Dispatcher()
    dispatcher.message.register(start, Command("start"))
    dispatcher.message.register(show_id, Command("id"))
    dispatcher.message.register(status, Command("status"))
    dispatcher.message.register(pause, Command("pause"))
    dispatcher.message.register(resume, Command("resume"))
    dispatcher.message.register(sources, Command("sources"))
    dispatcher.message.register(testpost, Command("testpost"))
    dispatcher.message.register(test_translation, Command("testtranslation"))
    async with aiohttp.ClientSession() as session:
        task = asyncio.create_task(worker(bot, session))
        try:
            await dispatcher.start_polling(bot)
        finally:
            task.cancel()
            await bot.session.close()
            await runner.cleanup()

if __name__ == "__main__":
    asyncio.run(main())
