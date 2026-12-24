        body = "Сегодняшняя подборка именинников из аниме и манги."
        return title, body

    short_match = re.search(
        r"<b>Коротко</b>\s*(.*?)(?=__TELEGRAPH_LINK__|<tg-spoiler>|📖\s*<a|━━━━━━━━|$)",
        raw, re.S | re.I
    )
    if short_match:
        body = re.sub(r"\s+", " ", plain(short_match.group(1))).strip()
        max_chars = 340
    else:
        fallback = re.sub(r"<tg-spoiler>.*?</tg-spoiler>", "", raw, flags=re.S | re.I)
        fallback = re.sub(r"<a\b[^>]*>.*?</a>", "", fallback, flags=re.S | re.I)
        # Captions begin with two bold lines: the rubric/category and the title.
        # Remove both before evaluating the actual summary, including emoji-led rubrics.
        fallback = re.sub(r"^\s*(?:<b>.*?</b>\s*)+", "", fallback, count=1, flags=re.S | re.I)
        body = re.sub(r"\s+", " ", plain(fallback)).strip()
        body = re.sub(r"^\s*" + re.escape(title) + r"\s*", "", body, count=1, flags=re.I).strip()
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
    if len(body) > max_chars:
        cut = body.rfind(" ", 0, max_chars - 1)
        if cut < max_chars // 2:
            cut = max_chars - 1
        body = body[:cut].rstrip(" ,;:") + "…"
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