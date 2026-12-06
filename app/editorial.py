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
{"score":0,"tier":"D","content_type":"news|opinion|review|guide|rumor|advertisement|other","rubric":"короткая рубрика","reason":"одно-два предложения по-русски","confidence":0.0,"is_factual_news":false}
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
    factual = bool(result.get("is_factual_news", False))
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
    }

async def review_story(session, channel, title, article_text, source_name="", heuristic_score=0):
    """Return primary decision; shadow-compare backup and use it if primary fails."""
    if not configured() and not backup_configured():
        return None
    payload = {
        "channel": "AniMuds" if channel == "anime" else "GameMuds",
        "source": source_name,
        "title": str(title or "")[:500],
        "article": str(article_text or "")[:6500],
    }
    primary_task = None
    backup_task = None
    if configured():
        primary_task = asyncio.create_task(_request_review(
            session, "primary", API_URL, API_KEY, MODEL, payload
        ))
    if backup_configured():
        backup_task = asyncio.create_task(_request_review(
            session, "backup", BACKUP_API_URL, BACKUP_API_KEY, BACKUP_MODEL, payload
        ))

    primary_result = backup_result = None
    primary_error = backup_error = None
    if primary_task:
        try:
            primary_result = await primary_task
        except Exception as exc:
            primary_error = exc
            log.warning("Editorial primary provider failed: %s", exc)
    if backup_task:
        try:
            backup_result = await backup_task
        except Exception as exc:
            backup_error = exc
            log.warning("Editorial backup provider failed: %s", exc)

    if primary_result and backup_result:
        log.info(
            "Editorial provider comparison: primary=%s/%s/%s backup=%s/%s/%s delta=%+d",
            primary_result["score"], primary_result["content_type"], primary_result["tier"],
            backup_result["score"], backup_result["content_type"], backup_result["tier"],
            backup_result["score"] - primary_result["score"],
        )
    if primary_result:
        return primary_result
    if backup_result:
        log.warning("Editorial decision uses backup provider after primary failure")
        return backup_result
    if primary_error:
        raise primary_error
    if backup_error:
        raise backup_error
    return None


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
    """Translate using configured editorial AI providers when public translators fail."""
    errors = []
    providers = []
    if configured():
        providers.append(("primary", API_URL, API_KEY, MODEL))
    if backup_configured():
        providers.append(("backup", BACKUP_API_URL, BACKUP_API_KEY, BACKUP_MODEL))
    for name, url, key, model in providers:
        try:
            translated = await _request_translation(session, url, key, model, str(text or "")[:5000])
            log.info("AI translation succeeded via %s provider", name)
            return translated
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            log.warning("AI translation %s provider failed: %s", name, exc)
    if errors:
        raise RuntimeError("AI translation unavailable: " + "; ".join(errors)[:400])
    raise RuntimeError("No AI translation provider is configured")
