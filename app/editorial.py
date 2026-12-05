"""AI-assisted editorial judgment for NewsMuds.

Uses any OpenAI-compatible Chat Completions endpoint. If credentials are absent,
the caller can retain its legacy score; this module never pretends that fallback
heuristics are an AI review.
"""
import json
import logging
import os
import re

log = logging.getLogger("newsmuds.editorial")

API_URL = os.getenv("EDITORIAL_API_URL", "https://api.openai.com/v1/chat/completions").strip()
API_KEY = os.getenv("EDITORIAL_API_KEY", "").strip()
MODEL = os.getenv("EDITORIAL_MODEL", "gpt-4.1-mini").strip()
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

def _extract_json(content):
    value = str(content or "").strip()
    value = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", value, flags=re.I)
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Editorial model did not return a JSON object")
    return json.loads(value[start:end + 1])

async def review_story(session, channel, title, article_text, source_name="", heuristic_score=0):
    """Return a normalized editorial decision; None means AI review is not configured."""
    if not configured():
        return None
    payload = {
        "channel": "AniMuds" if channel == "anime" else "GameMuds",
        "source": source_name,
        "title": str(title or "")[:500],
        "article": str(article_text or "")[:6500],
    }
    if "generativelanguage.googleapis.com" in API_URL:
        # Native Gemini generateContent REST API (not OpenAI Chat Completions).
        url = API_URL
        if "{model}" in url:
            url = url.replace("{model}", MODEL)
        elif "/models/" not in url:
            url = url.rstrip("/") + f"/models/{MODEL}:generateContent"
        request = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        headers = {"X-goog-api-key": API_KEY, "Content-Type": "application/json"}
        async with session.post(url, json=request, headers=headers, timeout=60) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        content = "".join(
            part.get("text", "")
            for part in data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        )
    else:
        request = {
            "model": MODEL,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }
        headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
        async with session.post(API_URL, json=request, headers=headers, timeout=60) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        content = data["choices"][0]["message"]["content"]
    result = _extract_json(content)
    score = max(0, min(100, int(float(result.get("score", 0)))))
    tier = str(result.get("tier", "D")).upper()
    if tier not in {"S", "A", "B", "C", "D"}:
        tier = "D"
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
        "score": score,
        "tier": tier,
        "content_type": kind,
        "rubric": str(result.get("rubric", "Новости"))[:80],
        "reason": str(result.get("reason", ""))[:500],
        "confidence": max(0.0, min(1.0, float(result.get("confidence", 0.0)))),
        "is_factual_news": factual,
    }
