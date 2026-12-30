"""Deterministic editorial guardrails shared by news, daily rubrics and the publisher."""
import re
import html
import difflib
from datetime import timedelta, timezone

NOISE_TITLE = re.compile(r"\b(?:tea set|plush(?:ie|ies)?|hot springs?|onsen|souvenirs?|collectible (?:figure|doll)|collaboration caf[eé]|cosplay costume|lucky bags?|merchandise|theme park tickets?|author biography)\b|чайный сервиз|плюшев\w* игруш|горяч\w* источни|сувенир|фигурк\w* на продажу|счастлив\w* сумк|グッズ|温泉|ぬいぐるみ|コラボカフェ", re.I)
BIO = re.compile(r"\b(?:is an? (?:irish |british |american |freelance )?(?:journalist|writer|editor)|previously worked|previously served|has written for|has worked for|previously (?:was|wrote)|his work has appeared|her work has appeared|joined the (?:team|site)|based in [A-Z][a-z]+,? and (?:writes|covers))\b|(?:является|—|это)\s+(?:ирландск\w* |британск\w* |американск\w* )?журналист|ранее (?:он|она) работал|работал для|авторские статьи в", re.I)
STOP = {'the','a','an','and','for','with','from','this','that','new','game','gaming','anime','manga','update','patch','announced','release','reveals','новый','новая','новое','игра','игры','аниме','манга','анонсирован','анонсировано','обновление','патч','выходит','анонс','показал','релиз','примечания','к','и','на','для','по','в','из','официально'}


def off_topic_title(channel, title):
    value = str(title or '')
    if NOISE_TITLE.search(value):
        return True
    if channel == 'gaming' and re.search(r'\b(?:linux kernel|sqlite|database benchmark|code compilation)\b|ядра linux|sqlite|компиляц\w* код',value,re.I) and not re.search(r'gaming|game performance|игров\w* производительност',value,re.I):
        return True
    return False


def author_bio(value):
    return bool(BIO.search(str(value or '')))


def norm(value):
    return [w for w in re.findall(r'[a-zа-яё0-9]+', str(value or '').casefold()) if w not in STOP]


def same_headline(a,b):
    aa, bb=norm(a),norm(b)
    if not aa or not bb: return False
    versions=lambda v:set(re.findall(r'(?<!\d)\d+\.\d+(?:\.\d+)+(?!\d)',str(v)))
    va,vb=versions(a),versions(b)
    if va and vb and va.isdisjoint(vb):return False
    sa,sb=set(aa),set(bb); overlap=len(sa&sb)
    return (len(sa)>=3 and len(sb)>=3 and overlap>=3 and overlap/min(len(sa),len(sb))>=.78 and overlap/max(len(sa),len(sb))>=.55) or (len(aa)>=3 and len(bb)>=3 and difflib.SequenceMatcher(None,' '.join(aa),' '.join(bb)).ratio()>=.82)


def complete_lead(value, title='', limit=340, max_sentences=2):
    """Keep whole readable sentences, not a cut-off fragment or duplicated headline."""
    value=re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]+>',' ',str(value or '')))).strip()
    if not value:return ''
    sentences=re.split(r'(?<=[.!?])\s+(?=[А-ЯЁA-Z0-9«„“])',value)
    title_tokens=norm(title); out=[]
    for sentence in sentences:
        sentence=sentence.strip()
        if not sentence or author_bio(sentence) or sentence.endswith(('…','...')):continue
        if title_tokens and norm(sentence)==title_tokens:continue
        if not sentence.endswith(('.', '!', '?', '»', '”', '"')):
            # Text already shorter than the budget may be an unpunctuated complete lead.
            if len(sentences)!=1 or len(sentence)>limit-1 or re.search(r'\b(?:и|или|что|как|с|в|на|для|который|которые|которых|and|or|the|of|to)$',sentence,re.I):continue
            sentence+='.'
        if len(' '.join(out+[sentence]))>limit:
            if out:break
            continue
        out.append(sentence)
        if len(out)>=max_sentences:break
    return ' '.join(out)


def usable_editorial(decision,minimum=70):
    if not decision or decision.get('provider')=='unavailable':return False
    h=str(decision.get('headline_ru','')).strip(); lead=str(decision.get('lead_ru','')).strip()
    return (decision.get('content_type')=='news' and decision.get('is_factual_news') is True
        and decision.get('score',0)>=minimum and decision.get('confidence',0)>=.70
        and 10<=len(h)<=110 and 45<=len(lead)<=340
        and bool(re.search(r'[а-яё]',h,re.I)) and bool(re.search(r'[а-яё]',lead,re.I))
        and not h.endswith(('…','...')) and len(complete_lead(lead,h))>=40 and not author_bio(lead))


URGENT_CUE=re.compile(r"\b(?:officially announced|announces?|confirmed|first trailer|release date|launch(?:es|ed)? today|out now|available now|new season|sequel|major update|world premiere|acqui(?:res|sition)|shut(?:s|ting)? down|cancel(?:led|ed)|delay(?:ed)?|unexpected|surprise launch|release(?:s|d) (?:on|today))\b|официально|подтвердил|анонс|дата выхода|первый трейлер|сегодня выш|новый сезон|закрыва|отмен|перенос|приобрет|新作|発表|公開|放送決定|制作決定",re.I)
NO_URGENT=re.compile(r"\b(?:rumou?r|leak|reportedly|allegedly|opinion|review|wishlist|speculation|thinks|wants to)\b|слух|утечк|предположен|обзор|мнение",re.I)

def urgent_candidate(channel,title,age_hours):
    return (age_hours is not None and 0<=age_hours<=6 and bool(URGENT_CUE.search(str(title))) and not NO_URGENT.search(str(title)) and not off_topic_title(channel,title))

def verified_urgent(decision,minimum=70):
    return usable_editorial(decision,minimum) and decision.get('is_urgent') is True and decision.get('score',0)>=90 and decision.get('confidence',0)>=.90

def reserve_urgent_review(conn,channel,now,tz,limit):
    local_date=now.astimezone(tz).date().isoformat();key='urgent_reviews:'+channel+':'+local_date
    conn.commit();conn.execute('BEGIN IMMEDIATE')
    try:
        row=conn.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone();used=int(row[0]) if row else 0
        if used>=limit:conn.rollback();return False
        conn.execute('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)',(key,str(used+1)));conn.commit();return True
    except Exception:conn.rollback();raise


def day_bounds(now,tz):
    local=now.astimezone(tz); start=local.replace(hour=0,minute=0,second=0,microsecond=0)
    return start.astimezone(timezone.utc).isoformat(), (start+timedelta(days=1)).astimezone(timezone.utc).isoformat()


def prepare_history(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS editorial_publications (id INTEGER PRIMARY KEY, channel TEXT NOT NULL, title TEXT NOT NULL, source_url TEXT NOT NULL DEFAULT \'\', posted_at TEXT NOT NULL)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_editorial_publications_time ON editorial_publications(channel,posted_at)')
    conn.execute('CREATE TABLE IF NOT EXISTS telegram_publications (source_url TEXT PRIMARY KEY, channel TEXT NOT NULL, posted_at TEXT NOT NULL)')


def count_today(conn,channel,now,tz):
    start,end=day_bounds(now,tz)
    return conn.execute('SELECT COUNT(*) FROM telegram_publications WHERE channel=? AND posted_at>=? AND posted_at<?',(channel,start,end)).fetchone()[0]+conn.execute("SELECT COUNT(*) FROM editorial_publications WHERE channel=? AND source_url='' AND posted_at>=? AND posted_at<?",(channel,start,end)).fetchone()[0]


def reserve_publication(conn,channel,title,source_url,now,tz,cap,urgent=False,urgent_extra=2):
    """Durable atomic reservation. Count existing source publications plus new no-source items."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        if cap and count_today(conn,channel,now,tz)>=cap+(urgent_extra if urgent else 0):conn.rollback();return 'cap'
        if source_url and conn.execute('SELECT 1 FROM telegram_publications WHERE source_url=?',(source_url,)).fetchone():conn.rollback();return 'duplicate'
        # Short window avoids conflating later developments of the same franchise.
        rows=conn.execute('SELECT title FROM editorial_publications WHERE channel=? AND posted_at>=? ORDER BY posted_at DESC LIMIT 200',(channel,(now-timedelta(hours=48)).isoformat())).fetchall()
        if source_url and any(same_headline(title,r[0]) for r in rows):conn.rollback();return 'duplicate'
        if source_url:conn.execute('INSERT INTO telegram_publications VALUES (?,?,?)',(source_url,channel,now.isoformat()))
        conn.execute('INSERT INTO editorial_publications(channel,title,source_url,posted_at) VALUES (?,?,?,?)',(channel,title,source_url,now.isoformat()));conn.commit();return 'reserved'
    except Exception:conn.rollback();raise
