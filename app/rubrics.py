"""Deterministic rubric validation shared by collection and publication.

The editorial model may suggest a category, but these guards prevent obvious
cross-posting errors from reaching a channel rubric.
"""
import re

_GAME_RULES = {
    "game_releases": re.compile(
        r"\b(release date|launch date|releases? on|launches? on|out now|available now|"
        r"early access|released today|launch date)\b|дата выхода|дата релиза|вышла сегодня|"
        r"вышел сегодня|выходит в ранний доступ|стартовал ранний доступ", re.I),
    "game_updates": re.compile(
        r"\b(patch notes?|hotfix|update \d|version \d|balance patch|"
        r"patch is live|update is live|major update)\b|патч[- ]?ноут|"
        r"вышел патч|вышло обновление|обновление \d|исправлени[яй]|"
        r"изменения баланса|список изменений", re.I),
    "esports": re.compile(
        r"\b(esports?|tournament|championship|qualifier|grand final|playoffs?|"
        r"counter[- ]?strike|cs2|valorant|dota 2|league of legends)\b|"
        r"киберспорт|турнир|чемпионат|квалификац|плей-офф|финал турнира", re.I),
    "game_radar": re.compile(
        r"\b(trailer|teaser|gameplay reveal|world premiere|showcase|"
        r"announced a new game|revealed a new game|remake|remaster|sequel)\b|"
        r"трейлер|тизер|показал геймплей|анонсировал игру|представил игру|"
        r"ремейк|ремастер|сиквел", re.I),
    "game_studios": re.compile(
        r"\b(studio|developer|publisher|development|production|layoffs?|"
        r"acquisition|director|creative director|art director|generative ai|"
        r"artificial intelligence|staff|employees|union|restructur)\b|"
        r"студи[яи]|разработчик|издател|разработк|производств|увольнен|"
        r"сокращени[ея]|директор игры|искусственн.{0,12}интеллект|нейросет", re.I),
    "gaming_hardware": re.compile(
        r"\\b(gpu|graphics card|video card|cpu|processor|chip|semiconductor|nvidia|amd|intel|qualcomm|"
        r"geforce|radeon|ryzen|rtx|vram|dram|ddr[4-6]|ssd|oled|monitor|motherboard|gaming pc)\\b|"
        r"видеокарт|процессор|чипсет|полупроводник|видеопамят|оперативн.{0,12}памят|"
        r"монитор|консол|железо|игров.{0,12}пк", re.I),
    "gaming_market": re.compile(
        r"\\b(price|pricing|cost|subscription|subscription price|game pass|ps plus|"
        r"sales|revenue|market|market share|layoffs?|acquisition|merger|bankruptcy)\\b|"
        r"цен[аыу]|стоимост|подписк|продаж|выручк|рынок|дол[яи] рынка|увольнен|"
        r"сокращени|поглощени|слияни|банкротств", re.I),
    "gaming_creators": re.compile(
        r"\\b(streamer|youtuber|youtube|twitch|influencer|content creator|podcast|"
        r"video essay|documentary|interview|developer interview)\\b|"
        r"стример|блогер|ютуб|ютубер|тикток|контент-мейкер|подкаст|интервью|документал", re.I),
    "gaming_culture": re.compile(
        r"\\b(viral|meme|cosplay|fan event|community event|speedrun|world record|"
        r"modding|mod|fan project|collector|collectible)\\b|"
        r"вирусн|мем|косплей|фанатск.{0,12}(проект|сообществ|событи)|спидран|"
        r"миров.{0,8}рекорд|моддинг|мод\b|коллекцион", re.I),
    "gaming_deals": re.compile(
        r"\\b(free to keep|free game|giveaway|free weekend|discount|sale|price cut)\\b|"
        r"бесплатн.{0,12}(игр|раздач)|раздач|скидк|распродаж|бесплатно", re.I),
    "gaming_news": re.compile(
        r"\b(acquisition|shut down|shutdown|bankruptcy|lawsuit|union|"
        r"record revenue|sales milestone|industry|generative ai|artificial intelligence)\b|"
        r"поглощени|закрыти[ея] студи|банкротств|судебн.{0,10}иск|"
        r"игров.{0,10}индустри|выручк|искусственн.{0,12}интеллект", re.I),
}

def classify_game_rubric(title, summary=""):
    """Return one precise rubric key, or None when no category is defensible."""
    text = f"{title or ''} {summary or ''}"
    # Broad factual coverage beyond releases: hardware, market, creators and gaming culture.
    for key in ("gaming_hardware", "gaming_market", "gaming_creators", "gaming_culture", "gaming_deals"):
        if _GAME_RULES[key].search(text):
            return key
    esports_event = re.compile(
        r"\b(esports?|tournament|championship|qualifier|grand final|playoffs?|"
        r"major|match(?:day)?|roster|standings|bracket)\b|"
        r"киберспорт|турнир|чемпионат|квалификац|плей-офф|финал турнира|состав команды|матч",
        re.I,
    )
    if esports_event.search(text):
        return "esports"
    # DLC/expansion/season are not patch notes unless an actual update is described.
    for key in ("game_updates", "game_releases", "game_radar"):
        if _GAME_RULES[key].search(text):
            return key
    if _GAME_RULES["game_studios"].search(text):
        return "game_studios"
    if _GAME_RULES["gaming_news"].search(text):
        return "gaming_news"
    return None

def matches_game_rubric(rubric_key, title, summary=""):
    return classify_game_rubric(title, summary) == rubric_key


_ANNIVERSARY_CUES = re.compile(
    r"\b(anniversary|years? ago|on this day|this day in)\b|"
    r"годовщин|лет назад|в этот день|сегодня исполняется \d+ лет", re.I)


def is_anniversary_material(title, summary=""):
    """Require explicit retrospective/anniversary language; announcements alone do not qualify."""
    return bool(_ANNIVERSARY_CUES.search(f"{title or ''} {summary or ''}"))
