import sqlite3, unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from app import main, editorial

GOOD = dict(provider='backup', score=62, tier='B', confidence=.93, is_factual_news=True,
            content_type='news', reason='Проверенная новость.', rubric='Новости', headline_ru='HellHeart Breaker выйдет на Nintendo Switch',
            lead_ru='Студия объявила о выходе игры на Nintendo Switch. Релиз запланирован на 2027 год.')

class BalancedNewsTest(unittest.TestCase):
    def test_quiet_feed_only_allows_verified_fresh_B(self):
        args=('gaming','HellHeart Breaker coming to Nintendo Switch',3,0)
        self.assertTrue(main.balanced_editorial(GOOD,*args))
        for bad in (dict(GOOD,score=59),dict(GOOD,confidence=.84),dict(GOOD,content_type='rumor'),dict(GOOD,is_factual_news=False),dict(GOOD,lead_ru='Новая игра…')):
            self.assertFalse(main.balanced_editorial(bad,*args))
        self.assertFalse(main.balanced_editorial(GOOD,*args[:2],25,0))
        self.assertFalse(main.balanced_editorial(GOOD,*args[:2],None,0))
        self.assertFalse(main.balanced_editorial(GOOD,*args[:3],2))
        self.assertTrue(main.balanced_editorial(dict(GOOD,score=85),*args[:3],2))
        self.assertFalse(main.verified_urgent(GOOD))
    def test_quiet_budget_respects_normal_and_urgent_limit(self):
        with patch.object(main,'MAX_EDITORIAL_REVIEWS_PER_CYCLE',1),patch.object(main,'ready_story_count',return_value=0) as count:
            now=datetime.now(timezone.utc)
            self.assertEqual(main.balanced_review_budget(None,'gaming',False,now),3)
            self.assertEqual(main.balanced_review_budget(None,'gaming',True,now),1)
            count.return_value=2
            self.assertEqual(main.balanced_review_budget(None,'gaming',False,now),1)
    def test_503_cooldown_does_not_retry_every_story(self):
        class Unavailable(Exception):
            status=503
            headers={}
        with patch.object(editorial,'_PROVIDER_COOLDOWN',{}),patch.object(editorial,'_RATE_LIMIT_STREAK',{}),patch.object(editorial.time,'monotonic',return_value=100):
            editorial._note_provider_failure('primary',Unavailable('Service unavailable'))
            self.assertEqual(editorial._PROVIDER_COOLDOWN['primary'],1000)
            editorial._note_provider_failure('primary',Unavailable('Service unavailable'))
            self.assertEqual(editorial._PROVIDER_COOLDOWN['primary'],1900)
            editorial._note_provider_success('primary')
            self.assertNotIn('primary',editorial._PROVIDER_COOLDOWN)


class BalancedPipelineTest(unittest.IsolatedAsyncioTestCase):
    async def test_quiet_feed_keeps_reviewing_after_two_rejections(self):
        import tempfile, time
        from contextlib import ExitStack, closing
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from test_reliability import Response
        entries=[
            dict(link='https://example.com/opinion',title='Zelda opinion roundup',summary='A long article about Zelda opinions, fan rankings and personal recommendations. The article explains personal ratings in considerable detail.',published_parsed=time.gmtime()),
            dict(link='https://example.com/rumor',title='GTA rumor about new feature',summary='A long article about GTA rumors. Fans speculate about new features, but Rockstar has not confirmed the details in an official announcement.',published_parsed=time.gmtime()),
            dict(link='https://example.com/release',title='HellHeart Breaker coming to Nintendo Switch',summary='The studio confirmed HellHeart Breaker will launch on Nintendo Switch in 2027. The publisher provided official confirmation of the planned console release.',published_parsed=time.gmtime()),
        ]
        with tempfile.TemporaryDirectory() as td, ExitStack() as st:
            for k,v in {'DB':td+'/news.db','_DB_SCHEMA_READY':False,'FEEDS':{'gaming':[('Example','https://example.com/feed')]},'MAX_EDITORIAL_REVIEWS_PER_CYCLE':1,'_ARTICLE_RETRY_AFTER':{}}.items():
                st.enter_context(patch.object(main,k,v))
            for k,v in {'editorial_provider_available':True,'editorial_ai_configured':True,'recent_duplicate_exists':False,'article_text_matches_title':True}.items():
                st.enter_context(patch.object(main,k,return_value=v))
            st.enter_context(patch.object(main,'score_news',side_effect=[100,90,80]))
            st.enter_context(patch.object(main.feedparser,'parse',return_value=SimpleNamespace(entries=entries)))
            st.enter_context(patch.object(main,'fetch_article_text',AsyncMock(side_effect=[e['summary'] for e in entries])))
            review=st.enter_context(patch.object(main,'review_story',AsyncMock(side_effect=[dict(GOOD,score=30,tier='D',content_type='opinion'),dict(GOOD,score=30,tier='D',content_type='rumor'),GOOD])))
            st.enter_context(patch.object(main,'translate_ru_required',AsyncMock(side_effect=RuntimeError('temporarily unavailable'))))
            st.enter_context(patch.object(main,'article_trailer_link',AsyncMock(return_value='')))
            st.enter_context(patch.object(main,'page_image',AsyncMock(return_value='https://example.com/image.jpg')))
            await main.collect_channel(SimpleNamespace(get=lambda *a,**kw:Response()),'gaming')
            self.assertEqual(review.await_count,3)
            with closing(main.db()) as c:
                self.assertEqual(c.execute("SELECT title,score,urgent FROM queue WHERE status='pending'").fetchall(),[(GOOD['headline_ru'],62,0)])
                self.assertEqual(c.execute("SELECT count(*) FROM queue WHERE status='rejected'").fetchone()[0],2)
