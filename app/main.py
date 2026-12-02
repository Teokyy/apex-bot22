import asyncio, html, logging, os, re, sqlite3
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

logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO'))
log=logging.getLogger('newsmuds')
TOKEN=os.getenv('BOT_TOKEN','')
ADMINS={int(x) for x in os.getenv('ADMIN_IDS','').split(',') if x.strip().isdigit()}
CHANNELS={'anime':os.getenv('ANIME_CHANNEL','@animuds'),'gaming':os.getenv('GAMING_CHANNEL','@gamemuds')}
DB=os.getenv('DATABASE_PATH','/data/news.db')
INTERVAL=max(5,int(os.getenv('POLL_INTERVAL_MINUTES','15')))
LIMIT=max(1,int(os.getenv('MAX_POSTS_PER_FEED','2')))
TRANSLATE=os.getenv('TRANSLATE_TO_RUSSIAN','true').lower() not in ('0','false','no')
FEEDS={
 'anime':[
  ('Anime News Network','https://www.animenewsnetwork.com/all/rss.xml'),
  ('MyAnimeList','https://myanimelist.net/rss/news.xml'),
  ('Anime Corner','https://animecorner.me/feed/'),
  ('Crunchyroll News','https://www.crunchyroll.com/news/rss')
 ],
 'gaming':[
  ('PC Gamer','https://www.pcgamer.com/rss/'),
  ('Gematsu','https://www.gematsu.com/feed'),
  ('Steam','https://store.steampowered.com/feeds/news.xml')
 ]
}
PAUSED={'anime':False,'gaming':False}
HTTP_TIMEOUT=aiohttp.ClientTimeout(total=18,connect=8)

def db():
 Path(DB).parent.mkdir(parents=True,exist_ok=True)
 c=sqlite3.connect(DB)
 c.execute('CREATE TABLE IF NOT EXISTS seen (url TEXT PRIMARY KEY, channel TEXT, posted TEXT)')
 c.commit(); return c

def clean(url):
 p=urlsplit(url.strip())
 q='&'.join(x for x in p.query.split('&') if x and not x.lower().startswith(('utm_','fbclid=','gclid=')))
 return urlunsplit((p.scheme,p.netloc.lower(),p.path.rstrip('/'),q,''))

def plain(value):
 value=html.unescape(str(value or ''))
 value=re.sub(r'<(script|style)[^>]*>.*?</\\1>',' ',value,flags=re.I|re.S)
 value=re.sub(r'<[^>]+>',' ',value)
 return re.sub(r'\\s+',' ',value).strip()

async def translate_ru(session,text):
 text=plain(text)
 if not text or not TRANSLATE: return text
 try:
  params={'client':'gtx','sl':'auto','tl':'ru','dt':'t','q':text[:4500]}
  async with session.get('https://translate.googleapis.com/translate_a/single',params=params,timeout=HTTP_TIMEOUT) as response:
   response.raise_for_status()
   data=await response.json(content_type=None)
  translated=''.join(part[0] for part in data[0] if part and part[0])
  return translated.strip() or text
 except Exception:
  log.exception('Translation failed; original text will be used')
  return text

def image_url(entry):
 candidates=[]
 for item in entry.get('media_content',[]) or []:
  if item.get('url') and (item.get('type','').startswith('image/') or re.search(r'\\.(jpg|jpeg|png|webp)(\\?|$)',item['url'],re.I)):
   candidates.append(item['url'])
 for item in entry.get('media_thumbnail',[]) or []:
  if item.get('url'): candidates.append(item['url'])
 for item in entry.get('enclosures',[]) or []:
  if item.get('href') and (item.get('type','').startswith('image/') or re.search(r'\\.(jpg|jpeg|png|webp)(\\?|$)',item['href'],re.I)):
   candidates.append(item['href'])
 raw=entry.get('summary') or entry.get('description') or ''
 match=re.search(r'<img[^>]+src=[\\"\\']([^\\"\\']+)',raw,re.I)
 if match: candidates.append(match.group(1))
 for candidate in candidates:
  if candidate.startswith('//'): candidate='https:'+candidate
  if candidate.startswith('https://') or candidate.startswith('http://'): return candidate
 return None

async def page_image(session,link):
 try:
  async with session.get(link,timeout=HTTP_TIMEOUT,headers={'User-Agent':'Mozilla/5.0 (compatible; NewsMuds/1.0)'},allow_redirects=True) as response:
   if response.status >= 400: return None
   page=await response.text(errors='ignore')
  for pattern in (r'<meta[^>]+property=[\\"\\']og:image[\\"\\'][^>]+content=[\\"\\']([^\\"\\']+)',
                  r'<meta[^>]+content=[\\"\\']([^\\"\\']+)[\\"\\'][^>]+property=[\\"\\']og:image[\\"\\']',
                  r'<meta[^>]+name=[\\"\\']twitter:image[\\"\\'][^>]+content=[\\"\\']([^\\"\\']+)'):
   match=re.search(pattern,page,re.I)
   if match:
    candidate=urljoin(link,html.unescape(match.group(1)))
    if candidate.startswith(('https://','http://')): return candidate
 except Exception:
  log.debug('Could not extract article image: %s',link,exc_info=True)
 return None

def anime_category(title,summary):
 text=(title+' '+summary).lower()
 if any(x in text for x in ('manga',' манга','comic','комикс','volume','chapter','том ','глава ')): return '📚 Манга'
 if any(x in text for x in ('film','movie',' кино','фильм','theatrical','box office','премьера в кино')): return '🎬 Аниме-фильм'
 if any(x in text for x in ('live-action','live action','игровой фильм','экранизац')): return '🎥 Экранизация'
 return '✨ Аниме'

async def format_post(session,source,e,key):
 original_title=plain(e.get('title')) or 'Новость'
 original_summary=plain(e.get('summary') or e.get('description'))
 title=await translate_ru(session,original_title)
 summary=await translate_ru(session,original_summary[:1200]) if original_summary else 'Подробности — по ссылке.'
 title=html.escape(title[:230])
 summary=html.escape(summary[:650])
 link=html.escape(clean(e.get('link','')),quote=True)
 if key=='anime':
  category=anime_category(original_title,original_summary)
  header=category+'  <b>'+title+'</b>'
 else:
  header='🎮  <b>'+title+'</b>'
 body=header+'\\n\\n'+summary+'\\n\\n📰 '+html.escape(source)+'  ·  <a href="'+link+'">Читать оригинал</a>'
 photo=image_url(e)
 # Telegram photo captions are limited to 1024 characters.
 if len(body)>1000: body=body[:997]+'…'
 return body,photo

async def poll(bot,key,session):
 if PAUSED[key]: return
 c=db()
 try:
  for name,url in FEEDS[key]:
   count=0
   try:
    feed=await asyncio.to_thread(feedparser.parse,url)
    if getattr(feed,'bozo',False): log.warning('RSS parse warning for %s: %s',name,getattr(feed,'bozo_exception',None))
    for e in feed.entries:
     link=clean(e.get('link',''))
     if not link or c.execute('SELECT 1 FROM seen WHERE url=?',(link,)).fetchone(): continue
     text,photo=await format_post(session,name,e,key)
     if photo:
      try: await bot.send_photo(CHANNELS[key],photo=photo,caption=text)
      except Exception:
       log.exception('Image delivery failed for %s; sending text post',name)
       await bot.send_message(CHANNELS[key],text,disable_web_page_preview=False)
     else:
      await bot.send_message(CHANNELS[key],text,disable_web_page_preview=False)
     c.execute('INSERT OR IGNORE INTO seen VALUES (?,?,?)',(link,key,datetime.now(timezone.utc).isoformat())); c.commit()
     count+=1
     if count>=LIMIT: break
   except Exception: log.exception('RSS source failed: %s',name)
 finally: c.close()

async def worker(bot,session):
 while True:
  for key in ('anime','gaming'):
   try: await poll(bot,key,session)
   except Exception: log.exception('Polling failed: %s',key)
  await asyncio.sleep(INTERVAL*60)

def admin(m): return bool(m.from_user and m.from_user.id in ADMINS)
async def start(m): await m.answer('NewsMuds: новости AniMuds и GameMuds. Новости AniMuds автоматически переводятся на русский и публикуются с изображением, если оно есть в RSS.')
async def show_id(m): await m.answer('Твой Telegram ID: '+str(m.from_user.id if m.from_user else 'неизвестен'))
async def sources(m):
 if not admin(m): return
 lines=['AniMuds:']+[f'• {n}: {u}' for n,u in FEEDS['anime']]+['','GameMuds:']+[f'• {n}: {u}' for n,u in FEEDS['gaming']]
 await m.answer('\\n'.join(lines),disable_web_page_preview=True)
async def status(m):
 if admin(m): await m.answer('AniMuds: '+('пауза' if PAUSED['anime'] else 'активен')+'\\nGameMuds: '+('пауза' if PAUSED['gaming'] else 'активен')+'\\nПеревод на русский: '+('включён' if TRANSLATE else 'выключен'))
async def pause(m):
 if not admin(m): return
 target=(m.text or '').partition(' ')[2].strip().lower() or 'all'
 if target in ('anime','animuds','all'): PAUSED['anime']=True
 if target in ('gaming','gamemuds','all'): PAUSED['gaming']=True
 await m.answer('Пауза: '+target)
async def resume(m):
 if not admin(m): return
 target=(m.text or '').partition(' ')[2].strip().lower() or 'all'
 if target in ('anime','animuds','all'): PAUSED['anime']=False
 if target in ('gaming','gamemuds','all'): PAUSED['gaming']=False
 await m.answer('Возобновлено: '+target)
async def testpost(m):
 if not admin(m): return
 target=(m.text or '').partition(' ')[2].strip().lower() or 'all'
 targets=[]
 if target in ('anime','animuds','all'): targets.append(('anime','AniMuds'))
 if target in ('gaming','gamemuds','all'): targets.append(('gaming','GameMuds'))
 if not targets:
  await m.answer('Использование: /testpost anime, /testpost gaming или /testpost all')
  return
 for key,label in targets:
  await m.bot.send_message(CHANNELS[key], '<b>ТЕСТОВАЯ ПУБЛИКАЦИЯ NEWSMUDS</b>\\n\\nБот подключён к каналу и может отправлять сообщения. Это проверочный пост — его можно удалить.')
 await m.answer('Тестовая публикация отправлена: '+', '.join(label for _,label in targets))

async def health(_): return web.json_response({'status':'ok','bot_configured':bool(TOKEN),'translation_enabled':TRANSLATE})

async def main():
 db().close()
 app=web.Application(); app.router.add_get('/health',health)
 runner=web.AppRunner(app); await runner.setup(); await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','8080'))).start()
 if not TOKEN:
  log.warning('BOT_TOKEN missing; health-only mode'); await asyncio.Event().wait(); return
 bot=Bot(TOKEN,default=DefaultBotProperties(parse_mode=ParseMode.HTML)); dp=Dispatcher()
 dp.message.register(start,Command('start')); dp.message.register(show_id,Command('id')); dp.message.register(status,Command('status')); dp.message.register(pause,Command('pause')); dp.message.register(resume,Command('resume')); dp.message.register(sources,Command('sources')); dp.message.register(testpost,Command('testpost'))
 async with aiohttp.ClientSession() as session:
  task=asyncio.create_task(worker(bot,session))
  try: await dp.start_polling(bot)
  finally: task.cancel(); await bot.session.close(); await runner.cleanup()

if __name__=='__main__': asyncio.run(main())
