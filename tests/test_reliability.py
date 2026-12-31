import asyncio
import tempfile
import unittest
from contextlib import ExitStack, closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from app import main, editorial

ENTRY = {'link':'https://example.com/news','title':'Elden Ring expansion released','summary':'Elden Ring fan-made expansion released with four new maps and new bosses. Players can download the free update today from the mod page.'}
DUP = {'link':'https://example.com/duplicate','title':'Elden Ring DLC released','summary':ENTRY['summary']}
DECISION = {'provider':'primary','score':88,'confidence':.95,'tier':'A','content_type':'news','is_factual_news':True,'rubric':'Новости','reason':'Фанатский проект получил крупный релиз.','headline_ru':'Для Elden Ring вышло фанатское дополнение','lead_ru':'Авторы мода добавили четыре новые карты и боссов. Дополнение доступно бесплатно.'}

class Response:
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    def raise_for_status(self): pass
    async def read(self): return b'feed'

class PipelineReliability(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_does_not_hold_write_lock_across_next_story(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as st:
            for k,v in {'DB':td+'/news.db','_DB_SCHEMA_READY':False,'FEEDS':{'gaming':[('Example','https://example.com/feed')]},'MAX_EDITORIAL_REVIEWS_PER_CYCLE':1,'_ARTICLE_RETRY_AFTER':{}}.items():
                st.enter_context(patch.object(main,k,v))
            st.enter_context(patch.object(main,'editorial_provider_available',return_value=True))
            st.enter_context(patch.object(main,'editorial_ai_configured',return_value=True))
            st.enter_context(patch.object(main.feedparser,'parse',return_value=SimpleNamespace(entries=[DUP, ENTRY])))
            st.enter_context(patch.object(main,'score_news',side_effect=[90,80]))
            st.enter_context(patch.object(main,'recent_duplicate_exists',side_effect=lambda c,k,t,s: t==DUP['title']))
            async def fetch(*args):
                # Simulate another coroutine publishing while the collector awaits network IO.
                with closing(main.db()) as writer:
                    writer.execute("INSERT INTO settings VALUES ('concurrent','ok')")
                    writer.commit()
                return ENTRY['summary']
            st.enter_context(patch.object(main,'fetch_article_text',side_effect=fetch))
            review=st.enter_context(patch.object(main,'review_story',AsyncMock(return_value=DECISION)))
            st.enter_context(patch.object(main,'translate_ru_required',AsyncMock(side_effect=RuntimeError('translator unavailable'))))
            st.enter_context(patch.object(main,'article_trailer_link',AsyncMock(return_value='')))
            st.enter_context(patch.object(main,'page_image',AsyncMock(return_value='https://example.com/image.jpg')))
            await main.collect_channel(SimpleNamespace(get=lambda *a,**kw:Response()),'gaming')
            self.assertEqual(review.await_count,1)
            with closing(main.db()) as check:
                self.assertEqual(main.setting(check,'concurrent',''),'ok')
                row=check.execute("SELECT title,caption,full_text FROM queue WHERE status='pending'").fetchone()
                self.assertEqual(row[0],DECISION['headline_ru']);self.assertIn('четыре новые карты',row[1]);self.assertEqual(row[2],'')
                self.assertTrue(check.execute('SELECT 1 FROM seen WHERE url=?',(DUP['link'],)).fetchone())
    async def test_store_item_commits_before_next_translation(self):
        with tempfile.TemporaryDirectory() as td, patch.object(main,'DB',td+'/news.db'),patch.object(main,'_DB_SCHEMA_READY',False),patch.object(main,'translate_ru_required',AsyncMock(return_value='Проверенная раздача игры')):
            with closing(main.db()) as conn:
                self.assertTrue(await main.enqueue_store_item(None,conn,'Store','title','summary','https://example.com/game',None,'giveaway',175))
                self.assertFalse(conn.in_transaction)
                with closing(main.db()) as writer:
                    writer.execute("INSERT INTO settings VALUES ('other','ok')");writer.commit()
    async def test_cooldown_does_not_fetch_or_spend_urgent_slots(self):
        with patch.object(main,'editorial_provider_available',return_value=False),patch.object(main,'db') as db:
            await main.collect_channel(None,'gaming',urgent_only=True)
            db.assert_not_called()
    def test_bad_article_deferred_not_permanently_seen(self):
        with patch.object(main,'_ARTICLE_RETRY_AFTER',{}),patch.object(main.time,'monotonic',return_value=100):
            main.defer_article('gaming',ENTRY['link'],urgent_only=True)
            self.assertEqual(main._ARTICLE_RETRY_AFTER[('gaming',ENTRY['link'])],1900)

class LimitError(Exception):
    status=429
    headers={'Retry-After':'3600'}

class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_respect_retry_after_and_skip_rate_limited_providers(self):
        with patch.object(editorial,'configured',return_value=True),patch.object(editorial,'backup_configured',return_value=True),patch.object(editorial,'_PROVIDER_COOLDOWN',{}),patch.object(editorial,'_RATE_LIMIT_STREAK',{}),patch.object(editorial.time,'monotonic',return_value=100),patch.object(editorial,'_request_review',AsyncMock(side_effect=LimitError('rate limited'))) as req:
            first=await editorial.review_story(None,'gaming','title','body')
            self.assertEqual(first['provider'],'unavailable')
            self.assertEqual(req.await_count,2)
            self.assertEqual(editorial._PROVIDER_COOLDOWN,{'primary':3700,'backup':3700})
            self.assertFalse(editorial.provider_available())
            second=await editorial.review_story(None,'gaming','title','body')
            self.assertEqual(second['provider'],'unavailable');self.assertEqual(req.await_count,2)
    async def test_review_and_translation_share_semaphore(self):
        active=0;peak=0
        async def fake(*args):
            nonlocal active,peak
            active+=1;peak=max(peak,active); await asyncio.sleep(.01);active-=1
            return DECISION if len(args)==6 else 'Перевод'
        with patch.object(editorial,'configured',return_value=True),patch.object(editorial,'backup_configured',return_value=False),patch.object(editorial,'_PROVIDER_COOLDOWN',{}),patch.object(editorial,'_RATE_LIMIT_STREAK',{}),patch.object(editorial,'_REVIEW_SEMAPHORE',asyncio.Semaphore(1)),patch.object(editorial,'_request_review',side_effect=fake),patch.object(editorial,'_request_translation',side_effect=fake):
            await asyncio.gather(editorial.review_story(None,'gaming','title','body'),editorial.translate_to_russian(None,'body'))
            self.assertEqual(peak,1)
