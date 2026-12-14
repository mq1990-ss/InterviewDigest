"""Reader filters and recycle bin exercise real HTTP routes without model calls."""
import contextlib
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web_dashboard as web
import daily_plan
import pipeline


class TestReaderLayout(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for module, field, value in [(web, 'ROOT', self.root), (web, 'STATE_FILE', self.root/'dashboard_state.json'),
                                     (daily_plan, 'ROOT', self.root), (daily_plan, 'STATE_PATH', self.root/'dashboard_state.json'),
                                     (web, 'ACTIVE', {'kind': '', 'episode_id': ''})]:
            self.stack.enter_context(patch.object(module, field, value))
        self.a, self.b = 'a'*16, 'b'*16
        inbox = self.root/'auto_inbox'
        inbox.mkdir()
        for iid, source, title, date in [(self.a, 'Odd Lots - Official Transcripts', 'Older market interview', '2026-11-20T08:00:00Z'),
                                          (self.b, 'Tim Ferriss - Official Transcripts', 'Newer decision interview', '2026-11-25T08:00:00Z')]:
            (inbox/f'{iid}.json').write_text(json.dumps({'id':iid,'source':source,'title':title,'published':date,'status':'transcript_ready'}),encoding='utf-8')
            (inbox/f'{iid}.txt').write_text('Full source transcript\n'*1000,encoding='utf-8')
        (self.root/'logs').mkdir()
        (self.root/'logs'/'web_20261125_a.log').write_text(f'Action: draft; episode: {self.a}; topic: full\nONLY_A_LOG\n',encoding='utf-8')
        (self.root/'logs'/'web_20261125_b.log').write_text(f'Action: plan; episode: {self.b}; topic: \nONLY_B_LOG\n',encoding='utf-8')
        server = web.LocalServer(('127.0.0.1',0),web.Handler)
        self.addCleanup(server.server_close)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join,5)
        self.addCleanup(server.shutdown)
        self.stack.enter_context(patch.object(web,'PORT',server.server_port))
        self.conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=10)
        self.addCleanup(self.conn.close)

    def request(self, method, path, fields=None):
        self.conn.request(method,path,urlencode(fields or {}),{'Content-Type':'application/x-www-form-urlencoded'})
        result=self.conn.getresponse()
        return result.status,dict(result.getheaders()),result.read().decode('utf-8')

    def test_new_arrivals_use_last_completed_refresh(self):
        from bs4 import BeautifulSoup
        report = self.root/'logs'/'source_check_20261125_150000.json'
        report.write_text(json.dumps({'queued': [{'id': self.a}], 'finished_at': '2026-11-25T07:00:00Z'}), encoding='utf-8')
        # A collector's interim report must not replace the completed refresh batch.
        (self.root/'collection_report.json').write_text(json.dumps({'queued': [{'id': self.b}]}), encoding='utf-8')
        soup = BeautifulSoup(self.request('GET', '/?view=new')[2], 'html.parser')
        self.assertEqual([n.get_text() for n in soup.select('.row-main h3')], ['Older market interview'])
        self.assertIn('Guy Raz · 仅手动录入', soup.get_text())
        self.assertIn('更新订阅不会主动抓取', web.page(source='guy'))
        with patch.object(web, 'schedule', return_value=(True, 'started')):
            status, headers, _ = self.request('POST', '/refresh', {'csrf': web.SECRET})
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], '/?view=new')
        (self.root/'logs'/'source_check_20261125_160000.json').write_text(json.dumps({'queued': []}), encoding='utf-8')
        self.assertEqual(len(BeautifulSoup(web.page(view='new'), 'html.parser').select('.article-row')), 0)

    def test_filters_time_order_and_specific_log(self):
        from bs4 import BeautifulSoup
        html=web.page()
        titles=[n.get_text() for n in BeautifulSoup(html,'html.parser').select('.row-main h3')]
        self.assertEqual(titles,['Newer decision interview','Older market interview'])
        soup=BeautifulSoup(web.page(source='odd',q='market'),'html.parser')
        self.assertEqual([n.get_text() for n in soup.select('.row-main h3')],['Older market interview'])
        self.assertEqual(len(BeautifulSoup(web.page(view='review',source='odd'),'html.parser').select('.article-row')),0)
        self.assertIn('ONLY_A_LOG',self.request('GET','/logs?episode='+self.a)[2])
        self.assertNotIn('ONLY_B_LOG',web.page(selected=self.a,logscope='current'))
        self.assertEqual(self.request('GET','/original/'+self.a)[0],200)

    def test_delete_confirm_restore_and_auto_planning_exclusion(self):
        fields={'csrf':web.SECRET,'episode_id':self.a}
        self.assertEqual(self.request('GET','/delete/'+self.a)[0],200)
        self.assertEqual(len(web.episodes()),2)
        self.assertEqual(self.request('POST','/trash',fields)[0],400)
        fields['confirm']='trash'
        with patch.object(web,'schedule') as schedule:
            self.assertEqual(self.request('POST','/trash',fields)[0],303)
            self.assertEqual(self.request('POST','/full',fields)[0],409)
            schedule.assert_not_called()
        self.assertEqual([r['id'] for r in web.episodes()],[self.b])
        self.assertEqual([r['id'] for r in daily_plan.find_pending()],[self.b])
        self.assertTrue((self.root/'auto_inbox'/f'{self.a}.txt').exists())
        self.assertIn('Older market interview',web.page(view='trash'))
        # Re-reading persisted state behaves the same after restart.
        self.assertIn(self.a,web.read_json(web.STATE_FILE,{})['trashed'])
        self.assertEqual(self.request('POST','/restore',fields)[0],303)
        self.assertEqual(len(web.episodes()),2)
        self.assertEqual(len(daily_plan.find_pending()),2)

    def test_busy_csrf_and_external_redirect_rejected(self):
        fields={'csrf':'invalid','episode_id':self.a,'confirm':'trash'}
        self.assertEqual(self.request('POST','/trash',fields)[0],403)
        fields['csrf']=web.SECRET
        with patch.object(web,'ACTIVE',{'kind':'draft','episode_id':self.a}):
            self.assertEqual(self.request('POST','/trash',fields)[0],409)
        fields['return_to']='https://evil.example/'
        status,headers,_=self.request('POST','/trash',fields)
        self.assertEqual((status,headers['Location']),(303,'/'))

    def test_manual_source_assignment_and_escaped_search(self):
        iid=web.save_manual_transcript('Manual <script>title</script>','','Manual transcript content')
        status,_,_=self.request('POST','/setsource',{'csrf':web.SECRET,'episode_id':iid,'source_key':'big'})
        self.assertEqual(status,303)
        html=web.page(source='big',selected=iid,q='<script>')
        self.assertIn('Manual &lt;script&gt;title&lt;/script&gt;',html)
        self.assertNotIn('<script>',html)
        self.assertEqual(next(r for r in web.episodes() if r['id']==iid)['meta'].get('source_type'),'manual')

    def test_trashed_episode_cannot_be_processed_by_pipeline(self):
        web.save_state({'trashed':{self.a:{'at':'2026-11-25'}}})
        cfg={'max_items_per_run':1,'topic_first_enabled':True}
        (self.root/'config.json').write_text(json.dumps(cfg),encoding='utf-8')
        with patch.object(pipeline,'ROOT',self.root), patch.object(pipeline,'CONFIG',self.root/'config.json'), \
                patch.object(pipeline,'STATE',self.root/'processed.json'), patch.object(pipeline,'WORK',self.root/'work'), \
                patch.object(pipeline,'OUTPUT',self.root/'output'), patch.object(pipeline,'discover_auto',return_value=[{'id':self.a}]), \
                patch.object(sys,'argv',['pipeline.py','--auto-only','--episode-id',self.a,'--dry-run']):
            self.assertEqual(pipeline.main(),1)


if __name__=='__main__':
    unittest.main()
