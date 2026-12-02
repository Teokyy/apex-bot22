import asyncio, hashlib, html, logging, os, sqlite3
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit
import feedparser
from aiogram import Bot, Dispatcher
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
FEEDS={'anime':[('Anime News Network','https://www.animenewsnetwork.com/all/rss.xml'),('MyAnimeList','https://myanimelist.net/rss/news.xml')],'gaming':[('PC Gamer','https://www.pcgamer.com/rss/'),('Gematsu','https://www.gematsu.com/feed'),('Steam','https://store.steampowered.com/feeds/news.xml')]}
PAUSED={'anime':False,'gaming':False}

def db():
 Path(DB).parent.mkdir(parents=True,exist_ok=True)
 c=sqlite3.connect(DB)
 c.execute('CREATE TABLE IF NOT EXISTS seen (url TEXT PRIMARY KEY, channel TEXT, posted TEXT)')
 c.commit(); return c

def clean(url):
 p=urlsplit(url.strip())
 q='&'.join(x for x in p.query.split('&') if x and not x.lower().startswith(('utm_','fbclid=','gclid=')))
 return urlunsplit((p.scheme,p.netloc.lower(),p.path.rstrip('/'),q,''))

def format_post(source,e):
 title=html.escape((e.get('title') or 'Новость')[:250])
 summary=html.escape((e.get('summary') or 'Подробности — по ссылке.')[:500])
 link=html.escape(clean(e.get('link','')),quote=True)
 return '<b>'+title+'</b>\\n\\n'+summary+'\\n\\n📰 '+html.escape(source)+'\\n<a href="'+link+'">Источник</a>'

async def poll(bot,key):
 if PAUSED[key]: return
 c=db()
 try:
  for name,url in FEEDS[key]:
   count=0
   try:
    feed=await asyncio.to_thread(feedparser.parse,url)
    for e in feed.entries:
     link=clean(e.get('link',''))
     if not link or c.execute('SELECT 1 FROM seen WHERE url=?',(link,)).fetchone(): continue
     await bot.send_message(CHANNELS[key],format_post(name,e))
     c.execute('INSERT OR IGNORE INTO seen VALUES (?,?,?)',(link,key,datetime.now(timezone.utc).isoformat())); c.commit()
     count+=1
     if count>=LIMIT: break
   except Exception: log.exception('RSS source failed: %s',name)
 finally: c.close()

async def worker(bot):
 while True:
  for key in ('anime','gaming'):
   try: await poll(bot,key)
   except Exception: log.exception('Polling failed: %s',key)
  await asyncio.sleep(INTERVAL*60)

def admin(m): return bool(m.from_user and m.from_user.id in ADMINS)
async def start(m): await m.answer('NewsMuds: новости AniMuds и GameMuds.')
async def status(m):
 if admin(m): await m.answer('AniMuds: '+('пауза' if PAUSED['anime'] else 'активен')+'\\nGameMuds: '+('пауза' if PAUSED['gaming'] else 'активен'))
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
async def health(_): return web.json_response({'status':'ok','bot_configured':bool(TOKEN)})

async def main():
 db().close()
 app=web.Application(); app.router.add_get('/health',health)
 runner=web.AppRunner(app); await runner.setup(); await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','8080'))).start()
 if not TOKEN:
  log.warning('BOT_TOKEN missing; health-only mode'); await asyncio.Event().wait(); return
 bot=Bot(TOKEN); dp=Dispatcher()
 dp.message.register(start,Command('start')); dp.message.register(status,Command('status')); dp.message.register(pause,Command('pause')); dp.message.register(resume,Command('resume'))
 task=asyncio.create_task(worker(bot))
 try: await dp.start_polling(bot)
 finally: task.cancel(); await bot.session.close(); await runner.cleanup()

if __name__=='__main__': asyncio.run(main())