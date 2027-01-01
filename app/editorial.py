"""AI-assisted editorial judgment for NewsMuds.

Primary provider is used for the publishing decision. A configured secondary
provider is also queried in shadow mode for comparison and becomes the fallback
when the primary request fails.
"""
import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

log = logging.getLogger("newsmuds.editorial")

API_URL = os.getenv("EDITORIAL_API_URL", "https://api.openai.com/v1/chat/completions").strip()
API_KEY = os.getenv("EDITORIAL_API_KEY", "").strip()
MODEL = os.getenv("EDITORIAL_MODEL", "gpt-4.1-mini").strip()
BACKUP_API_URL = os.getenv("EDITORIAL_BACKUP_API_URL", "").strip()
BACKUP_API_KEY = os.getenv("EDITORIAL_BACKUP_API_KEY", "").strip()
BACKUP_MODEL = os.getenv("EDITORIAL_BACKUP_MODEL", "").strip()
MIN_AUTO_PUBLISH_SCORE = max(0, min(100, int(os.getenv("EDITORIAL_MIN_AUTO_PUBLISH_SCORE", "55"))))

SYSTEM_PROMPT = """Ты — строгий выпускающий редактор двух русскоязычных каналов: AniMuds и GameMuds.
Оценивай НЕ качество заголовка и НЕ известность бренда сами по себе, а ценность конкретного факта для аудитории.
Отличай подтверждённую новость от мнения, обзора, гайда, рекламы, слуха, спекуляции и пересказа.
Не считай публикацию новостью только потому, что в ней упомянуты игра, аниме, студия или известная франшиза.
Не выдумывай факты. Если доказательств мало — снижай confidence и score.
Оценивай влияние, новизну, масштаб, релевантность аудитории, достоверность и срочность.
Не завышай балл только из-за популярности франшизы: небольшая студия может сообщить важный факт.
Мнение/обзор/гайд/реклама не должны попадать в новостную ленту. Слух без надёжного подтверждения — не выше C.
Верни только JSON-объект со схемой:
{"score":0,"tier":"D","content_type":"news|opinion|review|guide|rumor|advertisement|other","rubric":"короткая рубрика","reason":"одно-два предложения по-русски","confidence":0.0,"is_factual_news":false,"is_urgent":false,"headline_ru":"краткий русский заголовок 10–100 символов","lead_ru":"1–2 законченных предложения по-русски, до 300 символов"}
Для AniMuds выбирай анонсы, продолжения, трейлеры, даты выхода, завершения и важные события аниме/манги. Не включай туризм, горячие источники, сувениры, плюшевые игрушки, коллаборационный мерч. Для GameMuds выбирай релизы, значимые обновления, студии, киберспорт, бесплатные игры и действительно важное игровое железо, не чайные сервизы, нерелевантные компьютерные эксперименты или биографии журналистов.
headline_ru и lead_ru должны передавать главное событие и конкретные факты из статьи: кто, что, дата/платформа, если подтверждены; никаких рекламных вступлений, обрыва, многоточий, выдумок, повторения заголовка или биографии автора. Отличай фанатский мод от официального DLC; не приписывай студии работу фанатов. Названия сохраняй узнаваемыми. Для подтверждённых свежих релизов, анонсов и важных обновлений средней значимости ставь 60–74, если они действительно полезны аудитории; не занижай балл лишь из-за небольшой студии. Мнение, реклама и слухи не становятся новостью даже при пустой ленте.
is_urgent=true только для действительно исключительной своевременной новости уровня S: подтверждённый внезапный релиз, важнейший анонс, дата премьеры/релиза крупного проекта, отмена/закрытие/крупное отраслевое событие, которое теряет ценность через несколько часов. Известная франшиза, слух, рядовой трейлер, мелкий патч или обычная дата выхода сами по себе не срочные.
Шкала: S=90-100 исключительное событие; A=75-89 очень важно; B=55-74 достойно публикации; C=35-54 второстепенно/нужна проверка; D=0-34 не публиковать.
Если content_type не news или is_factual_news=false, ограничь score максимумом 34, кроме подтверждённой новости о самом факте существования слуха/утечки — её всё равно оценивай осторожно.
"""

def configured():
    return bool(API_KEY and API_URL and MODEL)

def backup_configured():
    return bool(BACKUP_API_KEY and BACKUP_API_URL and BACKUP_MODEL)

def _extract_json(content):
    value = str(content or "").strip()
    value = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", value, flags=re.I)
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Editorial model did not return a JSON object")
    return json.loads(value[start:end + 1])

async def _request_review(session, provider, url, key, model, payload):
    if "generativelanguage.googleapis.com" in url:
        endpoint = url.replace("{model}", model) if "{model}" in url else url
        if "/models/" not in endpoint:
            endpoint = endpoint.rstrip("/") + f"/models/{model}:generateContent"
        request = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        }
        headers = {"X-goog-api-key": key, "Content-Type": "application/json"}
        async with session.post(endpoint, json=request, headers=headers, timeout=60) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        candidates = data.get("candidates") or []
        if not candidates:
            raise ValueError(f"{provider} returned no candidates")
        content = "".join(
            part.get("text", "")
            for part in candidates[0].get("content", {}).get("parts", [])
        )
    else:
        request = {
            "model": model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        async with session.post(url, json=request, headers=headers, timeout=60) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        content = data["choices"][0]["message"]["content"]
    result = _extract_json(content)
    score = max(0, min(100, int(float(result.get("score", 0)))))
    kind = str(result.get("content_type", "other")).lower()
    if kind not in {"news", "opinion", "review", "guide", "rumor", "advertisement", "other"}:
        kind = "other"
    factual = result.get("is_factual_news") is True
    if kind != "news" or not factual:
        score = min(score, 34)
    if kind == "rumor":
        score = min(score, 54)
    tier = "S" if score >= 90 else "A" if score >= 75 else "B" if score >= 55 else "C" if score >= 35 else "D"
    return {
        "provider": provider,
        "model": model,
        "score": score,
        "tier": tier,
        "content_type": kind,
        "rubric": str(result.get("rubric", "Новости"))[:80],
        "reason": str(result.get("reason", ""))[:500],
        "confidence": max(0.0, min(1.0, float(result.get("confidence", 0.0)))),
        "is_factual_news": factual,
        "is_urgent": result.get("is_urgent") is True,
        "headline_ru": str(result.get("headline_ru") or "").strip(),
        "lead_ru": str(result.get("lead_ru") or "").strip(),
    }

_REVIEW_SEMAPHORE = asyncio.Semaphore(1)
_PROVIDER_COOLDOWN = {}
PROVIDER_RATE_LIMIT_COOLDOWN_SECONDS = max(300, int(os.getenv("PROVIDER_RATE_LIMIT_COOLDOWN_SECONDS", "1800")))
_RATE_LIMIT_STREAK = {}

def provider_available():
    now = time.monotonic()
    return (configured() and _PROVIDER_COOLDOWN.get("primary", 0) <= now) or (backup_configured() and _PROVIDER_COOLDOWN.get("backup", 0) <= now)

def _note_provider_failure(provider, exc):
    message = str(exc)
    status = getattr(exc, "status", None)
    rate_limited = status == 429 or "429" in message or "Too Many Requests" in message or "quota" in message.lower()
    transient = status in (500, 502, 503, 504)
    if not rate_limited and not transient:
        return
    streak = _RATE_LIMIT_STREAK.get(provider, 0) + 1
    _RATE_LIMIT_STREAK[provider] = streak
    base = PROVIDER_RATE_LIMIT_COOLDOWN_SECONDS if rate_limited else 900
    delay = min(base * (2 ** min(streak-1, 3)), max(base, 7200))
    retry_after = (getattr(exc, "headers", None) or {}).get("Retry-After")
    if retry_after:
        try:
            delay = max(delay, float(retry_after))
        except (ValueError, TypeError):
            try:
                delay = max(delay, (parsedate_to_datetime(retry_after).astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    _PROVIDER_COOLDOWN[provider] = time.monotonic() + delay
    log.warning("Editorial %s provider paused after temporary failure for %.0f seconds", provider, delay)

def _note_provider_success(provider):
    _RATE_LIMIT_STREAK.pop(provider, None)
    _PROVIDER_COOLDOWN.pop(provider, None)

async def review_story(session, channel, title, article_text, source_name="", heuristic_score=0):
    """Use one editorial provider at a time; fail closed when both are rate-limited."""
    # One editorial request at a time prevents simultaneous feed batches from
    # exhausting provider RPM limits. Fail-closed behavior is preserved.
    async with _REVIEW_SEMAPHORE:
        payload = {
            "channel": "AniMuds" if channel == "anime" else "GameMuds",
            "source": source_name,
            "title": str(title or "")[:500],
            "article": str(article_text or "")[:6500],
        }
        providers = []
        if configured():
            providers.append(("primary", API_URL, API_KEY, MODEL))
        if backup_configured():
            providers.append(("backup", BACKUP_API_URL, BACKUP_API_KEY, BACKUP_MODEL))
        if not providers:
            return None

        errors = []
        for provider, url, key, model in providers:
            if _PROVIDER_COOLDOWN.get(provider, 0) > time.monotonic():
                errors.append(f"{provider}: temporarily paused after provider failure")
                continue
            try:
                result = await _request_review(session, provider, url, key, model, payload)
                _note_provider_success(provider)
                if provider == "backup":
                    log.warning("Editorial decision uses backup provider after primary failure")
                return result
            except Exception as exc:
                message = str(exc)
                errors.append(f"{provider}: {message}")
                log.warning("Editorial %s provider failed: %s", provider, exc)
                _note_provider_failure(provider, exc)

        # Never bypass editorial review just because providers are unavailable.
        log.error("Editorial review unavailable; holding story: %s", "; ".join(errors)[:500])
        return {
            "provider": "unavailable",
            "model": "",
            "score": 0,
            "tier": "D",
            "content_type": "other",
            "rubric": "Проверка недоступна",
            "reason": "Автоматическая редакторская проверка недоступна; публикация заблокирована",
            "confidence": 0.0,
            "is_factual_news": False,
        }

TRANSLATION_SYSTEM_PROMPT = """Ты профессиональный переводчик новостного медиа. Переведи предоставленный текст на естественный русский язык.
Сохраняй все факты, имена, названия, даты, числа, цитаты и смысл. Ничего не добавляй и не сокращай.
Не пересказывай и не комментируй. Верни только перевод без вступления и пояснений."""
 
async def _request_translation(session, url, key, model, text):
    payload = {"text": text}
    if "generativelanguage.googleapis.com" in url:
        endpoint = url.replace("{model}", model) if "{model}" in url else url
        if "/models/" not in endpoint:
            endpoint = endpoint.rstrip("/") + f"/models/{model}:generateContent"
        request = {
            "systemInstruction": {"parts": [{"text": TRANSLATION_SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"temperature": 0.1},
        }
        async with session.post(endpoint, json=request, headers={"X-goog-api-key": key, "Content-Type": "application/json"}, timeout=60) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        candidates = data.get("candidates") or []
        if not candidates:
            raise ValueError("Translation model returned no candidates")
        result = "".join(part.get("text", "") for part in candidates[0].get("content", {}).get("parts", []))
    else:
        request = {
            "model": model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": TRANSLATION_SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
        }
        async with session.post(url, json=request, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, timeout=60) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        result = data["choices"][0]["message"]["content"]
    result = str(result or "").strip()
    if not result:
        raise ValueError("Translation model returned empty text")
    return result

async def translate_to_russian(session, text):
    """Serialize translation with editorial reviews using the same API quota."""
    async with _REVIEW_SEMAPHORE:
        return await _translate_with_provider(session, text)

async def _translate_with_provider(session, text):
    errors = []
    providers = []
    if configured():
        providers.append(("primary", API_URL, API_KEY, MODEL))
    if backup_configured():
        providers.append(("backup", BACKUP_API_URL, BACKUP_API_KEY, BACKUP_MODEL))
    for name, url, key, model in providers:
        if _PROVIDER_COOLDOWN.get(name, 0) > time.monotonic():
            errors.append(f"{name}: temporarily paused after provider failure")
            continue
        try:
            translated = await _request_translation(session, url, key, model, str(text or "")[:5000])
            _note_provider_success(name)
            log.info("AI translation succeeded via %s provider", name)
            return translated
        except Exception as exc:
            message = str(exc)
            errors.append(f"{name}: {message}")
            log.warning("AI translation %s provider failed: %s", name, exc)
            _note_provider_failure(name, exc)
    if errors:
        raise RuntimeError("AI translation unavailable: " + "; ".join(errors)[:400])
    raise RuntimeError("No AI translation provider is configured")
