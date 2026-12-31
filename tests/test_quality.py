import asyncio, json, sqlite3, tempfile, unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from app import main
from app.quality import off_topic_title, author_bio, complete_lead, usable_editorial, same_headline, prepare_history, count_today, reserve_publication

class QualityTest(unittest.TestCase):
 def test_noise_and_bio(self):
  self.assertTrue(off_topic_title('anime','Japan hot springs ranking announced'))
  self.assertTrue(off_topic_title('gaming','JoJo Golden Wind tea set announced'))
  self.assertTrue(off_topic_title('gaming','RTX 3090 compiles Linux kernel and SQLite faster'))
  self.assertFalse(off_topic_title('gaming','Elden Ring fan-made expansion released'))
  self.assertTrue(author_bio('Anthony is an Irish journalist specializing in games and entertainment.'))
 def test_complete_lead(self):
  self.assertEqual(complete_lead('Студия объявила продолжение. ' + 'Слишком длинная фраза '*40+'…',limit=130),'Студия объявила продолжение.')
  self.assertFalse(complete_lead('Студия представила новую игру и…'))
 def test_edit_gate(self):
  good={'provider':'primary','score':85,'confidence':.95,'is_factual_news':True,'content_type':'news','headline_ru':'Новый трейлер показали сегодня','lead_ru':'Студия представила второй трейлер. Выход подтверждён на январь.'}
  self.assertTrue(usable_editorial(good));self.assertFalse(usable_editorial(dict(good,score=60)));self.assertFalse(usable_editorial(dict(good,lead_ru='Новая игра…')));self.assertFalse(usable_editorial(dict(good,is_factual_news=False)))
 def test_patch_duplicate(self):
  self.assertTrue(same_headline('Professor Layton and the New World of Steam update announced','Professor Layton and the New World of Steam 1.0.3 update'))
  self.assertFalse(same_headline('Professor Layton and the New World of Steam patch 1.0.3','Professor Layton and the New World of Steam patch 1.0.4'))
 def test_shared_daily_cap_and_dedupe(self):
  c=sqlite3.connect(':memory:');prepare_history(c);c.commit();now=datetime(2026,12,30,1,tzinfo=timezone.utc);tz=ZoneInfo('Asia/Yekaterinburg')
  self.assertEqual(reserve_publication(c,'gaming','Professor Layton New World of Steam update','https://a',now,tz,6),'reserved')
  self.assertEqual(reserve_publication(c,'gaming','Professor Layton New World of Steam patch 1.0.3','https://b',now,tz,6),'duplicate')
  self.assertEqual(reserve_publication(c,'gaming','other','https://a',now,tz,6),'duplicate')
  for n in range(5):self.assertEqual(reserve_publication(c,'gaming',f'Rubric {n}','',now,tz,6),'reserved')
  self.assertEqual(count_today(c,'gaming',now,tz),6)
  self.assertEqual(reserve_publication(c,'gaming','Next','https://c',now,tz,6),'cap')
  self.assertEqual(reserve_publication(c,'anime','Different','https://c',now,tz,6),'reserved')
  self.assertEqual(reserve_publication(c,'gaming','Next','https://d',datetime(2026,12,30,20,tzinfo=timezone.utc),tz,6),'reserved')

class PipelineTest(unittest.IsolatedAsyncioTestCase):
 async def test_real_collect_path_uses_one_review_and_editorial_lead(self):
  with tempfile.TemporaryDirectory() as td, patch.object(main,'DB',td+'/news.db'), patch.object(main,'_DB_SCHEMA_READY',False), patch.object(main,'FEEDS',{'gaming':[('Example','https://example.com/feed')]}), patch.object(main,'MAX_EDITORIAL_REVIEWS_PER_CYCLE',1), patch.object(main,'editorial_ai_configured',return_value=True), patch.object(main,'editorial_provider_available',return_value=True):
   class Response:
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    def raise_for_status(self):pass
    async def read(self):return b'feed'
   session=SimpleNamespace(get=lambda *a,**kw:Response())
   entry=SimpleNamespace(); entry={'link':'https://example.com/news','title':'Elden Ring expansion released','summary':'Elden Ring fan-made expansion released with four new maps and new bosses. Players can download the free update today from the mod page.'}
   noise={'link':'https://example.com/tea','title':'JoJo tea set announced','summary':'New tea set released by Bandai Namco.'}
   decision={'provider':'primary','score':88,'confidence':.95,'tier':'A','content_type':'news','is_factual_news':True,'rubric':'Новости','reason':'Фанатский проект получил крупный релиз.','headline_ru':'Для Elden Ring вышло фанатское дополнение','lead_ru':'Авторы мода добавили четыре новые карты и боссов. Дополнение доступно бесплатно.'}
   review=AsyncMock(return_value=decision)
   with patch.object(main.feedparser,'parse',return_value=SimpleNamespace(entries=[noise,entry])),patch.object(main,'fetch_article_text',AsyncMock(return_value=entry['summary'])),patch.object(main,'review_story',review),patch.object(main,'translate_ru_required',AsyncMock(return_value='Полная статья рассказывает о фанатском дополнении Elden Ring и новых картах.')),patch.object(main,'article_trailer_link',AsyncMock(return_value='')),patch.object(main,'page_image',AsyncMock(return_value='https://example.com/image.jpg')):
    await main.collect_channel(session,'gaming');await main.collect_channel(session,'gaming')
   self.assertEqual(review.await_count,1)
   c=main.db();row=c.execute("SELECT title,caption,quality_version FROM queue WHERE status='pending'").fetchone();c.close()
   self.assertIsNotNone(row);self.assertEqual(row[0],decision['headline_ru']);self.assertEqual(row[2],1)
   title,lead=main.discord_preview(row[1]);self.assertEqual(title,decision['headline_ru']);self.assertIn('четыре новые карты',lead);self.assertFalse(lead.endswith('…'))
