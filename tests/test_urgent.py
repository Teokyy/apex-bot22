import sqlite3,tempfile,unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch,AsyncMock
from zoneinfo import ZoneInfo
from app import main
from app.quality import urgent_candidate,verified_urgent,prepare_history,count_today,reserve_publication,reserve_urgent_review

class UrgentTests(unittest.TestCase):
 def test_candidate_requires_fresh_and_not_rumor(self):
  self.assertTrue(urgent_candidate('anime','New season officially announced',.5));self.assertFalse(urgent_candidate('anime','New season reportedly announced',.5));self.assertFalse(urgent_candidate('anime','New season officially announced',7));self.assertFalse(urgent_candidate('gaming','JoJo tea set officially announced',.1))
  d={'provider':'primary','score':94,'confidence':.96,'content_type':'news','is_factual_news':True,'is_urgent':True,'headline_ru':'Студия объявила продолжение','lead_ru':'Студия официально подтвердила новый сезон. Премьера состоится в январе.'};self.assertTrue(verified_urgent(d));self.assertFalse(verified_urgent(dict(d,is_urgent=False)));self.assertFalse(verified_urgent(dict(d,confidence=.8)));self.assertFalse(verified_urgent(dict(d,score=89)))
 def test_daily_bound_two_extra_and_review_budget(self):
  c=sqlite3.connect(':memory:');prepare_history(c);c.execute('CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT)');c.commit();now=datetime(2026,12,30,1,tzinfo=timezone.utc);tz=ZoneInfo('Asia/Yekaterinburg')
  for n in range(6):self.assertEqual(reserve_publication(c,'gaming',f'Normal {n}','',now,tz,6),'reserved')
  self.assertEqual(reserve_publication(c,'gaming','Normal','',now,tz,6),'cap')
  for n in range(2):self.assertEqual(reserve_publication(c,'gaming',f'Urgent {n}','',now,tz,6,urgent=True),'reserved')
  self.assertEqual(reserve_publication(c,'gaming','Urgent third','',now,tz,6,urgent=True),'cap');self.assertEqual(count_today(c,'gaming',now,tz),8)
  for _ in range(4):self.assertTrue(reserve_urgent_review(c,'gaming',now,tz,4))
  self.assertFalse(reserve_urgent_review(c,'gaming',now,tz,4));self.assertTrue(reserve_urgent_review(c,'anime',now,tz,4))

class UrgentPipelineTests(unittest.IsolatedAsyncioTestCase):
 async def test_real_publisher_bypasses_cooldown_and_six_cap_only_for_urgent(self):
  with tempfile.TemporaryDirectory() as td,patch.object(main,'DB',td+'/news.db'),patch.object(main,'_DB_SCHEMA_READY',False),patch.object(main,'DAILY_CAP',6),patch.object(main,'URGENT_EXTRA',2),patch.object(main,'DISCORD_WEBHOOKS',{'anime':'','gaming':''}),patch.object(main,'publish_discord',AsyncMock()):
   now=datetime.now(timezone.utc);c=main.db()
   for n in range(6):reserve_publication(c,'gaming',f'Post {n}','',now,main.EDITORIAL_TZ,6)
   main.set_setting(c,'last_post_at',now.isoformat());c.commit()
   for n,urgent in enumerate([0,1,1,1]):
    title=['Обычная публикация','Закрывается крупная студия','Выходит новая игра','Состоялся внезапный релиз'][n]
    caption=main.format_caption('gaming','Source',title,'Студия официально сообщила важные подробности.',title,f'https://example.com/{n}')
    c.execute("INSERT INTO queue(url,channel,caption,score,title,created_at,status,published_at,editorial_confidence,content_type,quality_version,urgent) VALUES (?,?,?,?,?,?,'pending',?,?, 'news',1,?)",(f'https://example.com/{n}','gaming',caption,95,title,now.isoformat(),now.isoformat(),.95,urgent))
   c.commit();c.close()
   bot=AsyncMock();await main.publish_one(bot,None);await main.publish_one(bot,None);await main.publish_one(bot,None)
   c=main.db();self.assertEqual(c.execute("SELECT COUNT(*) FROM queue WHERE status='posted'").fetchone()[0],2);self.assertEqual(c.execute("SELECT status FROM queue WHERE urgent=0").fetchone()[0],'pending');self.assertEqual(count_today(c,'gaming',now,main.EDITORIAL_TZ),8);c.close()
