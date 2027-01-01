import asyncio
import difflib
import html
import hashlib
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit, urlunsplit, urljoin
from html.parser import HTMLParser

import aiohttp
from contextlib import closing
import feedparser
import trafilatura
from app.editorial import review_story, translate_to_russian, configured as editorial_ai_configured, provider_available as editorial_provider_available, MIN_AUTO_PUBLISH_SCORE
from app.rubrics import classify_game_rubric, is_anniversary_material
from app.quality import off_topic_title, author_bio, complete_lead, usable_editorial, same_headline, prepare_history, count_today, reserve_publication, urgent_candidate, verified_urgent, reserve_urgent_review
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiohttp import web

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("newsmuds")

TOKEN = os.getenv("BOT_TOKEN", "")
ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
CHANNELS = {"anime": os.getenv("ANIME_CHANNEL", "@animuds"), "gaming": os.getenv("GAMING_CHANNEL", "@gamemuds")}
DB = os.getenv("DATABASE_PATH", "/data/news.db")
POLL_INTERVAL = max(5, int(os.getenv("POLL_INTERVAL_MINUTES", "10")))
POST_INTERVAL = max(1, int(os.getenv("POST_INTERVAL_MINUTES", "2")))
MAX_PER_FEED = max(3, int(os.getenv("MAX_POSTS_PER_FEED", "12")))
MAX_EDITORIAL_REVIEWS_PER_CYCLE = max(1, int(os.getenv("MAX_EDITORIAL_REVIEWS_PER_CYCLE", "5")))
DAILY_CAP = max(1, min(12, int(os.getenv("DAILY_EDITORIAL_CAP", "6"))))
QUALITY_SCORE = max(MIN_AUTO_PUBLISH_SCORE, 70)
URGENT_POLL = max(15,min(60,int(os.getenv("URGENT_POLL_INTERVAL_MINUTES","30"))))
URGENT_EXTRA = max(0,min(2,int(os.getenv("URGENT_EXTRA_POSTS","2"))))
URGENT_REVIEW_BUDGET = max(1,min(6,int(os.getenv("URGENT_DAILY_REVIEW_BUDGET","4"))))
URGENT_SOURCES = {"anime":{"Anime News Network","Anime Corner","Crunchyroll News","MyAnimeList","AnimeAnime.jp (日本語)"},"gaming":{"Steam","Gematsu","IGN Games","Video Games Chronicle","Xbox Wire","PlayStation Blog"}}
TRANSLATE = os.getenv("TRANSLATE_TO_RUSSIAN", "true").lower() not in ("0", "false", "no")
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=25, connect=10)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; NewsMuds/1.0; +https://github.com/Teokyy/apex-bot22)"}
PAUSED = {"anime": False, "gaming": False}
SHIKIMORI_POPULARITY_THRESHOLD = max(1, int(os.getenv("SHIKIMORI_POPULARITY_THRESHOLD", "500")))
SHIKIMORI_RECOMMEND_SCORE = min(10.0, max(0.0, float(os.getenv("SHIKIMORI_RECOMMEND_SCORE", "7.5"))))
SHIKIMORI_CACHE = {}
STEAM_CACHE = {}
STEAM_RECOMMEND_PERCENT = max(0, min(100, int(os.getenv("STEAM_RECOMMEND_PERCENT", "85"))))
STEAM_POPULARITY_REVIEW_THRESHOLD = max(1, int(os.getenv("STEAM_POPULARITY_REVIEW_THRESHOLD", "5000")))
EDITORIAL_TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Yekaterinburg"))
GENRE_DIGEST_HOUR = max(0, min(23, int(os.getenv("GENRE_DIGEST_HOUR", "12"))))
GENRE_DIGEST_MINUTE = max(0, min(59, int(os.getenv("GENRE_DIGEST_MINUTE", "0"))))
GENRE_DIGEST_MIN_SCORE = float(os.getenv("GENRE_DIGEST_MIN_SCORE", "8.0"))
GENRE_ROTATION_DAYS = 3
GENRE_ROTATION = [
    ("Исекай", "Isekai", "#АнимеИсекай"),
    ("Ужасы", "Horror", "#АнимеХоррор"),
    ("Романтика", "Romance", "#АнимеРомантика"),
    ("Фэнтези", "Fantasy", "#АнимеФэнтези"),
    ("Повседневность", "Slice of Life", "#АнимеПовседневность"),
    ("Детектив", "Mystery", "#АнимеДетектив"),
    ("Научная фантастика", "Sci-Fi", "#АнимеФантастика"),
    ("Психология", "Psychological", "#АнимеПсихология"),
    ("Приключения", "Adventure", "#АнимеПриключения"),
    ("Комедия", "Comedy", "#АнимеКомедия"),
    ("Драма", "Drama", "#АнимеДрама"),
    ("Триллер", "Thriller", "#АнимеТриллер"),
    ("Экшен", "Action", "#АнимеЭкшен"),
    ("Сверхъестественное", "Supernatural", "#АнимеМистика"),
    ("Меха", "Mecha", "#АнимеМеха"),
    ("Спорт", "Sports", "#АнимеСпорт"),
    ("Музыка и айдолы", "Music", "#АнимеМузыка"),
    ("Историческое", "Historical", "#АнимеИстория"),
    ("Боевые искусства", "Martial Arts", "#АнимеБоевыеИскусства"),
    ("Махо-сёдзё", "Mahou Shoujo", "#АнимеМахоСёдзё"),
    ("Школа", "School", "#АнимеШкола"),
    ("Военное", "Military", "#АнимеВоенное"),
]

FEEDS = {
    "anime": [
        ("Anime News Network", "https://www.animenewsnetwork.com/news/rss.xml?ann-edition=w"),
        ("MyAnimeList", "https://myanimelist.net/rss/news.xml"),
        ("Anime Corner", "https://animecorner.me/feed/"),
        # Japanese-language anime and manga news
        ("AnimeAnime.jp (日本語)", "https://animeanime.jp/rss/index.rdf"),
        ("Crunchyroll News", "https://cr-news-api-service.prd.crunchyrollsvc.com/v1/en-US/rss"),
        ("Tokyo Otaku Mode", "https://otakumode.com/news/feed"),
        ("Otaku News (World)", "https://www.otakunews.com/rss/rss.xml"),
        ("Anime UK News", "https://animeuknews.net/feed/"),
        ("Anime Herald", "https://animeherald.com/feed/"),
        ("AnimeHunch", "https://animehunch.com/feed/"),
        ("Anime Trending", "https://anitrendz.net/news/feed/"),
        ("UK Anime Network", "https://uk-anime.net/ukarss"),
        ("The Anime Daily", "https://www.theanimedaily.com/feed/"),
        ("All the Anime", "https://blog.alltheanime.com/feed/"),
        ("Honey's Anime", "https://honeysanime.com/feed/"),
        ("AnimeNation", "https://www.animenation.net/blog/feed/"),
        ("Otaku USA Magazine", "https://otakuusamagazine.com/feed/"),
        ("Anime News Network - Industry", "https://www.animenewsnetwork.com/news/rss.xml"),
        ("J-List News", "https://blog.jlist.com/feed/"),
        ("SoraNews24", "https://soranews24.com/feed/"),
    ],
    "gaming": [
        ("Gematsu", "https://www.gematsu.com/feed"),
        ("PC Gamer", "https://www.pcgamer.com/rss/"),
        ("Steam", "https://store.steampowered.com/feeds/news.xml"),
        ("IGN Games", "https://feeds.feedburner.com/ign/games-all"),
        ("GameSpot News", "https://www.gamespot.com/feeds/news/"),
        ("Kotaku", "https://kotaku.com/rss"),
        ("Polygon", "https://www.polygon.com/rss/index.xml"),
        ("Eurogamer", "https://www.eurogamer.net/feed"),
        ("Rock Paper Shotgun", "https://www.rockpapershotgun.com/feed"),
        ("Video Games Chronicle", "https://www.videogameschronicle.com/feed/"),
        ("GamesIndustry.biz", "https://gamesindustry.biz/feed"),
        ("GamesRadar+", "https://www.gamesradar.com/feeds.xml"),
        ("Siliconera", "https://www.siliconera.com/feed/"),
        ("Destructoid", "https://www.destructoid.com/feed/"),
        ("Nintendo Life", "https://www.nintendolife.com/feeds/latest"),
        ("Push Square", "https://www.pushsquare.com/feeds/latest"),
        ("Ars Technica Gaming", "https://feeds.arstechnica.com/arstechnica/gaming/"),
        ("GamingOnLinux", "https://gamingonlinux.com/article_rss.php"),
        ("Xbox Wire", "https://news.xbox.com/en-us/feed/"),
        ("Game Developer", "https://www.gamedeveloper.com/rss.xml"),
        # PC hardware, chips, GPUs and practical PC-building coverage
        ("Tom's Hardware", "https://www.tomshardware.com/feeds/all"),
        ("TechPowerUp", "https://www.techpowerup.com/rss/news"),
        ("TechSpot", "https://www.techspot.com/backend.xml"),
        ("Wccftech", "https://wccftech.com/feed/"),
        ("The Verge - Gaming", "https://www.theverge.com/rss/games/index.xml"),
        ("PlayStation Blog", "https://blog.playstation.com/feed/"),
        ("Nintendo Everything", "https://nintendoeverything.com/feed/"),
        ("Gematsu - Japanese releases", "https://www.gematsu.com/feed"),
        ("MMORPG.com", "https://www.mmorpg.com/rss"),
        ("Game Rant", "https://gamerant.com/feed/"),
        ("TechRadar Gaming", "https://www.techradar.com/feeds/tag/gaming"),
        ("Overclock3D", "https://overclock3d.net/feed/"),
        ("AnandTech", "https://www.anandtech.com/rss/"),
        ("ServeTheHome", "https://www.servethehome.com/feed/"),
        ("Phoronix", "https://www.phoronix.com/rss.php"),
    ],
}
ANIME_INCLUDE = re.compile(r"\b(anime|manga|manhwa|manhua|tv anime|anime film|anime movie|season\s*[2-9]|[2-9](?:nd|rd|th)\s+season|release date|airs|airing|debut|trailer|teaser|pv\b|promo|new video|cast|staff|visual|key visual|theme song|opening theme|ending theme|final chapter|serialization|serialized|manga creator|hiatus|returns to|resumes|volume \d+|film reveals|movie reveals)\b|announc\w*|adapt\w*|premier\w*|アニメ|漫画|マンガ|放送|公開|発表|制作|第[二三四五六七八九十0-9]+期|予告|キャスト|声優|ビジュアル|主題歌|最終回|連載|休載|再開", re.I)
ANIME_EXCLUDE = re.compile(r"\b(review|reviews|episode \d+|recap|impressions|figure|figures|merch|merchandise|collaboration cafe|giveaway|sale|discount|ranking|poll|survey|gameplay|video game|mobile game|game launches|cosplay|fan art|fanart|advertisement|sponsored|box set|blu-ray sale|dvd sale|soundtrack release)\b|グッズ|フィギュア|発売|プレゼント|キャンペーン|コラボカフェ|コスプレ|ランキング|アンケート|セール", re.I)
ANIME_STRONG = re.compile(r"\b(new season|season\s*[2-9]|[2-9](?:nd|rd|th)\s+season|gets a tv anime|anime adaptation|adaptation|release date|debut|trailer|teaser|new video|cast|staff|key visual|anime film|anime movie|final chapter|manga returns|resumes serialization)\b|announc\w*|adapt\w*|premier\w*|アニメ|漫画|マンガ|放送|公開|発表|制作|第[二三四五六七八九十0-9]+期|予告|キャスト|声優|ビジュアル|主題歌|最終回|連載|休載|再開", re.I)
GAME_INCLUDE = re.compile(r"\b(game|gaming|videogame|video game|pc game|console|playstation|xbox|nintendo|steam|epic games|developer|publisher|studio|esports|tournament|gpu|graphics card|video card|cpu|processor|chip|semiconductor|nvidia|amd|intel|geforce|radeon|ryzen|rtx|motherboard|gaming pc|pc build)\b|игр|гейм|разработчик|издател|студи|киберспорт|турнир|видеокарт|процессор|чип|сборк.{0,10}пк", re.I)
GAME_OPINION = re.compile(r"\b(opinion|editorial|commentary|my take|what if|why i think|i think|we think|hot take|review|reviews|first impressions|impressions|rumou?r roundup|weekly recap|roundup|top \d+|best of|buying guide|guide|walkthrough)\b|мнение|колонк|автор считает|я считаю|мы считаем|почему я думаю|первые впечатления|обзор|подборка лучших|топ\s*\d+", re.I)
GAME_EXCLUDE = re.compile(r"\b(hotfix|minor update|driver update|coupon)\b", re.I)
GAME_HARDWARE = re.compile(r"\b(gpu|graphics card|video card|cpu|processor|chip|chipset|semiconductor|nvidia|amd|intel|qualcomm|arm|radeon|geforce|ryzen|ddr[4-6]|gddr[6-7]|vram|dram|ssd|pcie|motherboard|desktop pc|gaming pc|pc build|cooling|power supply|psu|monitor|oled|rtx\s?\d{3,4}|rx\s?\d{3,4})\b|видеокарт|процессор|чипсет|чип\b|полупроводник|оперативн.{0,12}памят|видеопамят|сборк.{0,12}пк|игров.{0,12}пк|материнск.{0,12}плат|накопител|блок питания|охлажден|монитор", re.I)
GAME_HARDWARE_EVENT = re.compile(r"\b(launch|launches|announc\w*|unveil\w*|release|released|availability|price|pricing|specs?|specification|production|mass production|shipment|shortage|supply|roadmap|architecture|fabrication|process node|performance|power consumption|recall|discontinue|discontinued|benchmark results)\b|анонс|представил|выпустил|поступил в продаж|цена|стоимост|характеристик|спецификац|производств|поставк|дефицит|дорожа|архитектур|техпроцесс|производительност|энергопотреблен", re.I)

GAME_STUDIOS = re.compile(r"\b(rockstar games?|rockstar north|cd projekt red|cdpr|fromsoftware|from software|naughty dog|santa monica studio|kojima productions|valve|larian studios?|bethesda|id software|capcom|square enix|bandai namco|sucker punch|insomniac games?|remedy entertainment|remedy|obsidian entertainment|blizzard entertainment|respawn entertainment|respawn|supergiant games?|team cherry|mihoyo|hoyoverse|tencent|nintendo|sony interactive|playstation studios|xbox game studios|ubisoft|electronic arts|ea sports|activision|bungie|io interactive|paradox interactive|sega)\b", re.I)
GAME_FRANCHISES = re.compile(r"\b(gta|grand theft auto|red dead redemption|the witcher|cyberpunk 2077|elden ring|dark souls|bloodborne|sekiro|baldur'?s gate|divinity original sin|half.life|portal|counter.strike|dota 2|the elder scrolls|fallout|doom|wolfenstein|resident evil|silent hill|monster hunter|final fantasy|kingdom hearts|dragon quest|metal gear|death stranding|god of war|the last of us|uncharted|marvel'?s spider.man|marvel'?s iron man|iron man|tony stark|ghost of tsushima|horizon|assassin'?s creed|far cry|watch dogs|mass effect|dragon age|diablo|overwatch|starcraft|world of warcraft|call of duty|battlefield|forza|halo|gears of war|zelda|the legend of zelda|super mario|pokemon|minecraft|fortnite|valorant|league of legends|apex legends|hades|hollow knight|silksong|stardew valley|arc raiders|kingdom come|civilization|total war|persona|yakuza|like a dragon)\b", re.I)
GAME_MAJOR_EVENT = re.compile(r"\b(announc\w*|reveal\w*|unveil\w*|release date|launch\w*|premiere|out now|available now|early access|major update|expansion|dlc|trailer|teaser|gameplay reveal|new game|remake|remaster|sequel|world premiere|showcase|acquisition|shut down|shutdown|delayed|layoffs?|cancell?ed|development|production|partnership|record.?breaking|million copies|sales milestone|free to keep|free game|giveaway|free weekend)\b|анонс|представил|показал|трейлер|дата выхода|релиз|перенес|отмен|закры|увольнен|продаж|миллион|дополнени|ремейк|ремастер|сиквел|раздач|бесплатн|стример|блогер|подкаст|интервью|вирусн|спидран|косплей|цен[аыу]|стоимост", re.I)
STORE_SOURCES = [
    ("Epic Games Store — текущие бесплатные игры", "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"),
    ("Steam — специальные предложения", "https://store.steampowered.com/api/featuredcategories/?cc=ru&l=russian"),
]
STEAM_BIG_DISCOUNT = max(70, min(95, int(os.getenv("STEAM_BIG_DISCOUNT", "80"))))

_DB_SCHEMA_READY = False

def db():
    global _DB_SCHEMA_READY
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=1)
    # Never block the asyncio workers for 30 seconds; transactions below are short.
    conn.execute("PRAGMA busy_timeout=1000")
    if _DB_SCHEMA_READY:
        return conn
    # WAL mode is persistent; configure it once rather than on every connection.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS seen (url TEXT PRIMARY KEY, channel TEXT, posted TEXT)")
    conn.execute("""CREATE TABLE IF NOT EXISTS queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE NOT NULL, channel TEXT NOT NULL,
        caption TEXT NOT NULL, photo TEXT, score INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL, tags TEXT, source TEXT, published_at TEXT,
        created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', posted_at TEXT,
        full_text TEXT NOT NULL DEFAULT '',
        editorial_tier TEXT NOT NULL DEFAULT '',
        content_type TEXT NOT NULL DEFAULT '',
        rubric TEXT NOT NULL DEFAULT '',
        editorial_reason TEXT NOT NULL DEFAULT '',
        editorial_confidence REAL NOT NULL DEFAULT 0,
        original_title TEXT NOT NULL DEFAULT ''
    )""")
    queue_columns = {row[1] for row in conn.execute("PRAGMA table_info(queue)").fetchall()}
    if "original_title" not in queue_columns:
        conn.execute("ALTER TABLE queue ADD COLUMN original_title TEXT NOT NULL DEFAULT ''")
    if "posted_at" not in queue_columns:
        conn.execute("ALTER TABLE queue ADD COLUMN posted_at TEXT")
    if "full_text" not in queue_columns:
        conn.execute("ALTER TABLE queue ADD COLUMN full_text TEXT NOT NULL DEFAULT ''")
    for column, definition in {
        "editorial_tier": "TEXT NOT NULL DEFAULT ''",
        "content_type": "TEXT NOT NULL DEFAULT ''",
        "rubric": "TEXT NOT NULL DEFAULT ''",
        "editorial_reason": "TEXT NOT NULL DEFAULT ''",
        "editorial_confidence": "REAL NOT NULL DEFAULT 0",
        "quality_version": "INTEGER NOT NULL DEFAULT 0",
        "urgent": "INTEGER NOT NULL DEFAULT 0",
    }.items():
        if column not in queue_columns:
            conn.execute(f"ALTER TABLE queue ADD COLUMN {column} {definition}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_queue_pending ON queue(status, score DESC, created_at ASC)")
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("""CREATE TABLE IF NOT EXISTS discord_mirrors (
        fingerprint TEXT PRIMARY KEY, channel TEXT NOT NULL, status TEXT NOT NULL,
        created_at TEXT NOT NULL, sent_at TEXT, error TEXT NOT NULL DEFAULT ''
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS genre_digest_history (
        anime_id INTEGER PRIMARY KEY, genre TEXT NOT NULL, section TEXT NOT NULL,
        published_at TEXT NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_genre_digest_history ON genre_digest_history(section, published_at)")
    prepare_history(conn)
    # Hold the old auto-publish backlog for review; do not delete any row.
    conn.execute("UPDATE queue SET status='review' WHERE status='pending' AND quality_version=0 AND caption NOT LIKE '%РАЗДАЧА ИГРЫ%' AND caption NOT LIKE '%БОЛЬШАЯ СКИДКА%'")
    conn.commit()
    _DB_SCHEMA_READY = True
    return conn

def setting(conn, key, default):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else str(default)


async def telegraph_request(session, method, payload):
    endpoint = f"https://api.telegra.ph/{method}"
    async with session.post(endpoint, json=payload, timeout=HTTP_TIMEOUT) as response:
        data = await response.json(content_type=None)
        if response.status != 200 or not data.get("ok"):
            raise RuntimeError(f"Telegraph {method} failed: {data}")
        return data["result"]


async def create_telegraph_article(session, title, channel, full_text, source_url="", photo_url="", subtitle=""):
    """Create a readable Telegraph article while preserving paragraphs and complete sentences."""
    conn = db()
    try:
        token = setting(conn, "telegraph_access_token", "")
        if not token:
            account = await telegraph_request(session, "createAccount", {
                "short_name": "NewsMuds",
                "author_name": "NewsMuds",
                "author_url": "https://t.me/animuds" if channel == "anime" else "https://t.me/gamemuds"
            })
            token = account["access_token"]
            set_setting(conn, "telegraph_access_token", token)
            conn.commit()
    finally:
        conn.close()

    nodes = []
    if photo_url and photo_url.startswith("https://"):
        nodes.append({"tag": "figure", "children": [
            {"tag": "img", "attrs": {"src": photo_url}}
        ]})
    nodes.append({"tag": "p", "attrs": {"class": "caption"}, "children": [
        {"tag": "strong", "children": ["NewsMuds · " + ("AniMuds" if channel == "anime" else "GameMuds")]}
    ]})
    if subtitle:
        nodes.append({"tag": "p", "children": [{"tag": "em", "children": [plain(subtitle)[:350]]}]})
    nodes.append({"tag": "hr"})
    # Keep paragraph boundaries; plain() intentionally collapses whitespace and is unsuitable here.
    raw_text = html.unescape(str(full_text or ""))
    raw_text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_text, flags=re.I | re.S)
    raw_text = re.sub(r"</(p|div|section|article|h[1-6]|li|blockquote)>", "\n\n", raw_text, flags=re.I)
    raw_text = re.sub(r"<br\s*/?>", "\n", raw_text, flags=re.I)
    raw_text = re.sub(r"<[^>]+>", " ", raw_text)
    raw_text = html.unescape(raw_text)
    paragraphs = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n|\n", raw_text) if p.strip()]
    if not paragraphs:
        paragraphs = [plain(full_text)]
    for paragraph in paragraphs:
        # Split long blocks on sentence boundaries instead of cutting mid-thought.
        while len(paragraph) > 1800:
            cut = max(paragraph.rfind(". ", 0, 1700), paragraph.rfind("! ", 0, 1700), paragraph.rfind("? ", 0, 1700))
            if cut < 700:
                cut = paragraph.rfind(" ", 0, 1700)
            if cut < 1:
                cut = 1700
            piece = paragraph[:cut + (1 if paragraph[cut:cut+1] in ".!?" else 0)].strip()
            if piece:
                nodes.append({"tag": "p", "children": [piece]})
            paragraph = paragraph[len(piece):].strip()
        if paragraph:
            nodes.append({"tag": "p", "children": [paragraph]})
    if source_url and source_url.startswith("http"):
        nodes.append({"tag": "hr"})
        nodes.append({"tag": "p", "children": [
            {"tag": "strong", "children": ["Первоисточник: "]},
            {"tag": "a", "attrs": {"href": source_url}, "children": ["открыть оригинальную публикацию"]}
        ]})
    nodes.append({"tag": "p", "children": [
        {"tag": "a", "attrs": {"href": "https://discord.gg/7jmdjDprM"}, "children": ["💬 Discord · присоединиться к сообществу"]}
    ]})
    result = await telegraph_request(session, "createPage", {
        "access_token": token,
        "title": title[:256],
        "author_name": "NewsMuds",
        "author_url": "https://t.me/animuds" if channel == "anime" else "https://t.me/gamemuds",
        "content": nodes,
        "return_content": False
    })
    return result["url"]

def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    conn.commit()

def clean(url):
    p = urlsplit((url or "").strip())
    query = "&".join(part for part in p.query.split("&") if part and not part.lower().startswith(("utm_", "fbclid=", "gclid=")))
    return urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), query, ""))

def plain(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", value, flags=re.I | re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()

def is_russian(text):
    # Japanese kana/kanji must never be mistaken for an already-translated title.
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", text or ""):
        return False
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", text or "")
    if not letters:
        return True
    cyr_chars = [ch for ch in letters if ch.lower() in "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"]
    cyr_words = re.findall(r"[А-Яа-яЁё]{2,}", text or "")
    # Headlines often preserve Latin-script game/franchise names. Accept a
    # clearly Russian sentence with several Russian words even when names remain Latin.
    return len(cyr_words) >= 2 and len(cyr_chars) / len(letters) >= 0.30

async def google_translate(session, text):
    source_language = "ja" if re.search(r"[\u3040-\u30ff]", text or "") else "en" if re.search(r"[A-Za-z]", text or "") else "auto"
    params = {"client": "gtx", "sl": source_language, "tl": "ru", "dt": "t", "q": text}
    async with session.get("https://translate.googleapis.com/translate_a/single", params=params, headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise ValueError("Unexpected Google Translate response")
    translated = "".join(part[0] for part in data[0] if part and isinstance(part[0], str)).strip()
    if not translated or (len(text) > 35 and not is_russian(translated)):
        raise ValueError("Google Translate did not return Russian text")
    return translated

def mymemory_source_language(text):
    # MyMemory requires an explicit source language. Detect scripts where possible;
    # use English only as a fallback for Latin-script sources.
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh-CN"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u0600-\u06ff]", text):
        return "ar"
    if re.search(r"[\u0400-\u04ff]", text):
        return "ru"
    return "en"

def split_utf8_chunks(text, max_bytes=450):
    chunks, current = [], ""
    for word in text.split():
        candidate = (current + " " + word).strip()
        if len(candidate.encode("utf-8")) <= max_bytes:
            current = candidate
            continue
        if current:
            chunks.append(current)
        piece = ""
        for char in word:
            if len((piece + char).encode("utf-8")) > max_bytes:
                chunks.append(piece)
                piece = char
            else:
                piece += char
        current = piece
    if current:
        chunks.append(current)
    return chunks

async def mymemory_translate(session, text):
    source_lang = mymemory_source_language(text)
    chunks = split_utf8_chunks(text)
    result = []
    for chunk in chunks:
        async with session.get("https://api.mymemory.translated.net/get", params={"q": chunk, "langpair": f"{source_lang}|ru"}, headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        status = int(data.get("responseStatus", 0))
        translated = html.unescape(data.get("responseData", {}).get("translatedText", "")).strip()
        details = str(data.get("responseDetails") or translated).upper()
        if status != 200 or not translated or "INVALID SOURCE LANGUAGE" in details or "PLEASE SELECT TWO DISTINCT LANGUAGES" in details:
            raise ValueError("MyMemory translation failed: " + details[:180])
        result.append(translated)
    return " ".join(result)

_TRANSLATION_CACHE = {}
_TRANSLATION_PROVIDER_COOLDOWN = {}
PROVIDER_RATE_LIMIT_COOLDOWN_SECONDS = max(300, int(os.getenv("PROVIDER_RATE_LIMIT_COOLDOWN_SECONDS", "1800")))
_TRANSLATION_SEMAPHORE = asyncio.Semaphore(2)

async def translate_ru(session, value):
    text = plain(value)
    if not text or not TRANSLATE or is_russian(text):
        return text
    cache_key = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cached = _TRANSLATION_CACHE.get(cache_key)
    if cached:
        return cached
    # Keep provider traffic bounded and reuse successful translations across
    # title/summary/article processing and subsequent collection cycles.
    async with _TRANSLATION_SEMAPHORE:
        cached = _TRANSLATION_CACHE.get(cache_key)
        if cached:
            return cached
        errors = []
        now = asyncio.get_running_loop().time()
        for provider in (google_translate, mymemory_translate):
            provider_name = provider.__name__
            if _TRANSLATION_PROVIDER_COOLDOWN.get(provider_name, 0) > now:
                errors.append(provider_name + ": temporarily paused after rate limit")
                continue
            try:
                result = await provider(session, text[:4000])
                if is_russian(result):
                    if len(_TRANSLATION_CACHE) >= 2000:
                        _TRANSLATION_CACHE.clear()
                    _TRANSLATION_CACHE[cache_key] = result
                    return result
                errors.append(provider_name + ": non-Russian result")
            except Exception as exc:
                message = str(exc)
                errors.append(provider_name + ": " + message)
                if "429" in message or "Too Many Requests" in message or "quota" in message.lower():
                    _TRANSLATION_PROVIDER_COOLDOWN[provider_name] = now + PROVIDER_RATE_LIMIT_COOLDOWN_SECONDS
                    log.warning("%s paused after rate limiting", provider_name)
        # AI fallback is deliberately inside the same semaphore.
        try:
            translated = await translate_to_russian(session, text[:5000])
            if is_russian(translated):
                if len(_TRANSLATION_CACHE) >= 2000:
                    _TRANSLATION_CACHE.clear()
                _TRANSLATION_CACHE[cache_key] = translated
                return translated
            errors.append("AI translation: non-Russian result")
        except Exception as exc:
            errors.append("AI translation: " + str(exc))
        log.warning("Translation unavailable: %s", "; ".join(errors)[:700])
        return text

async def translate_ru_required(session, value, *, context=""):
    """Never let untranslated source text leak into the Russian channels."""
    original = plain(value)
    if not original:
        return ""
    translated = await translate_ru(session, original)
    if not is_russian(translated):
        raise ValueError(f"Russian translation unavailable for {context or 'content'}")
    return translated


def image_url(entry):
    candidates = []
    for group in ("media_content", "media_thumbnail"):
        for item in entry.get(group, []) or []:
            if item.get("url"): candidates.append(item["url"])
    for item in entry.get("enclosures", []) or []:
        if item.get("href") and (item.get("type", "").startswith("image/") or re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", item["href"], re.I)):
            candidates.append(item["href"])
    contents = entry.get("content") or []
    raw = entry.get("summary") or entry.get("description") or (contents[0].get("value", "") if contents else "")
    match = re.search(r"""<img[^>]+src=["']([^"']+)""", str(raw), re.I)
    if match: candidates.append(match.group(1))
    for candidate in candidates:
        if candidate.startswith("//"): candidate = "https:" + candidate
        if candidate.startswith(("https://", "http://")): return candidate
    return None

class ArticleTextParser(HTMLParser):
    """Extract paragraphs only from the actual article/main body, excluding page chrome and ads."""
    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form"}
    SKIP_CLASS = re.compile(
        r"cookie|consent|newsletter|subscribe|advert|social|related|breadcrumb|menu|"
        r"promo|sponsor|sidebar|recommend|popular|signup|sign-up|email|widget|footer|header|"
        r"marketing|campaign|contest|giveaway|shop|shopping|deal|offer|mailing|popup|modal",
        re.I,
    )
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.skip_depth = 0
        self.article_depth = 0
        self.parts = []
        self.current = []
        self.current_tag = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class", "") + " " + attrs.get("id", "")).lower()
        skip = tag in self.SKIP_TAGS or bool(self.SKIP_CLASS.search(classes))
        is_article = tag in ("article", "main")
        if tag not in self.VOID_TAGS:
            self.stack.append((tag, skip, is_article))
        if skip:
            self.skip_depth += 1
        if is_article:
            self.article_depth += 1
        # Some publishers (and many RSS-linked landing pages) omit semantic
        # <article>/<main> wrappers. Capture ordinary paragraphs as a fallback;
        # known navigation, footer, promo and sidebar containers remain excluded.
        if not self.skip_depth and tag in ("p", "h1", "h2", "h3", "li", "blockquote"):
            self.current = []
            self.current_tag = tag

    def handle_endtag(self, tag):
        match_index = next((i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i][0] == tag), None)
        if match_index is not None:
            closing = self.stack[match_index:]
            self.stack = self.stack[:match_index]
            for _tag, was_skip, was_article in reversed(closing):
                if was_skip:
                    self.skip_depth = max(0, self.skip_depth - 1)
                if was_article:
                    self.article_depth = max(0, self.article_depth - 1)
        if tag in ("p", "h1", "h2", "h3", "li", "blockquote") and self.current_tag == tag:
            value = re.sub(r"\s+", " ", " ".join(self.current)).strip()
            if len(value) >= 45:
                self.parts.append((value, self.article_depth > 0))
            self.current = []
            self.current_tag = None

    def handle_data(self, data):
        if not self.skip_depth and self.current_tag and data.strip():
            self.current.append(data.strip())


PROMO_TEXT = re.compile(
    r"subscribe|newsletter|email address|enter your email|sign up|sign-up|"
    r"latest news.*inbox|weekly newsletter|turn off.*any time|you can unsubscribe|"
    r"read more stories|deals on gaming|gaming equipment|shopping deals|"
    r"earn badges|join our club|fast access|подпис.*рассыл|введите.*почт|"
    r"получайте последние новости|скид.*оборудован|вступите в клуб|"
    r"demonstrate your website|best deals on gaming|gaming equipment.*important|"
    r"get the latest news.*email|enter your email address|sign up for our newsletter|"
    r"введите свой адрес электронной почты|получайте последние новости.*почтовый ящик",
    re.I,
)

# Author biographies frequently appear before the article body in publisher pages.
# They are not editorial content and must never be translated/published as part of a story.
AUTHOR_BIO_TEXT = re.compile(
    r"\b(?:joined (?:us|the team|techradar)|prior to joining|before joining|"
    r"has worked as|worked as (?:an? )?(?:editor|writer|journalist)|"
    r"has written for|his work has appeared|her work has appeared|"
    r"freelance writer|qualified (?:landscape|garden) designer|"
    r"career in (?:games|gaming|journalism)|years of experience in|"
    r"editorial team for more than|previously worked at)\b|"
    r"\b(?:присоединился к нам|до прихода в|до того как присоединиться|"
    r"работал редактором|работала редактором|опубликовал работы на|"
    r"авторские статьи в|квалифицированный дизайнер|опыт работы в игровой журналистике)\b",
    re.I,
)

def is_author_bio(paragraph):
    text = plain(paragraph)
    if AUTHOR_BIO_TEXT.search(text) or author_bio(text):
        return True
    # Short author-card paragraphs often list several previous publications/employers.
    career_terms = len(re.findall(
        r"\b(?:editor|writer|journalist|freelance|worked|published|career|experience|"
        r"редактор|автор|журналист|фриланс|работал|публикац|опыт)\w*\b",
        text, re.I
    ))
    return len(text) > 180 and career_terms >= 3


def article_text_matches_title(title, text_value):
    """Reject unrelated boilerplate without requiring two exact title tokens."""
    title_words = {
        word for word in re.findall(r"[a-zа-яё0-9]{3,}", plain(title).casefold())
        if word not in {"the", "and", "for", "with", "from", "this", "that", "game", "anime",
                        "new", "official", "announced", "reveals", "revealed", "gets"}
    }
    body_words = set(re.findall(r"[a-zа-яё0-9]{3,}", plain(text_value).casefold()))
    if not title_words:
        return len(text_value) >= 450
    overlap = len(title_words & body_words)
    # Require two distinctive title words when possible, not a stray mention in an author bio.
    return overlap >= min(2, len(title_words))

async def fetch_article_text(session, link, title=""):
    """Read relevant article paragraphs only; reject newsletter, ad and unrelated page text."""
    try:
        async with session.get(link, headers=HEADERS, timeout=HTTP_TIMEOUT, allow_redirects=True) as response:
            if response.status >= 400:
                return ""
            page = await response.text(errors="ignore")
        # Trafilatura understands publisher-specific article structure and is
        # more reliable than scraping every paragraph from the whole page.
        extracted = trafilatura.extract(
            page, include_comments=False, include_tables=False,
            favor_precision=True, deduplicate=True,
        ) or ""
        extracted_parts = [plain(part) for part in re.split(r"\n+", extracted) if len(plain(part)) >= 45]
        extracted_parts = [
            paragraph for paragraph in extracted_parts
            if not PROMO_TEXT.search(paragraph)
            and not is_author_bio(paragraph)
            and not re.search(r"cookie preferences|privacy policy|terms of use|all rights reserved", paragraph, re.I)
        ]
        text_value = "\n\n".join(extracted_parts)
        if len(text_value) < 450:
            parser = ArticleTextParser()
            parser.feed(page)
            # Prefer paragraphs inside semantic article/main containers. Only use
            # whole-page fallback when the publisher provides no semantic wrapper.
            semantic_parts = [paragraph for paragraph, in_article in parser.parts if in_article]
            candidate_parts = semantic_parts if semantic_parts else [paragraph for paragraph, _ in parser.parts]
            paragraphs = [
                paragraph for paragraph in candidate_parts
                if not PROMO_TEXT.search(paragraph)
                and not is_author_bio(paragraph)
                and not re.search(r"cookie preferences|privacy policy|terms of use|all rights reserved", paragraph, re.I)
            ]
            text_value = "\n\n".join(paragraphs)
        if len(text_value) < 450 or not article_text_matches_title(title, text_value):
            return ""
        return text_value[:7000]
    except Exception:
        log.debug("Could not extract relevant article body: %s", link, exc_info=True)
        return ""


async def page_image(session, link):
    try:
        async with session.get(link, headers=HEADERS, timeout=HTTP_TIMEOUT, allow_redirects=True) as response:
            if response.status >= 400: return None
            page = await response.text(errors="ignore")
        for pattern in (r"""<meta[^>]+property=["']og:image["'][^>]+content=["']([^"']+)""", r"""<meta[^>]+content=["']([^"']+)["'][^>]+property=["']og:image["']""", r"""<meta[^>]+name=["']twitter:image["'][^>]+content=["']([^"']+)"""):
            match = re.search(pattern, page, re.I)
            if match:
                candidate = urljoin(link, html.unescape(match.group(1)))
                if candidate.startswith(("https://", "http://")): return candidate
    except Exception:
        log.debug("Could not extract article image: %s", link, exc_info=True)
    return None


def extract_post_title(caption):
    """The first bold line is the rubric; the second is the actual headline."""
    titles = re.findall(r"<b>(.*?)</b>", str(caption or ""), re.S | re.I)
    if len(titles) >= 2:
        return html.unescape(plain(titles[1])).strip()
    if titles:
        return html.unescape(plain(titles[0])).strip()
    return plain(caption or "").strip()[:150]


DISCORD_WEBHOOKS = {
    "anime": os.getenv("DISCORD_ANIME_WEBHOOK", "").strip(),
    "gaming": os.getenv("DISCORD_GAMING_WEBHOOK", "").strip(),
}

def discord_preview(caption, full_text=""):
    """Build a compact Discord preview and handle recurring rubric posts separately."""
    raw = str(caption or "")
    title = extract_post_title(raw) or "Новости"
    plain_text = re.sub(r"\s+", " ", plain(raw)).strip()

    # Birthday calendars are digests, not individual news articles. Give them a
    # stable editorial title and keep the preview short instead of dumping names.
    birthday = re.search(r"ДНИ РОЖДЕНИЯ ПЕРСОНАЖЕЙ", plain_text, re.I)
    if birthday:
        date_match = re.search(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", plain_text[birthday.end():])
        if date_match:
            day, month, _year = date_match.groups()
            title = f"🎂 Дни рождения персонажей · {day}.{month}"
        else:
            title = "🎂 Дни рождения персонажей"
        body = "Сегодняшняя подборка именинников из аниме и манги."
        return title, body

    short_match = re.search(
        r"<b>(?:⚡\s*)?(?:Коротко|Главное)</b>\s*"
        r"(.*?)(?=__TELEGRAPH_LINK__|<tg-spoiler>|📖\s*<a|💡\s*<b>|━━━━━━━━|$)",
        raw, re.S | re.I
    )
    if short_match:
        body = re.sub(r"\s+", " ", plain(short_match.group(1))).strip()
        max_chars = 340
    else:
        fallback = re.sub(r"<tg-spoiler>.*?</tg-spoiler>", "", raw, flags=re.S | re.I)
        fallback = re.sub(r"<a\b[^>]*>.*?</a>", "", fallback, flags=re.S | re.I)
        body = re.sub(r"\s+", " ", plain(fallback)).strip()
        # Remove rubric and headline exactly from the HTML before flattening.
        fallback = re.sub(r"<b>.*?</b>", "", fallback, count=2, flags=re.S | re.I)
        body = re.sub(r"\s+", " ", plain(fallback)).strip()
        max_chars = 240

    # Many feeds repeat their headline as the first sentence of the summary.
    # Drop that duplicate when the opening words clearly match the title.
    sentence_match = re.match(r"(.+?[.!?…])(?:\s+|$)", body)
    if sentence_match:
        first_sentence = sentence_match.group(1)
        norm = lambda value: re.findall(r"[a-zа-яё0-9]+", value.casefold())
        title_words = norm(title)
        sentence_words = norm(first_sentence)
        common = 0
        for left, right in zip(title_words, sentence_words):
            if left != right:
                break
            common += 1
        threshold = min(5, len(title_words), len(sentence_words))
        if threshold >= 4 and common >= threshold:
            body = body[len(first_sentence):].strip()

    body = body or plain(full_text or "Подробности — по ссылке.")
    body = complete_lead(body, title, max_chars) or complete_lead(full_text, title, max_chars) or "Подробности — в первоисточнике."
    return title, body


async def publish_discord(session, channel_key, caption, photo=None, article_url="", source_url="", full_text=""):
    """Mirror each editorial item to Discord at most once, even across retries/restarts."""
    webhook = DISCORD_WEBHOOKS.get(channel_key, "")
    if not webhook:
        log.info("Discord webhook not configured for %s; skipping mirror", channel_key)
        return

    title, body = discord_preview(caption, full_text)
    link_url = article_url or source_url
    fingerprint = hashlib.sha256(
        f"{channel_key}|{title.casefold()}|{body.casefold()}|{photo or ''}".encode("utf-8")
    ).hexdigest()

    conn = db()
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO discord_mirrors(fingerprint,channel,status,created_at) VALUES(?,?,?,?)",
            (fingerprint, channel_key, "sending", datetime.now(timezone.utc).isoformat())
        )
        conn.commit()
        if cur.rowcount == 0:
            row = conn.execute("SELECT status FROM discord_mirrors WHERE fingerprint=?", (fingerprint,)).fetchone()
            log.warning("Discord duplicate suppressed (%s, status=%s): %s", channel_key, row[0] if row else "unknown", title[:120])
            return
    finally:
        conn.close()

    brand = "AniMuds · Новости аниме" if channel_key == "anime" else "GameMuds · Новости игр"
    embed = {
        "author": {"name": brand.upper()},
        "title": title[:256],
        "description": body[:4096] or "Подробности публикации доступны по ссылкам ниже.",
        "color": 0xE85D75 if channel_key == "anime" else 0x5865F2,
        "footer": {"text": brand},
    }
    if link_url:
        embed["url"] = link_url
    if photo and str(photo).startswith(("https://", "http://")):
        embed["image"] = {"url": str(photo)}
    fields = []
    if article_url:
        fields.append({"name": "Полный материал", "value": f"[Читать на Telegraph]({article_url})", "inline": True})
    if source_url:
        fields.append({"name": "Источник", "value": f"[Открыть источник]({source_url})", "inline": True})
    if fields:
        embed["fields"] = fields
    payload = {"embeds": [embed], "allowed_mentions": {"parse": []}}
    try:
        async with session.post(webhook, json=payload, timeout=HTTP_TIMEOUT) as response:
            if response.status >= 300:
                detail = (await response.text())[:300]
                raise RuntimeError(f"Discord webhook returned {response.status}: {detail}")
        conn = db()
        try:
            conn.execute(
                "UPDATE discord_mirrors SET status='sent',sent_at=?,error='' WHERE fingerprint=?",
                (datetime.now(timezone.utc).isoformat(), fingerprint)
            )
            conn.commit()
        finally:
            conn.close()
        log.info("Mirrored %s post to Discord", channel_key)
    except Exception as exc:
        # A timeout may happen after Discord accepted the message; reserve the key to prevent duplicates.
        conn = db()
        try:
            conn.execute("UPDATE discord_mirrors SET status='uncertain',error=? WHERE fingerprint=?",
                         (str(exc)[:500], fingerprint))
            conn.commit()
        finally:
            conn.close()
        raise

DISCORD_INVITE = "https://discord.gg/7jmdjDprM"
DISCORD_FOOTER = (
    "\n\n━━━━━━━━━━━━━━\n"
    "💬 <b>Наше сообщество в Discord</b>\n"
    '<a href="https://discord.gg/7jmdjDprM">Присоединяйся к нам · Discord</a>'
)

def with_discord_footer(text_value):
    text_value = text_value or ""
    if DISCORD_INVITE in text_value:
        return text_value
    return text_value.rstrip() + DISCORD_FOOTER


async def send_long_text(bot, channel, text_value):
    """Send one readable text post; Telegram messages are limited to 4096 characters."""
    text_value = (text_value or "").strip()
    if len(text_value) <= 4096:
        await bot.send_message(channel, text_value, disable_web_page_preview=True)
        return
    # Keep any unavoidable overflow in meaningful chunks, never create a footer-only part.
    remaining = text_value
    chunks = []
    while remaining:
        if len(remaining) <= 4096:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n\n", 0, 3900)
        if cut < 1200:
            cut = remaining.rfind("\n", 0, 3900)
        if cut < 1200:
            cut = 3900
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    for index, chunk in enumerate(chunks, 1):
        if len(chunks) > 1:
            chunk = f"<b>Продолжение {index}/{len(chunks)}</b>\n\n" + chunk
        await bot.send_message(channel, chunk, disable_web_page_preview=True)


async def publish_editorial(bot, channel, caption, photo=None, session=None, full_text="", source_url="", urgent=False):
    """Publish a compact Telegram summary with the full article link directly beneath it."""
    article_url = ""
    channel_key = "anime" if channel == CHANNELS.get("anime") else "gaming"
    article_body = str(full_text or "").strip()
    conn = db()
    try:
        reservation = reserve_publication(conn, channel_key, extract_post_title(caption), clean(source_url) if source_url else "", datetime.now(timezone.utc), EDITORIAL_TZ, DAILY_CAP, urgent=urgent, urgent_extra=URGENT_EXTRA)
    finally:
        conn.close()
    if reservation != "reserved":
        log.info("Editorial publication %s (%s): %s", reservation, channel_key, extract_post_title(caption))
        return reservation
    if session and len(plain(article_body)) > 160:
        try:
            article_title = extract_post_title(caption) or plain(caption)[:120]
            # The first paragraph/sentences are the deck; the complete body remains in Telegraph.
            deck = re.split(r"(?<=[.!?…])\s+", plain(article_body), maxsplit=2)[0]
            article_url = await create_telegraph_article(
                session, article_title, channel_key,
                article_body, source_url=source_url, photo_url=photo or "", subtitle=deck
            )
            link = f'📖 <a href="{html.escape(article_url, quote=True)}">Читать полный материал</a>'
            # Insert the article CTA immediately after the short Telegram summary, before source/Discord links.
            if "__TELEGRAPH_LINK__" in caption:
                caption = caption.replace("__TELEGRAPH_LINK__", link, 1)
            else:
                source_marker = "━━━━━━━━━━━━"
                caption = caption.replace(source_marker, link + "\n\n" + source_marker, 1) if source_marker in caption else caption + "\n\n" + link
        except Exception:
            log.exception("Telegraph article creation failed; keeping Telegram summary and source link")
    caption = caption.replace("__TELEGRAPH_LINK__", "")
    if photo:
        try:
            if len(caption) <= 1024:
                await bot.send_photo(channel, photo=photo, caption=caption)
            else:
                # Never truncate the Telegraph CTA: Telegram's 1024-char photo caption
                # limit previously cut the article link off the end of long captions.
                log.warning("Caption exceeds Telegram photo limit (%d); preserving Telegraph CTA", len(caption))
                article_cta = re.search(r'<a\s+href="https?://[^"]+"[^>]*>Читать полный материал</a>', caption)
                cta_html = article_cta.group(0) if article_cta else ""
                # The first bold element is only the category; preserve the actual headline.
                title_matches = re.findall(r"<b>(.*?)</b>", caption, re.S | re.I)
                title_match = re.search(r"<b>" + re.escape(title_matches[1]) + r"</b>", caption, re.S | re.I) if len(title_matches) > 1 else (re.search(r"<b>.*?</b>", caption, re.S | re.I) if title_matches else None)
                compact_parts = []
                if len(title_matches) > 1:
                    compact_parts.append("<b>" + title_matches[1] + "</b>")
                elif title_matches:
                    compact_parts.append("<b>" + title_matches[0] + "</b>")
                if cta_html:
                    compact_parts.append("📖 " + cta_html)
                    compact_caption = "\n\n".join(compact_parts) or "Полная версия материала подготовлена."
                    if len(compact_caption) > 1024:
                        compact_caption = compact_caption[:900]
                    await bot.send_photo(channel, photo=photo, caption=compact_caption)
                else:
                    # Long editorial rubrics (for example the birthday calendar) may not
                    # have a Telegraph article. Keep the image, then send the ENTIRE caption
                    # as a text message instead of silently dropping everything but the title.
                    log.warning("Long photo caption has no Telegraph CTA; sending full text separately")
                    photo_caption = title_match.group(0) if title_match else "Материал"
                    await bot.send_photo(channel, photo=photo, caption=photo_caption)
                    remainder = caption.replace(photo_caption, "", 1).strip()
                    if remainder:
                        await send_long_text(bot, channel, remainder)
        except Exception:
            log.warning("Source image unavailable; publishing text-only", exc_info=True)
            await send_long_text(bot, channel, caption)
    else:
        await send_long_text(bot, channel, caption)

    try:
        await publish_discord(session, channel_key, caption, photo=photo, article_url=article_url, source_url=source_url, full_text=article_body)
    except Exception:
        log.exception("Discord mirror failed for %s; Telegram publication remains successful", channel_key)

    # If Telegraph is unavailable, do not send a misleading truncated full article as a second post.
    return "published"

def score_news(channel, title, summary):
    text = (title + " " + summary).lower()
    if channel == "gaming":
        # Reject opinion-led headlines; include factual PC hardware and semiconductor news.
        if GAME_OPINION.search(title) or GAME_EXCLUDE.search(title):
            return 0
        if GAME_HARDWARE.search(text):
            if not GAME_HARDWARE_EVENT.search(text):
                return 0
            score = 42
            if re.search(r"nvidia|amd|intel|qualcomm|geforce|radeon|ryzen|rtx|rx|видеокарт|процессор", text, re.I):
                score += 12
            if re.search(r"price|pricing|launch|release|availability|roadmap|production|shortage|цена|поступил в продаж|дефицит|производств|поставк", text, re.I):
                score += 12
            if re.search(r"rumou?r|reportedly|allegedly|leak\b|unconfirmed|слух|утечк|неподтвержден", text, re.I):
                score -= 18
            return max(0, min(100, score))
        if GAME_EXCLUDE.search(text):
            return 0

        # The expanded GameMuds verticals must pass the discovery score gate too.
        # Previously creators, culture, market and giveaway items were discovered
        # but then discarded because they lacked a famous franchise or studio name.
        rubric = classify_game_rubric(title, summary)
        specialized = {
            "gaming_market": (
                r"\b(price|pricing|cost|subscription|sales|revenue|market share|layoffs?|"
                r"acquisition|merger|bankruptcy)\b|цен[аыу]|стоимост|подписк|продаж|"
                r"выручк|увольнен|сокращени|поглощени|слияни|банкротств", 52),
            "gaming_creators": (
                r"\b(streamer|youtuber|youtube|twitch|podcast|interview|content creator)\b|"
                r"стример|блогер|ютуб|подкаст|интервью", 46),
            "gaming_culture": (
                r"\b(viral|meme|cosplay|speedrun|world record|modding|fan project|fan-made|mod)\b|"
                r"вирусн|мем|косплей|спидран|миров.{0,8}рекорд|фанатск", 44),
            "gaming_deals": (
                r"\b(free to keep|giveaway|free weekend|discount|sale|price cut)\b|"
                r"раздач|скидк|распродаж|бесплатн", 50),
        }
        if rubric in specialized:
            evidence_pattern, base_score = specialized[rubric]
            if not re.search(evidence_pattern, text, re.I):
                return 0
            # Exclude creator self-promotion and generic opinion pieces.
            if rubric == "gaming_creators" and re.search(
                r"\b(sponsored|sponsor|promo code|subscribe to my|my channel)\b|"
                r"рекламн|промокод|подписывайтесь на мой", text, re.I
            ):
                return 0
            score = base_score
            if GAME_STUDIOS.search(text): score += 12
            if GAME_FRANCHISES.search(text): score += 10
            if re.search(r"\b(reportedly|allegedly|rumou?r|leak|unconfirmed)\b|слух|утечк|неподтвержден", text, re.I):
                score -= 18
            return max(0, min(100, score))

        has_studio = bool(GAME_STUDIOS.search(text))
        has_franchise = bool(GAME_FRANCHISES.search(text))
        has_major_event = bool(GAME_MAJOR_EVENT.search(text))
        if not (GAME_INCLUDE.search(text) or has_studio or has_franchise) or not has_major_event:
            return 0
        score = 34
        if has_studio: score += 30
        if has_franchise: score += 32
        if has_major_event:
            score += 18
        if any(term in text for term in ("new game", "sequel", "remake", "remaster")):
            score += 12
        if any(term in text for term in ("trailer", "gameplay reveal", "teaser")):
            score += 10
        if "release date" in text or "launch date" in text:
            score += 8
        if re.search(r"\b(trailer|gameplay reveal|teaser)\b", text, re.I):
            score += 10
        if re.search(r"\b(release date|launch date)\b", text, re.I):
            score += 8
        if re.search(r"\b(shut down|shutdown|acquisition|layoffs?|delayed|cancell?ed)\b|закры|увольнен|перенес|отмен", text, re.I):
            score += 12
        if re.search(r"rumou?r|reportedly|allegedly|leak\b|unconfirmed|слух|утечк|неподтвержден", text, re.I):
            score -= 20
        if len(title) < 18: score -= 8
        return max(0, min(100, score))
    if channel == "anime":
        if ANIME_EXCLUDE.search(text) or not ANIME_INCLUDE.search(text) or not ANIME_STRONG.search(title + " " + summary):
            return 0
        score = 45
        weights = [
            (r"officially announced|announces|announcement|announc\w*", 25),
            (r"release date|premiere date|airs on|premieres|premier\w*", 22),
            (r"new season|season [2-9]|sequel|gets a tv anime|adaptation", 22),
            (r"trailer|teaser|pv|key visual|new visual", 14),
            (r"anime film|anime movie|theatrical film", 15),
            (r"final chapter|manga returns|resumes serialization", 10),
        ]
    else:
        if GAME_EXCLUDE.search(text) or not GAME_INCLUDE.search(text) or not GAME_STRONG.search(title + " " + summary):
            return 0
        score = 38
        weights = [
            (r"officially announced|announces|announcement|announc\w*|world premiere", 25),
            (r"release date|launch date|launches|out now|available now", 22),
            (r"new game|sequel|remake|remaster|new ip", 20),
            (r"major update|expansion|dlc|story expansion", 14),
            (r"trailer|gameplay reveal|teaser|reveal\w*", 13),
            (r"studio|developer|publisher|acquisition|shut down|shutdown", 8),
            (r"esports|tournament|championship", 10),
        ]
    for pattern, points in weights:
        if re.search(pattern, text, re.I): score += points
    if re.search(r"rumou?r|reportedly|allegedly|leak\b|unconfirmed", text, re.I): score -= 18
    if len(title) < 18: score -= 8
    return max(0, min(100, score))

def broad_candidate(channel, title, summary):
    """Wide discovery gate: relevant stories reach the editorial judge beyond old keyword scoring."""
    text = (str(title or "") + " " + str(summary or "")).casefold()
    if channel == "anime":
        return bool(re.search(
            r"anime|manga|manhwa|manhua|animation|animated series|voice actor|seiyuu|studio|director|animator|mangaka|light novel|アニメ|漫画|声優|制作|監督|аниме|манг|манхв|анимац|сэйю|озвуч|студи|режисс|мультсериал",
            text, re.I))
    return bool(GAME_FRANCHISES.search(text) or GAME_STUDIOS.search(text) or re.search(
        r"game|gaming|videogame|video game|pc game|console|playstation|xbox|nintendo|steam|epic games|developer|publisher|studio|esports|tournament|gpu|graphics card|video card|cpu|processor|chip|semiconductor|nvidia|amd|intel|geforce|radeon|ryzen|rtx|motherboard|gaming pc|pc build|game engine|games industry|streamer|youtuber|youtube|twitch|influencer|podcast|speedrun|cosplay|gaming culture|игр|гейм|разработчик|издател|студи|киберспорт|турнир|видеокарт|процессор|чип|желез|индустри|движок|консол|платформ|раздач|трейлер|игров|стример|блогер|ютуб|подкаст|спидран|косплей|мем",
        text, re.I))


def relevant_anime(title, summary):
    return score_news("anime", title, summary) > 0

def entry_age_hours(entry):
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        published = datetime(*parsed[:6], tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - published).total_seconds() / 3600
    except (TypeError, ValueError, OverflowError):
        return None

def slug_tag(value):
    value = plain(value)
    value = re.sub(r"[^A-Za-zА-Яа-яЁё0-9]", "", value)
    if not value: return ""
    if value[0].isdigit(): value = "N" + value
    return "#" + value[:32]

def extract_tags(channel, original_title, translated_title, special_type=""):
    title = (original_title or "") + " " + (translated_title or "")
    text = title.lower()
    tags = ["#Аниме" if channel == "anime" else "#Игры", "#Новости"]
    if special_type == "giveaway":
        tags.extend(["#Раздача", "#БесплатнаяИгра"])
    elif special_type == "discount":
        tags.append("#БольшаяСкидка")
    elif channel == "anime":
        if re.search(r"\b(manga|manhwa|manhua|comic|chapter|volume|serialization|mangaka)\b|манг|манхв|маньхв", text):
            tags.append("#Манга")
        elif re.search(r"\b(film|movie|theatrical|box office)\b|полнометражн|фильм", text):
            tags.append("#АнимеФильм")
        elif re.search(r"\b(trailer|teaser|pv|promo|key visual)\b|трейлер|тизер|постер|визуал", text):
            tags.append("#Трейлер")
        elif re.search(r"\b(new season|season\s*[2-9]|sequel|anime adaptation)\b|новый сезон|аниме адаптац", text):
            tags.append("#Анонс")
        else:
            tags.append("#Анонс")
    else:
        if re.search(r"trailer|teaser|gameplay reveal|трейлер|тизер", text):
            tags.append("#Трейлер")
        elif re.search(r"release date|launch|out now|available now|релиз|дата выхода", text):
            tags.append("#Релиз")
        elif re.search(r"major update|expansion|dlc|обновлен|дополнени|патч", text):
            tags.append("#Обновление")
        elif re.search(r"tournament|championship|esports|киберспорт|турнир", text):
            tags.append("#Киберспорт")
        elif re.search(r"announc|reveal|unveil|анонс|представил", text):
            tags.append("#Анонс")
    candidates = []
    if channel == "gaming":
        franchise = GAME_FRANCHISES.search(title)
        if franchise:
            candidates.append(franchise.group(0))
    ignored = {"the", "this", "new", "officially", "announced", "season", "chapter", "trailer", "release", "second", "first", "rpg"}
    for word in title.split():
        candidate = re.sub(r"^[^A-Za-zА-Яа-яЁё0-9]+|[^A-Za-zА-Яа-яЁё0-9]+$", "", word)
        if len(candidate) >= 3 and candidate[0].isupper() and candidate.casefold() not in ignored:
            candidates.append(candidate)
    for candidate in candidates:
        tag = slug_tag(candidate)
        if tag and tag.casefold() not in {x.casefold() for x in tags} and tag.casefold() not in {
            "#the", "#this", "#new", "#official", "#anime", "#game", "#games",
            "#season", "#chapter", "#volume", "#trailer", "#announced", "#release"
        }:
            tags.append(tag)
        if len(tags) >= 5:
            break
    unique, seen = [], set()
    for tag in tags:
        key = tag.casefold()
        if tag.startswith("#") and key not in seen:
            unique.append(tag)
            seen.add(key)
    return " ".join(unique[:5])
def classify_anime(title, summary):
    text = (title + " " + summary).lower()
    if re.search(r"\b(manga|manhwa|manhua|comic|chapter|volume|serialization|mangaka)\b|манг|манхв|маньхв", text):
        return "📚 МАНГА", "#Манга"
    if re.search(r"\b(film|movie|theatrical|box office)\b|полнометражн|фильм", text):
        return "🎬 АНИМЕ-ФИЛЬМ", "#АнимеФильм"
    if re.search(r"\b(trailer|teaser|pv\b|promo|new video|key visual)\b|трейлер|тизер|постер", text):
        return "🎞 ТРЕЙЛЕР ИЛИ ВИЗУАЛ", "#Трейлер"
    if re.search(r"\b(new season|season\s*[2-9]|sequel)\b", text):
        return "✨ НОВЫЙ СЕЗОН", "#Аниме"
    return "✨ АНИМЕ", "#Аниме"

def anime_title_matches(candidate, title, summary):
    candidate = re.sub(r"[^a-zа-яё0-9 ]", " ", (candidate or "").lower())
    corpus = re.sub(r"[^a-zа-яё0-9 ]", " ", (title + " " + summary).lower())
    candidate = re.sub(r"\\s+", " ", candidate).strip()
    corpus = re.sub(r"\\s+", " ", corpus).strip()
    if len(candidate) < 3:
        return False
    if candidate in corpus:
        return True
    words = [w for w in candidate.split() if len(w) > 2]
    if len(words) < 2:
        return False
    matched = sum(1 for word in words if word in corpus.split())
    return matched >= 2 and matched / len(words) >= 0.7

async def shikimori_recommendation(session, original_title, original_summary):
    query = plain(original_title)[:120]
    if not query:
        return ""
    cache_key = query.lower()
    if cache_key in SHIKIMORI_CACHE:
        return SHIKIMORI_CACHE[cache_key]
    try:
        async with session.get(
            "https://shikimori.one/api/animes",
            params={"search": query, "limit": 5, "order": "popularity"},
            headers=HEADERS, timeout=HTTP_TIMEOUT,
        ) as response:
            response.raise_for_status()
            results = await response.json(content_type=None)
        match = next((item for item in results if
                      anime_title_matches(item.get("name", ""), original_title, original_summary) or
                      anime_title_matches(item.get("russian", ""), original_title, original_summary)), None)
        if not match:
            SHIKIMORI_CACHE[cache_key] = ""
            return ""
        anime_id = int(match.get("id") or 0)
        popularity = int(match.get("popularity") or 0)
        russian_name = plain(match.get("russian") or match.get("name") or "")
        score = float(match.get("score") or 0)
        details = f"<b>О тайтле:</b> {html.escape(russian_name)}"
        if match.get("url"):
            details += f' · <a href="{html.escape(match["url"], quote=True)}">Shikimori</a>'
        try:
            async with session.get(
                f"https://shikimori.one/api/animes/{anime_id}",
                headers=HEADERS, timeout=HTTP_TIMEOUT,
            ) as response:
                response.raise_for_status()
                anime = await response.json(content_type=None)
        except Exception:
            anime = {}

        # Shikimori is a Russian-language anime community: its rank is a useful
        # community signal, but must not be presented as a census of all Russia.
        if popularity:
            if popularity <= 500:
                level = "очень высокая"
            elif popularity <= 1500:
                level = "высокая"
            elif popularity <= 4000:
                level = "заметная"
            else:
                level = "нишевый тайтл"
            details += f"\n<b>Популярность в русскоязычном сообществе:</b> {level} (место №{popularity} по популярности на Shikimori)"
        if score:
            details += f"\n<b>Оценка сообщества Shikimori:</b> {score:.2f}/10"
        statuses = anime.get("rates_statuses") or []
        rated_total = sum(int(item.get("count") or 0) for item in statuses if isinstance(item, dict))
        if rated_total:
            details += f"\n<b>Пользовательских записей на Shikimori:</b> {rated_total:,}".replace(",", " ")

        description = plain(anime.get("description") or match.get("description") or "")
        if description and (popularity <= 1500):
            details += f"\n<b>О чём тайтл:</b> {html.escape(description[:420])}"

        # Russian dubbing data is a directory signal, not proof that no dub exists.
        dubbers = anime.get("fandubbers") or []
        if dubbers:
            names = ", ".join(plain(x.get("name") if isinstance(x, dict) else x) for x in dubbers[:4])
            details += f"\n<b>Русская озвучка:</b> указана на Shikimori — {html.escape(names[:160])}"
        else:
            details += "\n<b>Русская озвучка:</b> данных о фандабе на Shikimori нет"

        # Resolve Japanese voice actors and show other recognizable characters
        # they voiced. Limit requests and output to keep posts useful, not bloated.
        if anime_id and popularity <= 4000:
            try:
                async with session.get(
                    f"https://shikimori.one/api/animes/{anime_id}/roles",
                    headers=HEADERS, timeout=HTTP_TIMEOUT,
                ) as response:
                    response.raise_for_status()
                    roles = await response.json(content_type=None)
                cast_lines = []
                seen_people = set()
                for role in roles:
                    person = role.get("person") or {}
                    person_id = int(person.get("id") or 0)
                    if not person_id or person_id in seen_people:
                        continue
                    seen_people.add(person_id)
                    person_name = plain(person.get("russian") or person.get("name") or "")
                    character_data = role.get("character") or {}
                    current_character = plain(character_data.get("russian") or character_data.get("name") or "")
                    # Staff credits without a character are not voice-acting credits.
                    if not person_name or not current_character:
                        continue
                    other_roles = []
                    try:
                        async with session.get(
                            f"https://shikimori.one/api/people/{person_id}",
                            headers=HEADERS, timeout=HTTP_TIMEOUT,
                        ) as person_response:
                            person_response.raise_for_status()
                            person_data = await person_response.json(content_type=None)
                        for credit in person_data.get("roles") or []:
                            related_anime = credit.get("anime") or {}
                            related_character = credit.get("character") or {}
                            related_name = plain(related_anime.get("russian") or related_anime.get("name") or "")
                            character_name = plain(related_character.get("russian") or related_character.get("name") or "")
                            related_rank = int(related_anime.get("popularity") or 999999)
                            if related_name and related_name.lower() != russian_name.lower() and (related_rank <= 1500 or not related_anime.get("popularity")):
                                other_roles.append((related_rank, related_name, character_name))
                        other_roles.sort(key=lambda item: item[0])
                    except Exception:
                        log.debug("Could not load Shikimori person %s", person_id, exc_info=True)
                    line = f"• <b>{html.escape(person_name)}</b>"
                    if current_character:
                        line += f" — {html.escape(current_character)}"
                    if other_roles:
                        examples = []
                        for _, anime_name, character_name in other_roles[:2]:
                            examples.append(html.escape(character_name or anime_name) + (f" («{html.escape(anime_name)}»)" if character_name else ""))
                        line += "; также: " + ", ".join(examples)
                    cast_lines.append(line)
                    if len(cast_lines) >= 4:
                        break
                if cast_lines:
                    details += "\n<b>Кто озвучивает:</b>\n" + "\n".join(cast_lines)
            except Exception:
                log.debug("Could not load Shikimori cast for anime %s", anime_id, exc_info=True)

        # Add franchise context only for titles with very high community popularity.
        if anime_id and popularity and popularity <= 500:
            try:
                async with session.get(
                    f"https://shikimori.one/api/animes/{anime_id}/related",
                    headers=HEADERS, timeout=HTTP_TIMEOUT,
                ) as related_response:
                    related_response.raise_for_status()
                    related_items = await related_response.json(content_type=None)
                franchise = []
                for item in related_items:
                    related_anime = item.get("anime") or {}
                    related_name = plain(related_anime.get("russian") or related_anime.get("name") or "")
                    relation = plain(item.get("relation_russian") or item.get("relation") or "Связанный тайтл")
                    if related_name and related_name.lower() != russian_name.lower():
                        franchise.append(f"{html.escape(relation)}: {html.escape(related_name)}")
                    if len(franchise) >= 4:
                        break
                if franchise:
                    details += "\n<b>Контекст франшизы:</b> " + "; ".join(franchise)
            except Exception:
                log.debug("Could not load related anime for %s", anime_id, exc_info=True)
        SHIKIMORI_CACHE[cache_key] = details
        return details
    except Exception:
        log.warning("Shikimori lookup failed for %r", query, exc_info=True)
        return ""

def extract_trailer_link(entry, article_url, page_html=""):
    candidates = []
    raw = str(entry.get("summary") or entry.get("description") or "")
    for html_source in (raw, page_html):
        for href, label in re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html_source, re.I | re.S):
            label_text = plain(label).lower()
            href = html.unescape(href.strip())
            if re.search(r"trailer|teaser|youtube|youtu\.be|video|pv\b|трейлер|тизер|видео", label_text + " " + href, re.I):
                full = urljoin(article_url, href)
                if full.startswith(("https://", "http://")):
                    candidates.append(full)
        for href in re.findall(r'(?:src|href)=["\']([^"\']*(?:youtube\.com/embed/|youtu\.be/)[^"\']*)["\']', html_source, re.I):
            full = urljoin(article_url, html.unescape(href))
            if full.startswith(("https://", "http://")):
                candidates.append(full)
    return next((url for url in candidates if "youtube.com" in url or "youtu.be" in url), candidates[0] if candidates else "")

async def article_trailer_link(session, entry, article_url, title, summary):
    found = extract_trailer_link(entry, article_url)
    if found:
        return found
    if not re.search(r"trailer|teaser|gameplay video|pv\b|трейлер|тизер", title + " " + summary, re.I):
        return ""
    try:
        async with session.get(article_url, headers=HEADERS, timeout=HTTP_TIMEOUT, allow_redirects=True) as response:
            if response.status >= 400:
                return ""
            page = await response.text(errors="ignore")
        return extract_trailer_link(entry, article_url, page)
    except Exception:
        log.debug("Could not extract trailer link from %s", article_url, exc_info=True)
        return ""

def game_title_matches(candidate, title, summary):
    candidate = re.sub(r"[^a-zа-яё0-9 ]", " ", (candidate or "").lower())
    corpus = re.sub(r"[^a-zа-яё0-9 ]", " ", (title + " " + summary).lower())
    candidate = re.sub(r"\s+", " ", candidate).strip()
    corpus_words = set(re.sub(r"\s+", " ", corpus).split())
    words = [w for w in candidate.split() if len(w) > 2]
    return bool(words) and sum(1 for word in words if word in corpus_words) / len(words) >= 0.65

async def steam_game_info(session, original_title, original_summary):
    query = plain(original_title)[:100]
    if not query:
        return ""
    cache_key = query.lower()
    if cache_key in STEAM_CACHE:
        return STEAM_CACHE[cache_key]
    try:
        async with session.get("https://store.steampowered.com/api/storesearch/",
            params={"term": query, "l": "russian", "cc": "ru"}, headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
            response.raise_for_status()
            search_data = await response.json(content_type=None)
        items = search_data.get("items") or []
        game = next((item for item in items if game_title_matches(item.get("name", ""), original_title, original_summary)), None)
        if not game:
            STEAM_CACHE[cache_key] = ""
            return ""
        app_id = int(game["id"])
        async with session.get("https://store.steampowered.com/api/appdetails/",
            params={"appids": app_id, "l": "russian", "cc": "ru"}, headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
            response.raise_for_status()
            app_data = await response.json(content_type=None)
        payload = (app_data.get(str(app_id)) or {}).get("data") or {}
        if not payload:
            STEAM_CACHE[cache_key] = ""
            return ""
        name = plain(payload.get("name") or game.get("name") or "")
        description = plain(payload.get("short_description") or "")
        details = f"<b>Что это за игра:</b> {html.escape(name)}"
        if description:
            details += f" — {html.escape(description[:260])}"
        try:
            async with session.get(f"https://store.steampowered.com/appreviews/{app_id}",
                params={"json": 1, "language": "all", "num_per_page": 0}, headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
                response.raise_for_status()
                review_data = await response.json(content_type=None)
            review = review_data.get("query_summary") or {}
            positive = int(review.get("total_positive") or 0)
            negative = int(review.get("total_negative") or 0)
            total = positive + negative
            if total:
                percent = positive * 100 / total
                details += f"\n<b>Оценка Steam:</b> {percent:.0f}% положительных отзывов ({total:,} отзывов)"
                if total < STEAM_POPULARITY_REVIEW_THRESHOLD:
                    details += "\n<b>Игра малоизвестна по числу отзывов Steam.</b>"
                if percent >= STEAM_RECOMMEND_PERCENT and total >= 100:
                    details += "\n<b>Можно рекомендовать к знакомству.</b>"
        except Exception:
            log.debug("Steam reviews unavailable for app %s", app_id, exc_info=True)
        details += f' · <a href="https://store.steampowered.com/app/{app_id}/">страница в Steam</a>'
        STEAM_CACHE[cache_key] = details
        return details
    except Exception:
        log.warning("Steam lookup failed for %r", query, exc_info=True)
        return ""

def editorial_summary(summary, channel, max_chars=360, title=""):
    """Build a compact Telegram lead without repeating the headline."""
    value = plain(summary)
    if not value:
        return "<b>⚡ Главное</b>\nПодробности — в полном материале."
    sentences = [x.strip() for x in re.split(r"(?<=[.!?…])\s+", value) if x.strip()]
    if not sentences:
        sentences = [value]
    if title and sentences:
        norm = lambda text: re.findall(r"[a-zа-яё0-9]+", str(text).casefold())
        title_words = norm(title)
        first_words = norm(sentences[0])
        common = 0
        for left, right in zip(title_words, first_words):
            if left != right:
                break
            common += 1
        threshold = min(5, len(title_words), len(first_words))
        if threshold >= 4 and common >= threshold:
            sentences = sentences[1:]
    limit = max(80, min(420, int(max_chars)))
    lead = complete_lead(" ".join(sentences), title, limit) or "Подробности — в полном материале."
    return f"<b>⚡ Главное</b>\n{html.escape(lead)}\n\n__TELEGRAPH_LINK__"


def format_caption(channel, source, title, summary, original_title, link, anime_extra="", trailer_link="", special_type="", editorial_reason=""):
    if special_type == "giveaway":
        category = "🎁 РАЗДАЧА ИГРЫ"
    elif special_type == "discount":
        category = "💸 БОЛЬШАЯ СКИДКА"
    else:
        category = classify_anime(original_title, summary)[0] if channel == "anime" else "🎮 ИГРОВЫЕ НОВОСТИ"

    tags = extract_tags(channel, original_title, title, special_type=special_type)
    safe_title = title.strip()
    if len(safe_title) > 110:
        cut = safe_title.rfind(" ", 0, 110)
        safe_title = safe_title[:cut if cut>65 else 110].rstrip(" ,;:—-")
    title_html = html.escape(safe_title)
    source_link = f'<a href="{html.escape(link, quote=True)}">Читать полностью ↗</a>'
    discord = '<a href="https://discord.gg/7jmdjDprM">💬 Discord</a>'
    trailer = f' · <a href="{html.escape(trailer_link, quote=True)}">Трейлер</a>' if trailer_link else ""
    reason = plain(editorial_reason)
    if len(reason) > 180:
        reason = reason[:177].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    reason_block = f"\n\n💡 <b>Почему важно</b>\n<i>{html.escape(reason)}</i>" if reason else ""
    # Compose with a hard budget for Telegram photo captions (1024 chars).
    detail_budget = 360
    while detail_budget >= 80:
        body = editorial_summary(summary, channel, max_chars=detail_budget, title=title)
        caption = (
            f"<b>{category}</b>\n\n"
            f"<b>{title_html}</b>\n\n"
            f"{body}{reason_block}\n\n"
            f"━━━━━━━━━━━━\n"
            f"{tags}\n"
            f"<i>{html.escape(source)}</i> · {source_link}{trailer}\n"
            f"{discord}"
        )
        if len(caption) <= 1024:
            return caption
        detail_budget -= 40
    # Defensive fallback: preserve image attachment and essential navigation.
    return (f"<b>{category}</b>\n\n<b>{title_html}</b>\n\n"
            f"{html.escape(complete_lead(summary, title, 180) or 'Подробности — в первоисточнике.')}\n\n"
            f"{source_link} · {discord}")

def epic_product_url(game):
    slug = game.get("productSlug") or game.get("urlSlug")
    if not slug:
        mappings = game.get("offerMappings") or []
        if mappings:
            slug = mappings[0].get("pageSlug")
    return "https://store.epicgames.com/ru/p/" + str(slug).strip("/") if slug else ""

def epic_active_free_offer(game, now):
    promotions = game.get("promotions") or {}
    for group in promotions.get("promotionalOffers") or []:
        for offer in group.get("promotionalOffers") or []:
            try:
                start = datetime.fromisoformat(offer.get("startDate", "").replace("Z", "+00:00"))
                end = datetime.fromisoformat(offer.get("endDate", "").replace("Z", "+00:00"))
                discount = int((offer.get("discountSetting") or {}).get("discountPercentage") or 0)
                if start <= now <= end and discount >= 100:
                    return end
            except (TypeError, ValueError):
                continue
    return None

async def enqueue_store_item(session, conn, source, title, summary, link, photo, special_type, score):
    key = clean(link)
    if not key or conn.execute("SELECT 1 FROM seen WHERE url=?", (key,)).fetchone():
        return False
    if conn.execute("SELECT 1 FROM queue WHERE url=?", (key,)).fetchone():
        return False
    translated_title = await translate_ru_required(session, title, context="store headline") if title else ""
    translated_summary = await translate_ru_required(session, summary, context="store description") if summary else ""
    caption = format_caption("gaming", source, translated_title, translated_summary, title, link,
                             special_type=special_type)
    tags = extract_tags("gaming", title, translated_title, special_type=special_type)
    conn.execute("""INSERT OR IGNORE INTO queue
        (url,channel,caption,photo,score,title,tags,source,published_at,created_at,status)
        VALUES (?,?,?,?,?,?,?,?,?,?, 'pending')""",
        (key, "gaming", caption, photo, score, translated_title, tags, source,
         datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat()))
    inserted = conn.execute("SELECT changes()").fetchone()[0] > 0
    conn.commit()  # The next store item awaits translation/network I/O.
    return inserted

async def collect_store_promotions(session):
    conn = db()
    added = 0
    now = datetime.now(timezone.utc)
    try:
        # Epic Games Store: queue only active 100% promotional offers.
        try:
            async with session.get(STORE_SOURCES[0][1],
                params={"locale": "ru-RU", "country": "RU", "allowCountries": "RU"},
                headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
                response.raise_for_status()
                payload = await response.json(content_type=None)
            catalog = (((payload.get("data") or {}).get("Catalog") or {}).get("searchStore") or {})
            for game in catalog.get("elements") or []:
                end = epic_active_free_offer(game, now)
                link = epic_product_url(game)
                title = plain(game.get("title") or game.get("description") or "")
                if not end or not link or not title:
                    continue
                end_text = end.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
                summary = "Раздача в Epic Games Store. Забрать игру можно до " + end_text + "."
                images = game.get("keyImages") or []
                photo = next((x.get("url") for x in images if x.get("url") and x.get("type") in
                              ("OfferImageWide", "DieselStoreFrontWide", "Thumbnail")), None)
                if await enqueue_store_item(session, conn, "Epic Games Store", title, summary,
                                            link, photo, "giveaway", 175):
                    added += 1
        except Exception:
            conn.rollback()
            log.exception("Epic Games Store promotions fetch failed")

        # Steam: only free-to-keep offers and deep discounts; permanent free-to-play
        # titles are excluded by requiring a non-zero original price.
        try:
            async with session.get(STORE_SOURCES[1][1], headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
                response.raise_for_status()
                payload = await response.json(content_type=None)
            items = (payload.get("specials") or {}).get("items") or []
            for game in items:
                app_id = int(game.get("id") or 0)
                title = plain(game.get("name") or "")
                discount = int(game.get("discount_percent") or 0)
                original = int(game.get("original_price") or 0)
                final = int(game.get("final_price") or 0)
                if not app_id or not title or original <= 0:
                    continue
                if discount >= 100 and final == 0:
                    kind, score = "giveaway", 175
                    summary = "Игра временно доступна бесплатно в Steam. Заберите её, пока действует предложение."
                elif discount >= STEAM_BIG_DISCOUNT:
                    kind, score = "discount", 135 + min(15, discount - STEAM_BIG_DISCOUNT)
                    summary = f"Скидка {discount}% в Steam: {original / 100:.2f} ₽ → {final / 100:.2f} ₽."
                else:
                    continue
                link = f"https://store.steampowered.com/app/{app_id}/"
                photo = game.get("header_image") or game.get("large_capsule_image")
                if await enqueue_store_item(session, conn, "Steam", title, summary,
                                            link, photo, kind, score):
                    added += 1
        except Exception:
            conn.rollback()
            log.exception("Steam specials fetch failed")
        conn.commit()
        if added:
            log.info("Collected %d Steam/Epic promotions for GameMuds", added)
    finally:
        conn.close()


def story_event_key(channel, title, summary=""):
    """Coarse event fingerprint: collapse syndication duplicates about the same franchise/event."""
    text = plain((title or "") + " " + (summary or "")).casefold()
    if channel == "gaming":
        franchise = next((m.group(0).casefold() for m in GAME_FRANCHISES.finditer(text)), "")
        if not franchise:
            return ""
        if re.search(r"sales|sold|copies|revenue|best.?selling|продаж|копи|выручк|рекорд продаж", text):
            event = "sales"
        elif re.search(r"dmca|copyright|takedown|lawsuit|legal|суд|авторск|удален.*репозитор", text):
            event = "legal"
        elif re.search(r"trailer|teaser|gameplay|трейлер|тизер|геймплей", text):
            event = "trailer"
        elif re.search(r"release date|launch|release|релиз|дата выхода|запуск", text):
            event = "release"
        elif re.search(r"delay|delayed|перенос|отлож", text):
            event = "delay"
        elif re.search(r"update|patch|dlc|expansion|обновлен|патч|дополнени", text):
            event = "update"
        elif re.search(r"studio|developer|publisher|разработчик|студи|издател", text):
            event = "studio"
        elif re.search(r"esports|tournament|championship|киберспорт|турнир|чемпионат", text):
            event = "esports"
        elif re.search(r"announc|reveals?|unveil|confirmed|in development|development update|first details|new details|анонс|представил|подтвердил|разработк|первые подробност|новые подробност", text, re.I):
            event = "announcement"
        elif re.search(r"leak|rumou?r|слух|утечк", text, re.I):
            event = "rumor"
        else:
            event = ""
        return f"{franchise}|{event}" if event else ""
    tokens = {x for x in re.findall(r"[a-zа-яё0-9]{4,}", text)
              if x not in {"anime", "manga", "news", "official", "announced", "chapter", "episode"}}
    return " ".join(sorted(tokens)[:12])

def normalized_headline(value):
    value = plain(value).casefold()
    value = re.sub(r"\[[^\]]+\]|\([^)]*\)", " ", value)
    value = re.sub(r"[^a-zа-яё0-9]+", " ", value)
    stop = {"the", "a", "an", "and", "for", "with", "from", "this", "that", "новый", "новая", "новое", "игра", "игры", "аниме", "новости"}
    return " ".join(token for token in value.split() if token not in stop)


def same_editorial_event(channel, title_a, summary_a, title_b, summary_b=""):
    # First catch the same headline republished by another RSS provider.
    versions=lambda title:set(re.findall(r"(?<!\d)\d+\.\d+(?:\.\d+)+(?!\d)", title or ""))
    if versions(title_a) and versions(title_b) and versions(title_a).isdisjoint(versions(title_b)):return False
    if same_headline(title_a, title_b): return True
    na, nb = normalized_headline(title_a), normalized_headline(title_b)
    if na and nb:
        ratio = difflib.SequenceMatcher(None, na, nb).ratio()
        wa, wb = set(na.split()), set(nb.split())
        overlap = len(wa & wb) / max(1, min(len(wa), len(wb)))
        if ratio >= 0.78 or (len(wa) >= 4 and overlap >= 0.78):
            return True
    a = story_event_key(channel, title_a, summary_a)
    b = story_event_key(channel, title_b, summary_b)
    if channel == "gaming":
        return bool(a and b and a == b and a.rsplit("|", 1)[-1] in {
            "sales", "legal", "trailer", "release", "delay", "update",
            "studio", "esports", "announcement", "rumor"
        })
    if not a or not b:
        return False
    sa, sb = set(a.split()), set(b.split())
    return len(sa & sb) >= 5 and len(sa & sb) / max(1, min(len(sa), len(sb))) >= 0.72

def recent_duplicate_exists(conn, channel, title, summary="", exclude_url="", posted_only=False):
    rows = conn.execute(
        "SELECT original_title, title, caption FROM queue WHERE channel=? AND status IN (" + ("'posted'" if posted_only else "'pending','posted'") + ") "
        "AND url<>? AND created_at>=? ORDER BY created_at DESC LIMIT 1000",
        (channel, exclude_url or "", (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat())
    ).fetchall()
    for old_original_title, old_title, old_caption in rows:
        comparison_title = old_original_title or old_title
        if same_editorial_event(channel, title, summary, comparison_title, old_caption):
            return True
    return False

# Temporary extraction failures must not permanently mark a URL as seen or
# monopolize the front of the queue every urgent polling cycle.
_ARTICLE_RETRY_AFTER = {}

def defer_article(channel, link, urgent_only=False):
    now = time.monotonic()
    if len(_ARTICLE_RETRY_AFTER) >= 2048:
        for k, expiration in list(_ARTICLE_RETRY_AFTER.items()):
            if expiration <= now:
                _ARTICLE_RETRY_AFTER.pop(k, None)
        if len(_ARTICLE_RETRY_AFTER) >= 2048:
            _ARTICLE_RETRY_AFTER.pop(next(iter(_ARTICLE_RETRY_AFTER)))
    _ARTICLE_RETRY_AFTER[(channel, link)] = now + (1800 if urgent_only else 7200)

# Quiet feeds get a bounded second chance, not a mandatory publication quota.
# Count both already published and ready-to-publish fresh stories.
def ready_story_count(conn, key, now):
    cutoff = (now - timedelta(hours=48)).isoformat()
    waiting = conn.execute(
        "SELECT COUNT(*) FROM queue WHERE channel=? AND status='pending' "
        "AND (published_at='' OR published_at IS NULL OR published_at>=?)",
        (key, cutoff),
    ).fetchone()[0]
    return count_today(conn, key, now, EDITORIAL_TZ) + waiting


def balanced_review_budget(conn, key, urgent_only, now):
    if urgent_only:
        return 1
    return max(MAX_EDITORIAL_REVIEWS_PER_CYCLE, 3) if ready_story_count(conn, key, now) < 2 else MAX_EDITORIAL_REVIEWS_PER_CYCLE


def balanced_editorial(decision, channel, original_title, age_hours, ready):
    # Once the feed has two good stories, return to its existing strict threshold.
    # Only fresh, highly confident, factual B-tier news may fill a quiet feed.
    if off_topic_title(channel, original_title) or off_topic_title(channel, (decision or {}).get("headline_ru", "")):
        return False
    if usable_editorial(decision, QUALITY_SCORE):
        return True
    return bool(ready < 2 and age_hours is not None and 0 <= age_hours <= 24
        and (decision or {}).get("confidence", 0) >= .85
        and usable_editorial(decision, max(MIN_AUTO_PUBLISH_SCORE, 60)))


async def collect_channel(session, key, urgent_only=False):
    if not editorial_provider_available():
        log.info("Editorial providers cooling down; skipping %s collection without spending review slots", key)
        return
    conn = db()
    added = 0
    try:
        candidates = []
        async def load_source(source, feed_url):
            try:
                timeout = aiohttp.ClientTimeout(total=12, connect=5)
                async with session.get(feed_url, headers=HEADERS, timeout=timeout) as response:
                    response.raise_for_status()
                    raw = await response.read()
                feed = await asyncio.to_thread(feedparser.parse, raw)
                found = []
                for entry in list(feed.entries)[:MAX_PER_FEED]:
                    link = clean(entry.get("link", ""))
                    if not link or conn.execute("SELECT 1 FROM seen WHERE url=?", (link,)).fetchone() or conn.execute("SELECT 1 FROM queue WHERE url=?", (link,)).fetchone():
                        continue
                    age_hours = entry_age_hours(entry)
                    if age_hours is not None and age_hours > 48:
                        conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (link, key, datetime.now(timezone.utc).isoformat()))
                        continue
                    title = plain(entry.get("title"))
                    # Some publishers put the full report in content:encoded, not summary.
                    content_blocks = entry.get("content") or []
                    content_text = "\\n\\n".join(
                        plain(block.get("value", "")) for block in content_blocks
                        if isinstance(block, dict) and block.get("value")
                    )
                    summary = content_text or plain(entry.get("summary") or entry.get("description"))
                    if urgent_only and not urgent_candidate(key,title,age_hours):
                        continue  # preserve nonurgent items for normal polling
                    score = score_news(key, title, summary)
                    if not off_topic_title(key, title) and (score or (editorial_ai_configured() and broad_candidate(key, title, summary))):
                        # Broad candidates are not auto-approved; the editorial judge decides their value.
                        found.append((score or 35, source, entry, link, title, summary))
                    else:
                        conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (link, key, datetime.now(timezone.utc).isoformat()))
                # No write transaction may cross an await in another feed task.
                conn.commit()
                return found
            except Exception as exc:
                conn.rollback()
                log.warning("RSS source failed: %s (%s)", source, str(exc)[:180])
                return []
        feeds = [item for item in FEEDS[key] if not urgent_only or item[0] in URGENT_SOURCES[key]]
        batches = await asyncio.gather(*(load_source(source, feed_url) for source, feed_url in feeds))
        candidates = [item for batch in batches for item in batch]
        conn.commit()
        # Highest-value stories first; close scores retain newest-first ordering.
        candidates.sort(key=lambda item: (item[0], getattr(item[2], "published_parsed", None) or (0,)*9), reverse=True)
        editorial_reviews = 0
        review_budget = balanced_review_budget(conn, key, urgent_only, datetime.now(timezone.utc))
        log.info("Editorial review budget for %s: %d (urgent=%s)", key, review_budget, urgent_only)
        for score, source, entry, link, original_title, original_summary in candidates:
            if editorial_reviews >= review_budget:
                log.info("Editorial review budget reached for %s (%d); remaining candidates stay unseen for next cycle", key, editorial_reviews)
                break
            try:
                if _ARTICLE_RETRY_AFTER.get((key, link), 0) > time.monotonic():
                    continue
                if recent_duplicate_exists(conn, key, original_title, original_summary):
                    log.info("Skip syndicated duplicate event (%s): %s", key, original_title)
                    conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (link, key, datetime.now(timezone.utc).isoformat()))
                    conn.commit()
                    continue
                # RSS descriptions are often only one-line teasers. Fetch the linked article
                # before drafting so the post contains the actual reporting and context.
                # Never trust a long RSS description blindly: some publishers inject newsletters,
                # shopping widgets or unrelated promotional copy into the description field.
                rss_paragraphs = [
                    part.strip() for part in re.split(r"[\r\n]+|(?<=[.!?])\s{2,}", plain(original_summary))
                    if len(part.strip()) >= 45 and not PROMO_TEXT.search(part) and not is_author_bio(part)
                    and not re.search(r"cookie preferences|privacy policy|terms of use|all rights reserved", part, re.I)
                ]
                rss_text = "\n\n".join(rss_paragraphs)
                if not article_text_matches_title(original_title, rss_text):
                    rss_text = ""
                article_body = await fetch_article_text(session, link, original_title)
                source_text = article_body if len(article_body) > len(rss_text) else rss_text
                if len(plain(source_text)) < 120 or not article_text_matches_title(original_title, source_text):
                    log.info("Skip article without substantial title-relevant content (%s): %s", key, link)
                    defer_article(key, link, urgent_only or urgent_candidate(key, original_title, entry_age_hours(entry)))
                    continue
                if not editorial_provider_available():
                    break
                if urgent_only and not reserve_urgent_review(conn,key,datetime.now(timezone.utc),EDITORIAL_TZ,URGENT_REVIEW_BUDGET):
                    log.info("Urgent review budget exhausted for %s",key);break
                editorial_reviews += 1
                editorial = await review_story(
                    session, key, original_title, source_text, source_name=source, heuristic_score=score
                ) if source_text else None
                if editorial and editorial.get("provider") == "unavailable":
                    # Provider outages are not editorial rejections. Leave the URL unseen
                    # and stop this batch so the next cycle can retry after cooldown.
                    log.warning("Editorial providers unavailable; preserving remaining %s candidates for retry", key)
                    break
                if not editorial:
                    log.warning("Editorial provider not configured; holding unreviewed item")
                    break
                if editorial:
                    score = editorial["score"]
                    if not balanced_editorial(editorial, key, original_title, entry_age_hours(entry),
                                              ready_story_count(conn, key, datetime.now(timezone.utc))):
                        log.info(
                            "Editorial hold/drop (%s, %s/100, %s, confidence %.2f): %s — %s",
                            editorial["tier"], score, editorial["content_type"],
                            editorial["confidence"], original_title, editorial["reason"]
                        )
                        # Keep a trace of low-priority material for audit, but never auto-publish it.
                        status = "review" if editorial["tier"] == "C" else "rejected"
                        conn.execute("""INSERT OR IGNORE INTO queue
                            (url,channel,caption,photo,score,title,tags,source,published_at,created_at,status,full_text,
                             editorial_tier,content_type,rubric,editorial_reason,editorial_confidence)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (link, key, "", image_url(entry), score, original_title, "", source,
                             "", datetime.now(timezone.utc).isoformat(), status, source_text,
                             editorial["tier"], editorial["content_type"], editorial["rubric"],
                             editorial["reason"], editorial["confidence"]))
                        conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (link, key, datetime.now(timezone.utc).isoformat()))
                        conn.commit()
                        continue
                title = editorial["headline_ru"]
                is_urgent = bool(urgent_candidate(key,original_title,entry_age_hours(entry)) and verified_urgent(editorial,QUALITY_SCORE))
                lead = complete_lead(editorial["lead_ru"], title)
                if urgent_only and not is_urgent and count_today(conn,key,datetime.now(timezone.utc),EDITORIAL_TZ)>=DAILY_CAP:
                    # No ordinary slots left. Preserve the audit trace, avoid translation/API expense.
                    conn.execute("INSERT OR IGNORE INTO queue(url,channel,caption,score,title,source,created_at,status,full_text,editorial_tier,content_type,editorial_reason,editorial_confidence,original_title) VALUES (?,?, '',?,?,?,?,'review',?,?,?,?,?,?)",(link,key,score,title,source,datetime.now(timezone.utc).isoformat(),source_text,editorial["tier"],editorial["content_type"],editorial["reason"],editorial["confidence"],original_title))
                    conn.commit();continue
                if is_urgent:
                    # First alert is self-contained and links to the original source. No long translation or Telegraph delay.
                    summary = ""
                    trailer_link = ""
                else:
                    try:
                        summary = await translate_ru_required(session, source_text[:5200], context="article body") if source_text else ""
                    except Exception as exc:
                        # The editor already returned a factual, complete Russian lead.
                        # Keep that verified post and the original source; omit the unavailable
                        # long translation/Telegraph article instead of re-reviewing the story.
                        log.warning("Long translation unavailable; publishing verified lead and source only (%s)", key)
                        summary = ""
                    trailer_link = await article_trailer_link(session, entry, link, original_title, original_summary)
                decision = editorial or {}
                # Shikimori/Steam enrichment is not article reporting; never append it as news details.
                caption = format_caption(
                    key, source, title, lead, original_title, link, "", trailer_link,
                    editorial_reason=decision.get("reason", "")
                )
                photo = image_url(entry) or await page_image(session, link)
                parsed_date = entry.get("published_parsed") or entry.get("updated_parsed")
                published = datetime(*parsed_date[:6], tzinfo=timezone.utc).isoformat() if parsed_date else ""
                conn.execute("""INSERT OR IGNORE INTO queue
                    (url,channel,caption,photo,score,title,tags,source,published_at,created_at,status,full_text,
                     editorial_tier,content_type,rubric,editorial_reason,editorial_confidence,original_title,quality_version,urgent)
                    VALUES (?,?,?,?,?,?,?,?,?,?, 'pending', ?,?,?,?,?,?,?,1,?)""",
                    (link, key, caption, photo, score, title, extract_tags(key, original_title, title), source,
                     published, datetime.now(timezone.utc).isoformat(), summary,
                     decision.get("tier", ""), decision.get("content_type", "news"),
                     decision.get("rubric", ""), decision.get("reason", ""),
                     decision.get("confidence", 0.0), original_title, int(is_urgent)))
                if conn.execute("SELECT changes()").fetchone()[0] > 0:
                    added += 1
                    if is_urgent: log.info("Verified urgent S-tier story queued (%s): %s", key,title)
                conn.commit()
            except Exception:
                conn.rollback()
                log.exception("Could not prepare queued item: %s", link)
        log.info("Collected %d queued stories for %s", added, key)
    finally:
        conn.close()

async def shikimori_genre_ids(session):
    cached = SHIKIMORI_CACHE.get("_genre_ids")
    if cached:
        return cached
    async with session.get("https://shikimori.one/api/genres", params={"kind": "Anime"},
                           headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
        response.raise_for_status()
        payload = await response.json(content_type=None)
    mapping = {plain(x.get("name")).casefold(): int(x.get("id") or 0)
               for x in payload if isinstance(x, dict) and x.get("id")}
    SHIKIMORI_CACHE["_genre_ids"] = mapping
    return mapping

def anime_poster_url(item):
    path = (item.get("image") or {}).get("original") or (item.get("image") or {}).get("preview") or ""
    if path.startswith("//"): return "https:" + path
    if path.startswith("/"): return "https://shikimori.one" + path
    return path if path.startswith("https://") else ""

async def genre_anime_candidates(session, genre_id, order):
    async with session.get("https://shikimori.one/api/animes",
        params={"genre": str(genre_id), "kind": "tv,movie,ova,ona,special",
                "order": order, "limit": 50, "score": "7"},
        headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)
    return data if isinstance(data, list) else []

async def build_genre_digest(session, local_date):
    index = (local_date.date().toordinal() // GENRE_ROTATION_DAYS) % len(GENRE_ROTATION)
    genre_ru, genre_en, genre_tag = GENRE_ROTATION[index]
    try:
        genre_id = (await shikimori_genre_ids(session)).get(genre_en.casefold())
        if not genre_id:
            raise ValueError("Shikimori genre not found: " + genre_en)
        popular_raw, ranked_raw = await asyncio.gather(
            genre_anime_candidates(session, genre_id, "popularity"),
            genre_anime_candidates(session, genre_id, "ranked"))
        merged = {}
        for item in popular_raw + ranked_raw:
            try:
                aid, score = int(item.get("id") or 0), float(item.get("score") or 0)
            except (TypeError, ValueError):
                continue
            if aid and score >= 7:
                merged[aid] = item
        items = list(merged.values())
        popular_pool = sorted(
            (x for x in items if 0 < int(x.get("popularity") or 0) <= 5000),
            key=lambda x: int(x.get("popularity") or 999999))
        popular_ids = {int(x.get("id") or 0) for x in popular_pool}
        hidden_pool = sorted(
            (x for x in items if int(x.get("popularity") or 0) > 5000
             and int(x.get("id") or 0) not in popular_ids
             and float(x.get("score") or 0) >= GENRE_DIGEST_MIN_SCORE),
            key=lambda x: (-float(x.get("score") or 0), -int(x.get("popularity") or 0)))

        history_conn = db()
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
            recent = {
                section: {int(row[0]) for row in history_conn.execute(
                    "SELECT anime_id FROM genre_digest_history WHERE section=? AND published_at>=?",
                    (section, cutoff)).fetchall()}
                for section in ("popular", "hidden")
            }
            all_history = {
                (section, int(row[0])): row[1] for section in ("popular", "hidden")
                for row in history_conn.execute(
                    "SELECT anime_id, published_at FROM genre_digest_history WHERE section=?",
                    (section,)).fetchall()
            }
        finally:
            history_conn.close()

        def choose_fresh(pool, section):
            fresh = [x for x in pool if int(x.get("id") or 0) not in recent[section]]
            selected = fresh[:5]
            if len(selected) < 5:
                remaining = [x for x in pool if x not in selected]
                remaining.sort(key=lambda x: all_history.get((section, int(x.get("id") or 0)), ""))
                selected.extend(remaining[:5-len(selected)])
            return selected

        popular = choose_fresh(popular_pool, "popular")
        popular_ids = {int(x.get("id") or 0) for x in popular}
        hidden_pool = [x for x in hidden_pool if int(x.get("id") or 0) not in popular_ids]
        hidden = choose_fresh(hidden_pool, "hidden")
        if not popular and not hidden: return None
        lines = [f"🎯 <b>АНИМЕ-ПОДБОРКА: {html.escape(genre_ru.upper())}</b>",
                 f"<i>Жанр дня · {local_date.strftime('%d.%m.%Y')}</i>", "",
                 "🔥 <b>5 популярных тайтлов</b>"]
        for n, item in enumerate(popular, 1):
            name = html.escape(plain(item.get("russian") or item.get("name") or "Без названия"))
            score, rank = float(item.get("score") or 0), int(item.get("popularity") or 0)
            lines.append(f"{n}. <b>{name}</b> — ⭐ {score:.2f}/10" + (f" · №{rank} по популярности" if rank else ""))
        lines += ["", "💎 <b>5 менее популярных, но высокооценённых</b>",
                  f"<i>Оценка Shikimori от {GENRE_DIGEST_MIN_SCORE:.1f}/10</i>"]
        for n, item in enumerate(hidden, 1):
            name = html.escape(plain(item.get("russian") or item.get("name") or "Без названия"))
            score, rank = float(item.get("score") or 0), int(item.get("popularity") or 0)
            lines.append(f"{n}. <b>{name}</b> — ⭐ {score:.2f}/10" + (f" · №{rank} по популярности" if rank else ""))
        lines += ["", "#Аниме #Подборка #Жанр", genre_tag,
                  "<i>Оценки и популярность — данные Shikimori, ориентир сообщества.</i>",
                  '<a href="https://shikimori.one">Источник данных: Shikimori</a>']
        caption = "\n".join(lines)
        photo = next((anime_poster_url(x) for x in popular + hidden if anime_poster_url(x)), None)
        selected = [(int(x.get("id") or 0), "popular") for x in popular]
        selected += [(int(x.get("id") or 0), "hidden") for x in hidden]
        return caption, photo, f"genre-digest:{local_date.date().isoformat()}", selected, genre_ru
    except Exception:
        log.exception("Could not build daily genre digest for %s", genre_ru)
        return None

async def russian_anime_title(session, title):
    """Resolve a verified Russian title from Shikimori; never machine-invent one."""
    query = plain(title)[:100]
    if not query:
        return ""
    cache_key = "week-title:" + query.casefold()
    if cache_key in SHIKIMORI_CACHE:
        return SHIKIMORI_CACHE[cache_key]
    try:
        async with session.get(
            "https://shikimori.one/api/animes",
            params={"search": query, "limit": 5, "order": "popularity"},
            headers=HEADERS, timeout=HTTP_TIMEOUT,
        ) as response:
            response.raise_for_status()
            results = await response.json(content_type=None)
        match = next((item for item in results if
                      anime_title_matches(item.get("name", ""), query, "") or
                      anime_title_matches(item.get("russian", ""), query, "")), None)
        russian = plain(match.get("russian") or "") if match else ""
        if russian and russian.casefold() != query.casefold():
            SHIKIMORI_CACHE[cache_key] = russian
            return russian
    except Exception:
        log.debug("Russian schedule title lookup failed for %s", query, exc_info=True)
    SHIKIMORI_CACHE[cache_key] = ""
    return ""


async def build_anime_week(session, now, launch_issue=False):
    """Build the weekly episode schedule from AniList's airing schedule API."""
    try:
        start_ts = int(now.timestamp())
        end_ts = int((now + timedelta(days=7)).timestamp())
        query = """
        query ($page: Int, $perPage: Int, $from: Int, $to: Int) {
          Page(page: $page, perPage: $perPage) {
            airingSchedules(airingAt_greater: $from, airingAt_lesser: $to, sort: TIME) {
              airingAt
              episode
              media {
                title { romaji english native }
                siteUrl
                format
                popularity
                averageScore
              }
            }
          }
        }
        """
        async with session.post(
            "https://graphql.anilist.co",
            json={"query": query, "variables": {"page": 1, "perPage": 50, "from": start_ts, "to": end_ts}},
            headers={**HEADERS, "Content-Type": "application/json"},
            timeout=HTTP_TIMEOUT
        ) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)

        schedules = payload.get("data", {}).get("Page", {}).get("airingSchedules", [])
        entries = []
        for item in schedules:
            media = item.get("media") or {}
            titles = media.get("title") or {}
            title = plain(titles.get("english") or titles.get("romaji") or titles.get("native") or "")
            if not title:
                continue
            try:
                dt = datetime.fromtimestamp(int(item["airingAt"]), timezone.utc).astimezone(EDITORIAL_TZ)
                episode = int(item.get("episode") or 0)
            except (KeyError, TypeError, ValueError, OSError):
                continue
            entries.append((dt, title, episode, media.get("siteUrl"), int(media.get("popularity") or 0)))

        if not entries:
            log.warning("Anime week skipped: AniList returned no airing schedule for the next 7 days")
            return None

        # Resolve Russian names in parallel with a small concurrency cap.
        title_gate = asyncio.Semaphore(5)
        async def resolve_entry(entry):
            async with title_gate:
                russian = await russian_anime_title(session, entry[1])
            if russian:
                return (entry[0], f"{entry[1]} ({russian})", entry[2], entry[3], entry[4])
            return entry
        entries = await asyncio.gather(*(resolve_entry(entry) for entry in entries))

        by_day = {}
        for entry in entries:
            by_day.setdefault(entry[0].date(), []).append(entry)
        entries = []
        for day_entries in by_day.values():
            day_entries.sort(key=lambda row: (row[4] * -1, row[2]))
            # Keep the weekly digest readable on mobile; prioritize popular scheduled titles.
            entries.extend(day_entries[:8])
        entries.sort(key=lambda row: (row[0], row[1].casefold()))
        weekdays = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
        heading = "🚀 <b>АНИМЕ-НЕДЕЛЯ</b>" if launch_issue else "📅 <b>АНИМЕ-НЕДЕЛЯ</b>"
        lines = [
            heading,
            f"<i>{now.strftime('%d.%m')} — {(now + timedelta(days=7)).strftime('%d.%m')} · время московское</i>",
            "",
            "Главные премьеры и новые серии ближайших семи дней:",
            ""
        ]
        current_day = None
        for dt, title, episode, url, _popularity in entries:
            if dt.date() != current_day:
                current_day = dt.date()
                lines.append(f"🗓 <b>{weekdays[dt.weekday()].capitalize()}, {dt.strftime('%d.%m')}</b>")
            safe_title = html.escape(title)
            title_html = f'<a href="{html.escape(url, quote=True)}">{safe_title}</a>' if url else f"<b>{safe_title}</b>"
            lines.append(f"• {dt.strftime('%H:%M')} — {title_html} · серия {episode}")
        lines += [
            "",
            "<i>Время московское. Даты и номера серий предоставлены AniList и могут корректироваться.</i>",
            "",
            "#АнимеНеделя #АнимеРасписание",
            '<a href="https://anilist.co">Источник расписания: AniList</a>'
        ]
        return "\n".join(lines)
    except Exception:
        log.exception("Could not build weekly anime schedule from AniList")
        return None

async def anime_week_worker(bot, session):
    while True:
        try:
            now = datetime.now(EDITORIAL_TZ)
            date_key = now.date().isoformat()
            monday = now.weekday() == 0
            conn = db()
            try:
                last_key = setting(conn, "last_anime_week_issue", "")
            finally:
                conn.close()
            # One launch issue on the first enabled run date, then every Monday.
            launch_key = os.getenv("ANIME_WEEK_LAUNCH_DATE", "2026-12-03").strip()
            is_launch_day = bool(launch_key and date_key == launch_key)
            due = monday or is_launch_day
            issue_key = ("launch-v4:" if is_launch_day else "monday-v4:") + date_key
            if due and last_key != issue_key and not PAUSED["anime"]:
                caption = await build_anime_week(session, now, launch_issue=is_launch_day)
                if caption:
                    await publish_editorial(bot, CHANNELS["anime"], caption, session=session)
                    conn = db()
                    try:
                        set_setting(conn, "last_anime_week_issue", issue_key)
                    finally:
                        conn.close()
                    log.info("Published anime week issue: %s", issue_key)
            await asyncio.sleep(45)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Anime week worker failed")
            await asyncio.sleep(60)

async def genre_digest_worker(bot, session):
    while True:
        try:
            now = datetime.now(EDITORIAL_TZ)
            scheduled = now.replace(hour=GENRE_DIGEST_HOUR, minute=GENRE_DIGEST_MINUTE, second=0, microsecond=0)
            if now >= scheduled and not PAUSED["anime"]:
                conn = db()
                try:
                    date_key = now.date().isoformat()
                    last_date = setting(conn, "last_genre_digest_date", "")
                finally:
                    conn.close()
                if last_date != date_key:
                    result = await build_genre_digest(session, now)
                    if result:
                        caption, photo, digest_key, selected, genre_ru = result
                        await publish_editorial(bot, CHANNELS["anime"], caption, photo=photo, session=session)
                        conn = db()
                        try:
                            published_at = datetime.now(timezone.utc).isoformat()
                            conn.executemany(
                                "INSERT OR REPLACE INTO genre_digest_history (anime_id,genre,section,published_at) VALUES (?,?,?,?)",
                                [(anime_id, genre_ru, section, published_at) for anime_id, section in selected])
                            set_setting(conn, "last_genre_digest_date", date_key)
                            conn.commit()
                        finally:
                            conn.close()
                        log.info("Published daily anime genre digest: %s (%d titles)", digest_key, len(selected))
            await asyncio.sleep(45)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Genre digest worker failed")
            await asyncio.sleep(60)

async def collect_worker(session):
    last_normal=-float("inf")
    while True:
        now_mono=asyncio.get_running_loop().time(); normal_due=now_mono-last_normal>=POLL_INTERVAL*60
        if normal_due:last_normal=now_mono
        for key in ("anime", "gaming"):
            if PAUSED[key]:continue
            try:
                with closing(db()) as check_conn:
                    daily=count_today(check_conn,key,datetime.now(timezone.utc),EDITORIAL_TZ)
                    normal_room=daily<DAILY_CAP and pending_count(check_conn,key)<DAILY_CAP
                    urgent_room=daily<DAILY_CAP+URGENT_EXTRA
                    setting_key='urgent_reviews:'+key+':'+datetime.now(EDITORIAL_TZ).date().isoformat()
                    review_room=int(setting(check_conn,setting_key,'0'))<URGENT_REVIEW_BUDGET
                if normal_due and normal_room:
                    await collect_channel(session,key)
                    if key=="gaming":await collect_store_promotions(session)
                elif urgent_room and review_room:
                    await collect_channel(session,key,urgent_only=True)
            except Exception:
                log.exception("Collection failed for %s",key)
        await asyncio.sleep(min(URGENT_POLL,POLL_INTERVAL)*60)


def pending_count(conn, channel):
    return conn.execute("SELECT COUNT(*) FROM queue WHERE status='pending' AND channel=?", (channel,)).fetchone()[0]

def compact_legacy_caption(channel, caption, fallback_title, url):
    """Rebuild queued pre-redesign posts so the old backlog cannot leak the broken layout."""
    if "<tg-spoiler>" in (caption or "") and len(caption or "") <= 1024:
        return caption
    if "Первоисточник" not in (caption or "") and "Читать полностью в источнике" not in (caption or "") and len(caption or "") <= 1024:
        return caption
    bold = re.findall(r"<b>(.*?)</b>", caption or "", re.S)
    category = bold[0] if bold else ("🎮 ИГРОВЫЕ НОВОСТИ" if channel == "gaming" else "✨ АНИМЕ")
    title = html.unescape(re.sub(r"<[^>]+>", "", bold[1])).strip() if len(bold) > 1 else plain(fallback_title)
    source_match = re.search(r"Источник:\s*([^<·]+)", caption or "")
    source = plain(source_match.group(1)) if source_match else ("Steam" if "store.steampowered.com" in url else "Первоисточник")
    link_match = re.search(r'href=["\']([^"\']+)["\'][^>]*>(?:Читать полностью в источнике|Первоисточник)', caption or "", re.I)
    source_url = html.unescape(link_match.group(1)) if link_match else url
    body = caption or ""
    if len(bold) > 1:
        body = body.split(bold[1], 1)[-1]
    body = re.sub(r"<a\b[^>]*>.*?</a>", " ", body, flags=re.I | re.S)
    body = re.sub(r"Источник:.*$", " ", body, flags=re.I | re.S)
    body = re.sub(r"#\w+", " ", body)
    body = plain(body)
    body = re.sub(r"Наше сообщество в Discord.*$", "", body, flags=re.I)
    if len(body) < 80:
        body = "Подробности события и дополнительный контекст доступны в первоисточнике."
    rebuilt = format_caption(channel, source, title or plain(fallback_title), body, title or fallback_title, source_url)
    return rebuilt


async def publish_one(bot, session):
    conn = db()
    try:
        now = datetime.now(timezone.utc)
        last = setting(conn, "last_post_at", "")
        # Strict, fresh S-tier stories may bypass pacing and reserve at most two extra daily slots.
        urgent_rows=conn.execute("SELECT id,url,channel,caption,photo,title,full_text FROM queue WHERE status='pending' AND urgent=1 AND quality_version=1 AND score>=90 AND editorial_confidence>=0.9 AND content_type='news' AND published_at>=? ORDER BY score DESC, published_at DESC LIMIT 20",((now-timedelta(hours=6)).isoformat(),)).fetchall()
        urgent_row=next((x for x in urgent_rows if not PAUSED.get(x[2],False) and count_today(conn,x[2],now,EDITORIAL_TZ)<DAILY_CAP+URGENT_EXTRA),None)
        if urgent_row:
            row = urgent_row
            log.info("Urgent publication bypasses cooldown: %s", row[1])
        else:
            if last:
                try:
                    if (now - datetime.fromisoformat(last)).total_seconds() < POST_INTERVAL * 60: return
                except ValueError: pass
            last_channel = setting(conn, "last_channel", "gaming")
            # Alternate channels when both have items; do not let one channel monopolize the queue.
            preferred = "anime" if last_channel == "gaming" else "gaming"
            order = [preferred, "gaming" if preferred == "anime" else "anime"]
            row = None
            for key in order:
                if PAUSED[key] or count_today(conn,key,now,EDITORIAL_TZ)>=DAILY_CAP: continue
                row = conn.execute("SELECT id,url,channel,caption,photo,title,full_text FROM queue WHERE status='pending' AND channel=? AND (published_at='' OR published_at IS NULL OR published_at>=?) ORDER BY CASE WHEN published_at IS NULL OR published_at='' THEN created_at ELSE published_at END DESC, score DESC, created_at DESC LIMIT 1", (key, (now - timedelta(hours=48)).isoformat())).fetchone()
                # End the read snapshot before upgrading this connection to a writer.
                # In WAL mode a concurrent commit can otherwise cause SQLITE_BUSY_SNAPSHOT.
                conn.commit()
                expiration = (now - timedelta(hours=48)).isoformat()
                # Avoid acquiring a write lock every twenty seconds for a no-op UPDATE.
                if conn.execute("SELECT 1 FROM queue WHERE channel=? AND status='pending' AND published_at<>'' AND published_at IS NOT NULL AND published_at<? LIMIT 1", (key, expiration)).fetchone():
                    conn.execute("UPDATE queue SET status='expired' WHERE channel=? AND status='pending' AND published_at<>'' AND published_at IS NOT NULL AND published_at<?", (key, expiration))
                    conn.commit()
                if row: break
        if not row: return
        item_id, url, key, caption, photo, title, full_text = row
        compacted = compact_legacy_caption(key, caption, title, url)
        if compacted != caption:
            caption = compacted
            conn.execute("UPDATE queue SET caption=? WHERE id=?", (caption, item_id))
            conn.commit()
        if recent_duplicate_exists(conn, key, title, caption, exclude_url=url, posted_only=True):
            conn.execute("UPDATE queue SET status='duplicate' WHERE id=?", (item_id,))
            conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (url, key, now.isoformat()))
            conn.commit()
            log.info("Suppressed duplicate editorial event: %s", title)
            return
        try:
            outcome = await publish_editorial(bot, CHANNELS[key], caption, photo=photo, session=session, full_text=full_text, source_url=url, urgent=bool(urgent_row))
            if outcome == "cap": return
            if outcome == "duplicate":
                conn.execute("UPDATE queue SET status='duplicate' WHERE id=?",(item_id,));conn.commit();return
        except Exception:
            log.exception("Publish failed: %s", url)
            return
        stamp = now.isoformat()
        conn.execute("UPDATE queue SET status='posted', posted_at=? WHERE id=?", (stamp, item_id))
        conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (url, key, stamp))
        set_setting(conn, "last_post_at", stamp)
        set_setting(conn, "last_channel", key)
        conn.commit()
        log.info("Published %s item %s", key, url)
    finally:
        conn.close()

async def publisher_worker(bot, session):
    while True:
        try: await publish_one(bot, session)
        except Exception: log.exception("Publisher loop failed")
        await asyncio.sleep(20)

def admin(message):
    return bool(message.from_user and message.from_user.id in ADMINS)

async def start(message):
    await message.answer("NewsMuds: два канала, отбор новостей, перевод на русский и публикация из очереди без спама. Команды: /status, /queue.")

async def show_id(message):
    await message.answer("Твой Telegram ID: " + str(message.from_user.id if message.from_user else "неизвестен"))

async def sources(message):
    if not admin(message): return
    lines = ["AniMuds:"] + [f"• {n}: {u}" for n,u in FEEDS["anime"]] + ["", "GameMuds — RSS:"] + [f"• {n}: {u}" for n,u in FEEDS["gaming"]] + ["", "GameMuds — раздачи и скидки:"] + [f"• {n}: {u}" for n,u in STORE_SOURCES] + [f"• Порог большой скидки Steam: {STEAM_BIG_DISCOUNT}%"]
    await message.answer("\n".join(lines), disable_web_page_preview=True)

async def status(message):
    if not admin(message): return
    conn = db()
    try:
        await message.answer(
            f"AniMuds: {'пауза' if PAUSED['anime'] else 'активен'} · очередь {pending_count(conn,'anime')} · лимит {DAILY_CAP}/день\n"
            f"GameMuds: {'пауза' if PAUSED['gaming'] else 'активен'} · очередь {pending_count(conn,'gaming')} · лимит {DAILY_CAP}/день\n"
            f"Сбор: раз в {POLL_INTERVAL} мин. · Публикация: раз в {POST_INTERVAL} мин. · Перевод: {'включён' if TRANSLATE else 'выключен'}\n"
            f"ИИ-редактор: {'включён' if editorial_ai_configured() else 'не настроен'} · порог публикации: {QUALITY_SCORE}/100\n"
            f"Аниме-подборка: ежедневно в {GENRE_DIGEST_HOUR:02d}:{GENRE_DIGEST_MINUTE:02d} · часовой пояс {EDITORIAL_TZ.key} · жанр меняется раз в {GENRE_ROTATION_DAYS} дня"
        )
    finally: conn.close()

async def queue_command(message):
    if not admin(message): return
    conn = db()
    try:
        rows = conn.execute("SELECT channel,score,title FROM queue WHERE status='pending' ORDER BY score DESC,created_at ASC LIMIT 12").fetchall()
        if not rows:
            await message.answer("Очередь пуста.")
            return
        lines = ["<b>Очередь публикаций:</b>"]
        for key, score, title in rows:
            priority = "🚨 СРОЧНО" if score >= 200 else f"{score}/100"
            lines.append(f"• {'AniMuds' if key == 'anime' else 'GameMuds'} · {priority} — {html.escape(title[:100])}")
        await message.answer("\n".join(lines))
    finally: conn.close()

async def editorial_review_queue(message):
    """Show low-priority C-tier stories held for a human editorial decision."""
    if not admin(message):
        return
    conn = db()
    try:
        rows = conn.execute(
            "SELECT id,channel,score,title,content_type,rubric,editorial_reason,editorial_confidence,url "
            "FROM queue WHERE status='review' ORDER BY created_at DESC LIMIT 10"
        ).fetchall()
        if not rows:
            await message.answer("Очередь редакторской проверки пуста.")
            return
        lines = ["<b>Материалы на редакторской проверке:</b>"]
        for item_id, channel, score, title, kind, rubric, reason, confidence, url in rows:
            lines.append(
                f"\n<b>#{item_id} · {'AniMuds' if channel == 'anime' else 'GameMuds'} · C ({score}/100)</b>\n"
                f"{html.escape(title[:180])}\n"
                f"Тип: {html.escape(kind or 'не определён')} · рубрика: {html.escape(rubric or 'не определена')}\n"
                f"Причина: {html.escape(reason or 'нужна проверка')} · уверенность: {confidence:.0%}\n"
                f'<a href="{html.escape(url, quote=True)}">Источник</a>'
            )
        await message.answer("\n".join(lines), disable_web_page_preview=True)
    finally:
        conn.close()


async def set_post_interval(message):
    global POST_INTERVAL
    if not admin(message): return
    raw = (message.text or "").partition(" ")[2].strip()
    if raw not in ("2", "5", "10", "90", "120"):
        await message.answer("Использование: /setpostinterval 2, 5, 10, 90 или 120")
        return
    POST_INTERVAL = int(raw)
    await message.answer(f"Интервал публикации установлен: {POST_INTERVAL} мин.")

async def pause(message):
    if not admin(message): return
    target = (message.text or "").partition(" ")[2].strip().lower() or "all"
    if target in ("anime", "animuds", "all"): PAUSED["anime"] = True
    if target in ("gaming", "gamemuds", "all"): PAUSED["gaming"] = True
    await message.answer("Пауза: " + target)

async def resume(message):
    if not admin(message): return
    target = (message.text or "").partition(" ")[2].strip().lower() or "all"
    if target in ("anime", "animuds", "all"): PAUSED["anime"] = False
    if target in ("gaming", "gamemuds", "all"): PAUSED["gaming"] = False
    await message.answer("Возобновлено: " + target)

async def testpost(message):
    """Send a real layout preview: concise lead + expandable details + one Discord CTA."""
    if not admin(message):
        return
    target = (message.text or "").partition(" ")[2].strip().lower() or "all"
    if target not in ("all", "anime", "animuds", "gaming", "gamemuds"):
        await message.answer("Использование: /testpost [anime|gaming|all]")
        return

    samples = {
        "anime": (
            "✨ <b>ТЕСТ ОФОРМЛЕНИЯ · ANIMUDS</b>",
            "<b>Новый сезон любимого сериала: что важно знать перед просмотром</b>",
            "Студия объявила продолжение истории. В короткой версии — только главное: подтверждён сам проект, а точная дата премьеры пока не названа.",
            "В полном материале редакция обычно раскрывает контекст анонса, кто работает над проектом, что известно о сюжете и составе команды, какие детали подтверждены официально, а какие пока остаются слухами. Здесь также будут указаны японское и русское названия тайтла, если они подтверждены каталогом, и ссылки на первоисточники. Это демонстрационный текст, а не реальная новость."
        ),
        "gaming": (
            "🎮 <b>ТЕСТ ОФОРМЛЕНИЯ · GAMEMUDS</b>",
            "<b>Студия показала новый проект — разбираем главное</b>",
            "Коротко: разработчики представили игру и поделились первыми подробностями. Дата выхода и список платформ будут указаны только после официального подтверждения.",
            "В подробной части настоящей публикации будут разобраны жанр и сеттинг, ключевые особенности игрового процесса, заявленные платформы, окно релиза, планы разработчиков и важные ограничения. Отдельно отметим, что именно подтверждено первоисточником, а что пока неизвестно. Здесь же появится ссылка на оригинальную публикацию и трейлер, если он доступен. Это демонстрационный текст, а не реальная новость."
        )
    }

    targets = ("anime", "gaming") if target == "all" else (("anime",) if target in ("anime", "animuds") else ("gaming",))
    for key in targets:
        label, title, lead, details = samples[key]
        body = (
            f"{label}\n\n"
            f"{title}\n\n"
            f"<b>Коротко</b>\n{lead}\n\n"
            f"<tg-spoiler>📖 <b>Подробности — нажми, чтобы раскрыть</b>\n\n{details}</tg-spoiler>\n\n"
            f"━━━━━━━━━━━━\n"
            f"{'#Аниме #ТестОформления' if key == 'anime' else '#Игры #ТестОформления'}\n"
            f'<a href="https://discord.gg/7jmdjDprM">💬 Наш Discord · присоединяйся к сообществу</a>'
        )
        await message.bot.send_message(
            CHANNELS[key], body, disable_web_page_preview=True
        )
    await message.answer("Готово: тестовый пост отправлен в " + (", ".join("AniMuds" if x == "anime" else "GameMuds" for x in targets)) + ". Проверь спойлер и Discord-ссылку внутри одного сообщения.")

async def test_rubrics(message):
    """Publish one clearly marked layout sample for every editorial rubric."""
    if not admin(message):
        return
    posts = [
        ("🎂 АНИМЕ-КАЛЕНДАРЬ", """🎂 <b>ТЕСТ · АНИМЕ-КАЛЕНДАРЬ</b>

<b>Сегодня отмечаем день рождения персонажа</b>

🎉 <b>Имя персонажа</b>
Тайтл: <i>Название аниме</i>
Дата: 3 декабря

Короткая справка о персонаже: чем он запомнился зрителям, какую роль играет в истории и за что его любят.

#АнимеКалендарь #ДеньРождения"""),
        ("📅 АНИМЕ-НЕДЕЛЯ", """📅 <b>ТЕСТ · АНИМЕ-НЕДЕЛЯ</b>

<i>3–9 декабря · время московское</i>

Главное расписание ближайшей недели:

<b>ЧЕТВЕРГ, 3 ДЕКАБРЯ</b>
• 18:00 — <b>Название тайтла</b> · новая серия
• 21:30 — <b>Название тайтла</b> · премьера

<b>ПЯТНИЦА, 4 ДЕКАБРЯ</b>
• 19:00 — <b>Название тайтла</b> · новая серия

⭐ <b>На что обратить внимание</b>
Короткая редакционная рекомендация недели и объяснение, почему стоит присмотреться к релизу.

<i>Время и расписание в тестовом примере условные.</i>
#АнимеНеделя #Расписание"""),
        ("🏢 ЗА КАДРОМ СТУДИЙ", """🏢 <b>ТЕСТ · ЗА КАДРОМ СТУДИЙ</b>

<b>Как работает аниме-студия: от раскадровки до финального кадра</b>

🎬 <b>Студия:</b> название студии

• Чем известна и какие проекты выпускала
• Кто отвечает за ключевые этапы производства
• Какая визуальная особенность отличает её работы

<b>Почему это интересно:</b> короткое объяснение, как производственные решения отражаются на самом аниме.

#АнимеСтудии #ПроизводствоАниме"""),
        ("📚 МАНГА-РАДАР", """📚 <b>ТЕСТ · МАНГА-РАДАР</b>

<b>Что происходит в мире манги</b>

🆕 <b>Название манги</b>
Событие: вышла новая глава / объявлена адаптация / завершилась серия.

Коротко о том, что произошло, почему это важно для читателей и где следить за официальными обновлениями.

🔎 <b>Статус:</b> продолжается
#Манга #МангаРадар"""),
        ("🏆 ЕЖЕНЕДЕЛЬНЫЙ РЕЙТИНГ", """🏆 <b>ТЕСТ · РЕЙТИНГ НЕДЕЛИ</b>

<b>Самые обсуждаемые тайтлы недели</b>

1. <b>Название тайтла</b> — показатель / место
2. <b>Название тайтла</b> — показатель / место
3. <b>Название тайтла</b> — показатель / место
4. <b>Название тайтла</b> — показатель / место
5. <b>Название тайтла</b> — показатель / место

<i>Рейтинг строится по указанному источнику и периоду. Это не редакционная оценка качества.</i>
#АнимеРейтинг #ТопАниме"""),
        ("⏳ В ЭТОТ ДЕНЬ В АНИМЕ", """⏳ <b>ТЕСТ · В ЭТОТ ДЕНЬ В АНИМЕ</b>

<b>3 декабря — дата в истории аниме</b>

📌 <b>Событие или премьера</b>

Что произошло в этот день: краткая историческая справка, название произведения и значение события для индустрии или поклонников.

💬 <b>Интересный факт:</b> один дополнительный факт, который помогает взглянуть на событие шире.

#ЭтотДеньВАниме #ИсторияАниме"""),
        ("🎯 ЖАНРОВАЯ ПОДБОРКА", """🎯 <b>ТЕСТ · АНИМЕ-ПОДБОРКА: ФЭНТЕЗИ</b>

<i>Два взгляда на один жанр</i>

🔥 <b>Популярные тайтлы</b>
1. <b>Название аниме</b> — ⭐ 9.0/10
2. <b>Название аниме</b> — ⭐ 8.8/10
3. <b>Название аниме</b> — ⭐ 8.6/10

💎 <b>Менее известные, но высокооценённые</b>
1. <b>Название аниме</b> — ⭐ 8.5/10
2. <b>Название аниме</b> — ⭐ 8.3/10
3. <b>Название аниме</b> — ⭐ 8.1/10

<i>Оценки и популярность сопровождаются указанием источника.</i>
#Аниме #Подборка #Фэнтези"""),
        ("📰 ЛЕНТА НОВОСТЕЙ", """📰 <b>ТЕСТ · НОВОСТЬ ANI MUDS</b>

<b>Официально объявлен новый проект по известной франшизе</b>

Короткий лид: главное событие в одном-двух предложениях.

<b>Что известно:</b>
• подтверждённая информация
• дата или окно выхода, если объявлены
• студия и участники производства, если известны

<b>Контекст:</b> почему новость важна и что пока остаётся неизвестным.

<a href="https://example.com">Источник новости</a>
#Аниме #Новости"""),
    ]
    for index, (rubric, body) in enumerate(posts):
        await send_long_text(message.bot, CHANNELS["anime"], body)
        await asyncio.sleep(1.2)
    gaming_sample = """🎮 <b>ТЕСТ · GAMEMUDS</b>

<b>Заголовок игровой новости</b>

Коротко о подтверждённом событии: анонс, дата релиза, крупное обновление или важное событие индустрии.

<b>Главное:</b>
• что произошло
• кого касается
• когда ждать подробностей

<a href="https://example.com">Источник новости</a>
#Игры #Новости"""
    await send_long_text(message.bot, CHANNELS["gaming"], gaming_sample)
    await message.answer(f"Тестовые публикации отправлены: {len(posts)} рубрик AniMuds и 1 пример GameMuds. Все материалы помечены «ТЕСТ»; фактические данные в макетах условные.")


RUBRIC_PUBLISH_LOCK = asyncio.Lock()

async def _rubric_rss_item(session, pattern, channel_key="anime", rubric_key=None, anniversary_only=False, excluded_links=None):
    """Return the first fully verified recent RSS story, trying alternatives when one page is unusable."""
    if not editorial_provider_available():
        return None
    async def load_feed(source, feed_url):
        try:
            timeout = aiohttp.ClientTimeout(total=12, connect=5)
            async with session.get(feed_url, headers=HEADERS, timeout=timeout) as response:
                response.raise_for_status()
                raw = await response.read()
            feed = await asyncio.to_thread(feedparser.parse, raw)
            found = []
            for entry in list(feed.entries)[:MAX_PER_FEED]:
                title = plain(entry.get("title"))
                summary = plain(entry.get("summary") or entry.get("description"))
                link = clean(entry.get("link", ""))
                if not link or not title or off_topic_title(channel_key,title) or not pattern.search(title + " " + summary):
                    continue
                if rubric_key and classify_game_rubric(title, summary) != rubric_key:
                    continue
                if anniversary_only and not is_anniversary_material(title, summary):
                    continue
                if excluded_links and link in excluded_links:
                    continue
                age = entry_age_hours(entry)
                if age is not None and age > 72:
                    continue
                found.append((age if age is not None else 9999, source, entry, title, summary, link))
            return found
        except Exception as exc:
            log.warning("Rubric RSS source unavailable: %s (%s)", source, str(exc)[:180])
            return []

    batches = await asyncio.gather(*(load_feed(source, url) for source, url in FEEDS[channel_key]))
    candidates = [item for batch in batches for item in batch]
    candidates.sort(key=lambda x: x[0])

    # Do not stop at the newest headline: syndicated feeds often contain pages whose
    # article body is blocked, too short, or unrelated. Try the next candidate instead.
    attempted = set()
    for _, source, entry, title, summary, link in candidates:
        if link in attempted or (excluded_links and link in excluded_links):
            continue
        attempted.add(link)
        if len(attempted)>3: break
        with closing(db()) as check_conn:
            if recent_duplicate_exists(check_conn,channel_key,title,summary) or check_conn.execute("SELECT 1 FROM telegram_publications WHERE source_url=?",(link,)).fetchone():continue
        rss_text = "" if PROMO_TEXT.search(plain(summary)) or is_author_bio(summary) else plain(summary)
        if not article_text_matches_title(title, rss_text):
            rss_text = ""
        try:
            body = await fetch_article_text(session, link, title)
        except Exception as exc:
            log.debug("Rubric article fetch failed: %s (%s)", link, str(exc)[:160])
            body = ""
        article = body if len(body) > len(rss_text) else rss_text
        if len(article) < 220 or not article_text_matches_title(title, article):
            log.info("Rubric candidate rejected: insufficient or title-mismatched article (%s)", title[:180])
            continue

        # Rubric RSS items must pass the same factual editorial gate as the main news feed.
        # No configured model, non-news content, low confidence, or weak score means skip.
        try:
            decision = await review_story(
                session, channel_key, title, article, source_name=source, heuristic_score=0
            )
        except Exception as exc:
            log.warning("Rubric editorial review failed; skipping candidate %s: %s", link, str(exc)[:180])
            continue
        if not decision or decision.get("provider") == "unavailable":
            log.info("Rubric held: editorial providers unavailable (%s)", source)
            break
        if not usable_editorial(decision,QUALITY_SCORE) or off_topic_title(channel_key,decision.get("headline_ru", "")):
            log.info(
                "Rubric candidate rejected by editorial gate: score=%s type=%s factual=%s confidence=%.2f reason=%s title=%s",
                decision.get("score"), decision.get("content_type"),
                decision.get("is_factual_news"), float(decision.get("confidence", 0.0)),
                decision.get("reason", "")[:220], title[:160]
            )
            continue

        translated_title = decision["headline_ru"]
        translated_summary = complete_lead(decision["lead_ru"], translated_title)
        if excluded_links is not None:
            excluded_links.add(link)
        return source, entry, translated_title, translated_summary, link

    log.info("No fully verified candidate for rubric=%s channel=%s; checked %d candidates",
             rubric_key or "anime", channel_key, len(attempted))
    return None

async def _rubric_ranked_post(session, now):
    async with session.get("https://shikimori.one/api/animes",
        params={"kind": "tv,movie,ova,ona", "order": "ranked", "limit": 10, "score": "7"},
        headers=HEADERS, timeout=HTTP_TIMEOUT) as response:
        response.raise_for_status()
        items = await response.json(content_type=None)
    items = [x for x in items if isinstance(x, dict) and x.get("id") and x.get("score")]
    if not items:
        return None
    lines = ["🏆 <b>РЕЙТИНГ АНИМЕ НЕДЕЛИ</b>",
             f"<i>Срез на {now.strftime('%d.%m.%Y')} · рейтинг сообщества Shikimori</i>", ""]
    for i, item in enumerate(items[:10], 1):
        name = plain(item.get("russian") or item.get("name") or "")
        if not name:
            continue
        score = float(item.get("score") or 0)
        lines.append(f"{i}. <b>{html.escape(name)}</b> — ⭐ {score:.2f}/10")
    lines += ["", "<i>Это рейтинг по оценкам Shikimori, а не редакционный топ и не число просмотров.</i>",
              '<a href="https://shikimori.one">Источник: Shikimori</a>', "#АнимеРейтинг"]
    return "\n".join(lines)

async def build_anime_birthday_post(session, now):
    """Fetch today's anime character birthdays from AniList's dedicated API filter."""
    query = """
    query ($page: Int, $perPage: Int) {
      Page(page: $page, perPage: $perPage) {
        characters(isBirthday: true, sort: FAVOURITES_DESC) {
          id
          name { full native }
          image { large }
          siteUrl
          favourites
          dateOfBirth { year month day }
          media { nodes { title { romaji english } } }
        }
      }
    }
    """
    async with session.post(
        "https://graphql.anilist.co",
        json={"query": query, "variables": {"page": 1, "perPage": 50}},
        headers={**HEADERS, "Content-Type": "application/json"},
        timeout=HTTP_TIMEOUT,
    ) as response:
        response.raise_for_status()
        payload = await response.json(content_type=None)
    if payload.get("errors"):
        raise ValueError("AniList birthday query: " + plain(payload["errors"][0].get("message", "GraphQL error"))[:180])
    characters = ((payload.get("data") or {}).get("Page") or {}).get("characters") or []
    characters = [x for x in characters if isinstance(x, dict) and (x.get("name") or {}).get("full")]
    if not characters:
        return None

    # Sort locally as an additional safeguard; AniList's sort is popularity-based.
    characters.sort(key=lambda x: int(x.get("favourites") or 0), reverse=True)
    lines = [
        "🎂 <b>АНИМЕ-КАЛЕНДАРЬ: ДНИ РОЖДЕНИЯ ПЕРСОНАЖЕЙ</b>",
        f"<i>{now.strftime('%d.%m.%Y')} · персонажи, чья дата рождения указана на AniList</i>",
        "",
    ]
    for item in characters[:12]:
        name = (item.get("name") or {}).get("full") or "Без имени"
        native = (item.get("name") or {}).get("native") or ""
        url = item.get("siteUrl") or "https://anilist.co"
        favourites = int(item.get("favourites") or 0)
        media_nodes = ((item.get("media") or {}).get("nodes") or [])
        media_names = []
        for media in media_nodes:
            title = media.get("title") or {}
            media_name = title.get("english") or title.get("romaji")
            if media_name and media_name not in media_names:
                media_names.append(media_name)
            if len(media_names) == 2:
                break
        line = f'• <a href="{html.escape(url, quote=True)}"><b>{html.escape(name)}</b></a>'
        if native and native.casefold() != name.casefold():
            line += f" ({html.escape(native)})"
        if media_names:
            line += " — " + ", ".join(html.escape(x) for x in media_names)
        if favourites:
            line += f" · ♥ {favourites:,}".replace(",", " ")
        lines.append(line)

    lines += [
        "",
        f"<i>Найдено в AniList: {len(characters)} персонажей. Показаны первые {min(12, len(characters))} по числу добавлений в избранное.</i>",
        '<a href="https://anilist.co">Источник и карточки персонажей: AniList</a>',
        "#АнимеКалендарь #ДеньРождения",
    ]
    photo = next((x.get("image", {}).get("large") for x in characters if (x.get("image") or {}).get("large")), None)
    return "\n".join(lines), photo


async def publish_all_rubrics(message):
    """Admin-only, resumable daily publishing of source-backed editorial rubrics."""
    if not admin(message):
        return
    if RUBRIC_PUBLISH_LOCK.locked():
        await message.answer("Публикация рубрик уже выполняется. Дождись итогового отчёта.")
        return
    async with RUBRIC_PUBLISH_LOCK:
        now = datetime.now(EDITORIAL_TZ)
        day_key = now.date().isoformat()
        force = (getattr(message, "text", "") or "").strip().lower().endswith(" force")
        automatic = getattr(message, "scheduled_rubrics", False)
        anime_rotation = ("anime_calendar", "studios", "manga_radar", "genre_digest")
        gaming_rotation = ("gaming_news", "game_releases", "game_updates", "game_studios", "esports", "game_radar")
        selected = {("anime_week" if now.weekday()==0 else anime_rotation[now.toordinal()%len(anime_rotation)]), gaming_rotation[now.toordinal()%len(gaming_rotation)], "chainsaw_man_anniversary"}
        def will_run(rubric):return not automatic or rubric in selected
        conn = db()
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS rubric_publications (
                publish_date TEXT NOT NULL, rubric TEXT NOT NULL, posted_at TEXT NOT NULL,
                PRIMARY KEY (publish_date, rubric)
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS rubric_batch_runs (
                run_date TEXT PRIMARY KEY, attempted_at TEXT NOT NULL
            )""")
            previous = conn.execute(
                "SELECT attempted_at FROM rubric_batch_runs WHERE run_date=?", (day_key,)
            ).fetchone()
            if previous and not force:
                await message.answer(
                    "Пакет рубрик уже запускался сегодня. Повтор заблокирован, чтобы не гонять "
                    "одни и те же источники. Для осознанного повторного запуска: /publishallrubrics force"
                )
                return
            conn.execute(
                "INSERT OR REPLACE INTO rubric_batch_runs(run_date, attempted_at) VALUES (?,?)",
                (day_key, datetime.now(timezone.utc).isoformat())
            )
            conn.commit()
            done = {row[0] for row in conn.execute(
                "SELECT rubric FROM rubric_publications WHERE publish_date=?", (day_key,)).fetchall()}
        finally:
            conn.close()
        status_message = await message.answer("Собираю материалы для рубрик. Проверяю источники; затем опубликую всё найденное и пришлю отчёт.")

        report = []
        async with aiohttp.ClientSession() as session:
            jobs = []

            # 0. Fixed-date editorial anniversary calendar. Dates are source-checked and recurring.
            if now.strftime("%m-%d") == "12-03":
                rubric = "chainsaw_man_anniversary"
                if rubric not in done and will_run(rubric):
                    years = now.year - 2018
                    anniversary = (
                        f"🪚 <b>ГОДОВЩИНА «ЧЕЛОВЕКА-БЕНЗОПИЛЫ»</b>\n\n"
                        f"3 декабря 2018 года в Weekly Shonen Jump стартовала манга Тацуки Фудзимото. "
                        f"Сегодня ей исполняется {years} лет.\n\n"
                        f"За это время история Дэндзи получила аниме-адаптацию и полнометражный фильм "
                        f"«Человек-бензопила: История Резе».\n\n"
                        f'<a href="https://www.viz.com/shonenjump/chapters/chainsaw-man">Манга на Shonen Jump</a>\n'
                        f"#ЧеловекБензопила #Манга #Годовщина"
                    )
                    jobs.append((rubric, "anime", anniversary, None))

            # 1. Character birthday calendar — AniList exposes a dedicated isBirthday filter.
            rubric = "anime_calendar"
            if rubric not in done and will_run(rubric):
                try:
                    birthday_post = await build_anime_birthday_post(session, now)
                    if birthday_post:
                        caption, photo = birthday_post
                        jobs.append((rubric, "anime", caption, photo))
                    else:
                        report.append("Аниме-календарь — пропуск: AniList не вернул персонажей с подтверждённой датой рождения.")
                except Exception as exc:
                    log.warning("Anime birthday calendar failed: %s", str(exc)[:180], exc_info=True)
                    report.append("Аниме-календарь — ошибка AniList: " + str(exc)[:120])
            else:
                report.append("Аниме-календарь — уже опубликовано сегодня.")

            # 2. Weekly airing schedule — publish only on Monday.
            rubric = "anime_week"
            if now.weekday() == 0 and rubric not in done and will_run(rubric):
                caption = await build_anime_week(session, now, launch_issue=True)
                if caption:
                    jobs.append((rubric, "anime", caption, None))
                else:
                    report.append("Аниме-неделя — пропуск: AniList не вернул расписание.")
            elif rubric in done:
                report.append("Аниме-неделя — уже опубликовано сегодня.")
            else:
                report.append("Аниме-неделя — запланирована на понедельник.")

            # Prevent one RSS story from being recycled into multiple editorial rubrics.
            used_anime_rubric_links = set()

            # 3. Studio feature: use a recent source item explicitly mentioning production/studios.
            rubric = "studios"
            if rubric not in done and will_run(rubric):
                item = await _rubric_rss_item(session, re.compile(
                    r"studio|animation studio|production committee|director|animator|production staff|студи|режисс|аниматор|производств", re.I),
                    excluded_links=used_anime_rubric_links)
                if item:
                    source, entry, title, summary, link = item
                    body = (f"🏢 <b>ЗА КАДРОМ СТУДИЙ</b>\n\n<b>{html.escape(title[:220])}</b>\n\n"
                            f"{html.escape(summary[:1000] or 'Источник сообщает подробности о производстве проекта.')}\n\n"
                            f'<a href="{html.escape(link, quote=True)}">Читать первоисточник</a>\n'
                            f"<i>Источник: {html.escape(source)}</i>\n#АнимеСтудии")
                    jobs.append((rubric, "anime", body, image_url(entry)))
                else:
                    report.append("За кадром студий — пропуск: свежего подтверждённого материала не найдено.")
            else:
                report.append("За кадром студий — уже опубликовано сегодня.")

            # 4. Manga radar.
            rubric = "manga_radar"
            if rubric not in done and will_run(rubric):
                item = await _rubric_rss_item(session, re.compile(
                    r"manga|manhwa|manhua|chapter|serialization|mangaka|манг|манхв|глава|том|серия", re.I),
                    excluded_links=used_anime_rubric_links)
                if item:
                    source, entry, title, summary, link = item
                    body = (f"📚 <b>МАНГА-РАДАР</b>\n\n<b>{html.escape(title[:220])}</b>\n\n"
                            f"{html.escape(summary[:1000] or 'Подробности события — в оригинальном материале.')}\n\n"
                            f'<a href="{html.escape(link, quote=True)}">Первоисточник</a>\n'
                            f"<i>Источник: {html.escape(source)}</i>\n#Манга #МангаРадар")
                    jobs.append((rubric, "anime", body, image_url(entry)))
                else:
                    report.append("Манга-радар — пропуск: свежего подтверждённого события не найдено.")
            else:
                report.append("Манга-радар — уже опубликовано сегодня.")

            # 5. Weekly ranking — publish only on Monday.
            rubric = "weekly_ranking"
            if now.weekday() == 0 and rubric not in done and will_run(rubric):
                try:
                    caption = await _rubric_ranked_post(session, now)
                    if caption:
                        jobs.append((rubric, "anime", caption, None))
                    else:
                        report.append("Рейтинг недели — пропуск: источник не вернул список.")
                except Exception as exc:
                    log.warning("Weekly ranking rubric failed", exc_info=True)
                    report.append("Рейтинг недели — ошибка источника: " + str(exc)[:120])
            elif rubric in done:
                report.append("Рейтинг недели — уже опубликовано сегодня.")
            else:
                report.append("Рейтинг недели — запланирован на понедельник.")

            # 6. This-day-in-anime: require a verifiable anniversary item; never invent one.
            rubric = "this_day"
            if rubric not in done and will_run(rubric):
                item = await _rubric_rss_item(session, re.compile(
                    r"anniversary|years ago|on this day|announced on|памятн|годовщин|в этот день", re.I),
                    anniversary_only=True, excluded_links=used_anime_rubric_links)
                if item:
                    source, entry, title, summary, link = item
                    body = (f"⏳ <b>В ЭТОТ ДЕНЬ В АНИМЕ</b>\n\n<b>{html.escape(title[:220])}</b>\n\n"
                            f"{html.escape(summary[:1000])}\n\n"
                            f'<a href="{html.escape(link, quote=True)}">Первоисточник</a>\n'
                            f"<i>Источник: {html.escape(source)}</i>\n#ЭтотДеньВАниме")
                    jobs.append((rubric, "anime", body, image_url(entry)))
                else:
                    report.append("В этот день в аниме — пропуск: проверяемое событие для этой даты не найдено.")
            else:
                report.append("В этот день в аниме — уже опубликовано сегодня.")

            # 7. Genre digest, generated from current Shikimori catalogue and rotation.
            rubric = "genre_digest"
            if rubric not in done and will_run(rubric):
                result = await build_genre_digest(session, now)
                if result:
                    caption, photo, digest_key, selected, genre_ru = result
                    jobs.append((rubric, "anime", caption, photo))
                else:
                    report.append("Жанровая подборка — пропуск: Shikimori не вернул достаточных данных.")
            else:
                report.append("Жанровая подборка — уже опубликовано сегодня.")

            # 8. Regular news from the existing verified RSS collector.
            rubric = "news"
            if rubric not in done and will_run(rubric):
                await collect_channel(session, "anime")
                conn = db()
                try:
                    row = conn.execute(
                        "SELECT caption,photo FROM queue WHERE channel='anime' AND status='pending' "
                        "ORDER BY score DESC, created_at DESC LIMIT 1").fetchone()
                finally:
                    conn.close()
                if row:
                    jobs.append((rubric, "anime", row[0], row[1]))
                else:
                    report.append("Лента новостей — пропуск: свежая новость не прошла редакционный фильтр.")
            else:
                report.append("Лента новостей — уже опубликовано сегодня.")

            # GameMuds: independent editorial rubrics backed by gaming RSS and store APIs.
            used_game_rubric_links = set()
            game_rubrics = [
                ("gaming_news", "Главное в игровой индустрии", re.compile(
                    r"announc|reveal|unveil|release date|launch|shut.?down|acquisition|layoff|delay|cancel|анонс|представил|дата выхода|закры|увольнен|перенос|отмен", re.I)),
                ("game_releases", "На этой неделе в релизе", re.compile(
                    r"release date|launch date|releases|launches|coming to|out now|available now|релиз|дата выхода|выходит|вышла|запуск", re.I)),
                ("game_updates", "Патч-ноутс", re.compile(
                    r"major update|update\s*\d|patch|expansion|dlc|season\s*\d|обновлен|патч|дополнени|сезон", re.I)),
                ("game_studios", "За кулисами индустрии", re.compile(
                    r"studio|developer|publisher|development|production|acquisition|layoff|студи|разработчик|издател|разработк|сделк|увольнен", re.I)),
                ("esports", "Киберспорт", re.compile(
                    r"esports|e-sports|tournament|championship|major\b|finals|qualifier|counter.?strike|valorant|dota 2|league of legends|киберспорт|турнир|чемпионат|финал|квалификац", re.I)),
                ("game_radar", "Игровой радар", re.compile(
                    r"trailer|teaser|gameplay reveal|new game|remake|remaster|sequel|world premiere|showcase|анонс|трейлер|геймплей|ремейк|ремастер|сиквел", re.I)),
            ]
            for rubric, heading, pattern in game_rubrics:
                if rubric in done or not will_run(rubric):
                    report.append(heading + " — уже опубликовано сегодня.")
                    continue
                try:
                    item = await _rubric_rss_item(
                        session, pattern, channel_key="gaming", rubric_key=rubric,
                        excluded_links=used_game_rubric_links
                    )
                    if item:
                        source, entry, title, summary, link = item
                        used_game_rubric_links.add(link)
                        body = (f"🎮 <b>{html.escape(heading.upper())}</b>\n\n"
                                f"<b>{html.escape(title[:220])}</b>\n\n"
                                f"{html.escape(summary[:1000] or 'Подробности события — в первоисточнике.')}\n\n"
                                f'<a href="{html.escape(link, quote=True)}">Читать первоисточник</a>\n'
                                f"<i>Источник: {html.escape(source)}</i>\n#GameMuds")
                        jobs.append((rubric, "gaming", body, image_url(entry)))
                    else:
                        report.append(heading + " — пропуск: свежего подтверждённого материала не найдено.")
                except Exception as exc:
                    log.warning("GameMuds rubric failed: %s", rubric, exc_info=True)
                    report.append(heading + " — ошибка источника: " + str(exc)[:120])

            # Free games and deep discounts come only from verified Epic/Steam store APIs.
            rubric = "game_deals"
            if rubric not in done and will_run(rubric):
                try:
                    await collect_store_promotions(session)
                    conn = db()
                    try:
                        row = conn.execute(
                            "SELECT caption,photo FROM queue WHERE channel='gaming' AND status='pending' "
                            "AND (caption LIKE '%РАЗДАЧА ИГРЫ%' OR caption LIKE '%БОЛЬШАЯ СКИДКА%') "
                            "ORDER BY score DESC, created_at DESC LIMIT 1").fetchone()
                    finally:
                        conn.close()
                    if row:
                        jobs.append((rubric, "gaming", "🆓 <b>БЕСПЛАТНО И ВЫГОДНО</b>\n\n" + row[0], row[1]))
                    else:
                        report.append("Бесплатно и выгодно — пропуск: активной раздачи или подходящей скидки не найдено.")
                except Exception as exc:
                    log.warning("Game deals rubric failed", exc_info=True)
                    report.append("Бесплатно и выгодно — ошибка магазина: " + str(exc)[:120])
            else:
                report.append("Бесплатно и выгодно — уже опубликовано сегодня.")

            try:
                await status_message.edit_text(f"Источники проверены. Подготовлено публикаций: {len(jobs)}. Начинаю отправку в каналы…")
            except Exception:
                pass

            for index, (rubric, channel_key, caption, photo) in enumerate(jobs, 1):
                try:
                    try:
                        await status_message.edit_text(f"Публикую материалы: {index}/{len(jobs)} · {rubric}")
                    except Exception:
                        pass
                    source_match = re.search(
                        r'<a\s+href="(https?://[^"]+)"[^>]*>(?:Читать первоисточник|Первоисточник|Источник: [^<]+|Читать полностью ↗)</a>',
                        caption, re.I
                    )
                    rubric_source_url = html.unescape(source_match.group(1)) if source_match else ""
                    # Discussion prompts, polls and weekend engagement posts are not news.
                    title_match = re.search(r"<b>(.*?)</b>", caption, re.S)
                    rubric_title = plain(title_match.group(1)) if title_match else plain(caption)[:180]
                    if re.search(r"\b(topic for discussion|talking point|what are you playing|weekend discussion|community question|poll)\b|тема для обсуждения|во что вы играете|вопрос к сообществу|опрос", rubric_title, re.I):
                        report.append(rubric + " — пропуск: материал является темой для обсуждения, а не новостью.")
                        continue
                    outcome = await publish_editorial(
                        message.bot, CHANNELS[channel_key], caption, photo=photo,
                        session=session, source_url=rubric_source_url
                    )
                    if outcome != "published":
                        report.append(rubric + " — пропуск: " + ("дневной лимит" if outcome=="cap" else "повтор"))
                        continue
                    conn = db()
                    try:
                        conn.execute("INSERT OR IGNORE INTO rubric_publications VALUES (?,?,?)",
                                     (day_key, rubric, datetime.now(timezone.utc).isoformat()))
                        conn.commit()
                    finally:
                        conn.close()
                    report.append(rubric + " — опубликовано.")
                    await asyncio.sleep(1.2)
                except Exception as exc:
                    log.exception("Could not publish rubric %s", rubric)
                    report.append(rubric + " — ошибка публикации: " + str(exc)[:140])

        final_report = "<b>Итог /publishallrubrics:</b>\n" + "\n".join("• " + html.escape(x) for x in report)
        try:
            await status_message.edit_text(final_report)
        except Exception:
            await message.answer(final_report)


async def daily_rubric_worker(bot):
    """Run the daily rubric batch once per local date; missing sources do not trigger retry loops."""
    while True:
        try:
            now = datetime.now(EDITORIAL_TZ)
            scheduled = now.replace(
                hour=max(0, min(23, int(os.getenv("DAILY_RUBRICS_HOUR", "9")))),
                minute=max(0, min(59, int(os.getenv("DAILY_RUBRICS_MINUTE", "0")))),
                second=0, microsecond=0
            )
            conn = db()
            try:
                last_run = setting(conn, "last_daily_rubrics_attempt", "")
            finally:
                conn.close()
            last_date = ""
            if last_run:
                try:
                    previous = datetime.fromisoformat(last_run)
                    if previous.tzinfo is None:
                        previous = previous.replace(tzinfo=EDITORIAL_TZ)
                    last_date = previous.astimezone(EDITORIAL_TZ).date().isoformat()
                except ValueError:
                    last_date = last_run[:10] if len(last_run) >= 10 else ""

            if now >= scheduled and last_date != now.date().isoformat():
                # Persist the attempt BEFORE work starts: exceptions or empty feeds must not
                # cause this entire batch to be re-run every few minutes.
                conn = db()
                try:
                    set_setting(conn, "last_daily_rubrics_attempt", now.isoformat())
                    conn.commit()
                finally:
                    conn.close()
                if not ADMINS:
                    log.error("Daily rubrics not started: ADMIN_IDS is empty")
                else:
                    admin_id = next(iter(ADMINS))
                    message = type("ScheduledRubricMessage", (), {})()
                    message.bot = bot
                    message.scheduled_rubrics = True
                    message.from_user = type("ScheduledRubricAdmin", (), {"id": admin_id})()
                    async def report_to_admin(text):
                        await bot.send_message(chat_id=admin_id, text=text)
                    message.answer = report_to_admin
                    log.info("Starting daily rubrics once for %s", now.date().isoformat())
                    await publish_all_rubrics(message)
            await asyncio.sleep(45)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Daily rubric scheduler failed")
            await asyncio.sleep(60)


async def test_translation(message):
    if not admin(message): return
    sample = "The second season of the anime has been officially announced. A new trailer reveals the October 2027 premiere."
    try:
        async with aiohttp.ClientSession() as session: result = await translate_ru(session, sample)
        if not is_russian(result):
            await message.answer("<b>Проверка перевода:</b> переводчики не вернули русский текст. Исходный текст сохранён; подробности смотри в логах сервиса.")
            return
        await message.answer("<b>Проверка перевода:</b>\n" + html.escape(result))
    except Exception as exc:
        log.exception("Translation test failed")
        await message.answer("Перевод сейчас не работает: " + html.escape(str(exc))[:700])

async def health(_):
    return web.json_response({"status":"ok","bot_configured":bool(TOKEN),"translation_enabled":TRANSLATE,"poll_interval":POLL_INTERVAL,"post_interval":POST_INTERVAL,"daily_editorial_cap":DAILY_CAP,"quality_score":QUALITY_SCORE,"urgent_poll_interval":URGENT_POLL,"urgent_extra_posts":URGENT_EXTRA,"urgent_daily_review_budget":URGENT_REVIEW_BUDGET})

async def main():
    db().close()
    app = web.Application()
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT","8080"))).start()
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
    dispatcher.message.register(test_rubrics, Command("testrubrics"))
    dispatcher.message.register(publish_all_rubrics, Command("publishallrubrics"))
    dispatcher.message.register(test_translation, Command("testtranslation"))
    dispatcher.message.register(queue_command, Command("queue"))
    dispatcher.message.register(editorial_review_queue, Command("review"))
    dispatcher.message.register(set_post_interval, Command("setpostinterval"))
    async with aiohttp.ClientSession() as session:
        collectors = asyncio.create_task(collect_worker(session))
        publisher = asyncio.create_task(publisher_worker(bot, session))
        daily_rubrics = asyncio.create_task(daily_rubric_worker(bot))
        try:
            await dispatcher.start_polling(bot)
        finally:
            collectors.cancel()
            publisher.cancel()
            daily_rubrics.cancel()
            await bot.session.close()
            await runner.cleanup()

if __name__ == "__main__":
    asyncio.run(main())