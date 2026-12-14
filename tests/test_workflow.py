"""Offline workflow regression tests. All network and model calls are mocked."""
import contextlib
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector
import daily_plan
import pipeline
import web_dashboard as web


class TestWorkflow(unittest.TestCase):
    def test_source_anchors_join_same_speaker_cues_only(self):
        from editorial_v52 import normalize_for_match
        text = 'Speaker 2: The price tag\nSpeaker 2: provided predictability.\nSpeaker 1: A different point.'
        normalized = normalize_for_match(text)
        self.assertIn('the price tag provided predictability.', normalized)
        self.assertNotIn('provided predictability. a different point.', normalized)
        self.assertEqual(normalize_for_match('Simple\n  original text'), 'simple original text')
        self.assertNotIn('first second', normalize_for_match('Speaker 1: first\nNarrator: pause\nSpeaker 1: second'))

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        paths = {
            pipeline: {'ROOT': '.', 'CONFIG': 'config.json', 'STATE': 'processed.json',
                       'AUTO_INBOX': 'auto_inbox', 'INBOX': 'inbox', 'OUTPUT': 'output', 'WORK': 'work'},
            collector: {'ROOT': '.', 'SETTINGS': 'auto_sources.json', 'STAGED': 'auto_inbox',
                        'REPORT': 'collection_report.json', 'STATE': 'collection_state.json'},
            daily_plan: {'ROOT': '.', 'STATE_PATH': 'dashboard_state.json', 'LOGS': 'logs'},
            web: {'ROOT': '.', 'STATE_FILE': 'dashboard_state.json'},
        }
        for module, attrs in paths.items():
            for name, relative in attrs.items():
                self.stack.enter_context(patch.object(module, name, self.root / relative))
        self.stack.enter_context(patch.object(web, 'ACTIVE', {'kind': '', 'episode_id': ''}))
        self.model = self.stack.enter_context(patch.object(pipeline, 'opencode_run', side_effect=self.answer))
        self.stack.enter_context(patch.object(pipeline, 'retrieve', side_effect=AssertionError('Unexpected network')))
        self.stack.enter_context(patch.object(collector, 'retrieve_bounded', return_value=(self.feed(), 'application/xml')))
        self.stack.enter_context(patch.object(collector, 'fetch_transcript', return_value=self.transcript()))
        self.write('config.json', {'model': 'mock/offline', 'topic_first_enabled': True,
                                  'min_source_chars': 1200, 'max_items_per_run': 2})
        self.write('auto_sources.json', {'lookback_days': 14, 'max_new_per_run': 1,
                   'sources': [{'name': 'Fixture', 'enabled': True,
                                'feed_url': 'https://example.com/feed', 'allowed_hosts': ['example.com'],
                                'min_chars': 1200, 'min_english_words': 100}]})

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding='utf-8')

    @staticmethod
    def transcript():
        return 'Host: We learn by testing our assumptions. Guest: Reliable systems report failures clearly. ' * 100

    @staticmethod
    def feed():
        date = dt.datetime.now(dt.timezone.utc).strftime('%a, %d %b %Y %H:%M:%S GMT')
        return (f'<rss><channel><item><guid>fixture</guid><title>Interview transcript</title>'
                f'<link>https://example.com/transcript</link><pubDate>{date}</pubDate>'
                '</item></channel></rss>').encode()

    @staticmethod
    def answer(path, prompt, model, tag):
        if tag == 'topic-plan':
            return json.dumps({'episode_kind': 'single_episode', 'recommended_ids': ['t01'], 'topics': [{
                'id': 't01', 'title': '如何构建能够恢复的可靠系统',
                'central_question': '怎样在错误发生之后可靠地恢复工作？',
                'editorial_angle': '从访谈中的测试与失败反馈讨论可靠性。',
                'anchor_phrases': ['We learn by testing our assumptions.', 'Reliable systems report failures clearly.'],
                'depth_score': 5, 'coherence_score': 5, 'confidence_score': 5}]})
        if tag not in ('write-t01', 'write-full'):
            raise AssertionError(f'Unexpected model operation: {tag}')
        paragraph = '可靠的系统需要保存证据，发现错误后应明确报告，并通过测试验证恢复结果。' * 16
        article = ('# 如何构建能够恢复的可靠系统\n\n## 编者按\n\n' + paragraph +
                   '\n\n## 为什么要验证假设\n\n' + paragraph +
                   '\n\n## 如何处理失败\n\n' + paragraph +
                   '\n\n> 观点摘录（编者意译）：错误应当能够观察和恢复。\n\n'
                   '## 来源与说明\n\n来源：https://example.com/transcript，本文为测试译介。')
        return ('<<<WECHAT_MD>>>\n' + article + '\n<<<END_WECHAT_MD>>>\n'
                '<<<EDITOR_CHECK_MD>>>\n请核对原文、人物姓名与全部引语，并确认相关内容的使用授权后再发布。\n<<<END_EDITOR_CHECK_MD>>>')

    def pipeline_main(self, args):
        with patch.object(sys, 'argv', ['pipeline.py', *args]):
            return pipeline.main()

    def step(self, args, log, **kwargs):
        if Path(args[1]).name == 'collector.py':
            return int(bool(collector.run()['errors']))
        self.assertIn('--plan-only', args)
        return self.pipeline_main(args[2:])

    def prepare(self):
        with patch.object(daily_plan, 'run_step', side_effect=self.step):
            self.assertEqual(daily_plan.main([]), 0)
        return next((self.root / 'auto_inbox').glob('*.json')).stem

    def test_python_child_encoding(self):
        result = subprocess.run([sys.executable, '-B', '-c', "print('中文正常')"],
                                env=daily_plan.make_env(), capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('中文正常', result.stdout.decode('utf-8'))

    def test_refresh_only_runs_source_collector_and_reports_failure(self):
        for rc in (0, 1):
            with patch.object(web.subprocess, 'run', return_value=subprocess.CompletedProcess([], rc)) as run:
                web.ACTIVE['kind'] = 'refresh'
                web.process_task('refresh')
                self.assertEqual(Path(run.call_args.args[0][1]).name, 'verify_sources.py')
            self.assertEqual(web.get_state()['last_task']['exit_code'], rc)
            self.assertEqual(web.ACTIVE['kind'], '')
        self.model.assert_not_called()

    def test_cards_have_valid_common_structure(self):
        from bs4 import BeautifulSoup
        iid = self.prepare()
        for generated in (False, True):
            with patch.object(web, 'latest_draft', return_value=self.root / 't01' / 'wechat.html' if generated else None):
                soup = BeautifulSoup(web.page(tab='topics'), 'html.parser')
            card = soup.select_one('.episode')
            self.assertIsNotNone(card.select_one('.row-main h3'))
            self.assertIsNotNone(card.select_one('.badge'))
            self.assertFalse(soup.select('form form'))
            approve = soup.select_one('.article-detail form[action="/approve"]')
            self.assertIsNotNone(approve)
            self.assertEqual(approve.select_one('input[name="episode_id"]')['value'], iid)
            self.assertIsNotNone(approve.select_one('input[name="topic_id"][checked]'))
        with patch.object(web, 'episodes', return_value=[{'id': iid, 'meta': {}, 'plan': {},
                'action': {}, 'generated': False, 'status': '待生成选题', 'trashed': False}]):
            soup = BeautifulSoup(web.page(tab='topics'), 'html.parser')
        self.assertIsNotNone(soup.select_one('.episode .row-main'))
        self.assertIsNotNone(soup.select_one('.article-detail form[action="/retryplan"]'))

    def test_full_episode_without_plan_and_topic_drafts_are_independent(self):
        collector.run()
        iid = next((self.root / 'auto_inbox').glob('*.json')).stem
        args = ['--auto-only', '--episode-id', iid, '--full-episode']
        self.assertEqual(self.pipeline_main(args), 0)
        self.assertEqual(self.model.call_count, 1)
        full = web.latest_draft(iid, 'full')
        self.assertIsNotNone(full)
        before = full.read_bytes()
        self.assertFalse((self.root / 'output' / '_topic_plans').exists())
        self.assertNotIn(iid, pipeline.load_json(pipeline.STATE)['done'])
        self.assertEqual(self.pipeline_main(args), 0)
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.pipeline_main(['--auto-only', '--episode-id', iid, '--plan-only']), 0)
        self.assertEqual(self.pipeline_main(['--auto-only', '--episode-id', iid, '--topic-ids', 't01']), 0)
        self.assertEqual(full.read_bytes(), before)
        self.assertIsNotNone(web.latest_draft(iid, 't01'))

    def test_full_episode_failure_and_missing_approval(self):
        collector.run()
        iid = next((self.root / 'auto_inbox').glob('*.json')).stem
        with self.assertRaises(SystemExit):
            self.pipeline_main(['--auto-only', '--full-episode'])
        self.model.assert_not_called()
        self.model.return_value = 'invalid output'
        self.model.side_effect = None
        self.assertEqual(self.pipeline_main(['--auto-only', '--episode-id', iid, '--full-episode']), 1)
        self.assertIsNone(web.latest_draft(iid, 'full'))
        self.assertTrue(list((self.root / 'output' / '_needs_attention').glob('*')))

    def test_full_takeaway_formats_existing_words_and_is_idempotent(self):
        import editorial_v52 as editorial
        paragraph = '嘉宾认为，完整的论证需要保留上下文，并清楚说明判断依据与成立条件。' * 3
        parts = {'wechat': '# 标题\n\n## 编者按\n\n导读。\n\n## 正文\n\n' + paragraph + '\n\n## 来源与说明\n\n来源。\n', 'qc': ''}
        original = parts['wechat']
        editorial.normalize_full_takeaway(parts)
        self.assertIn('> 观点摘录（编者意译）：' + paragraph, parts['wechat'])
        self.assertEqual(parts['wechat'].replace('> 观点摘录（编者意译）：', ''), original)
        first = dict(parts)
        editorial.normalize_full_takeaway(parts)
        self.assertEqual(parts, first)
        invalid = {'wechat': '# 不完整\n\n短文本。', 'qc': ''}
        editorial.normalize_full_takeaway(invalid)
        with self.assertRaises(ValueError):
            editorial.guard_article(invalid, {})

    def test_workspace_pagination_sidebar_and_failure(self):
        from bs4 import BeautifulSoup
        rows = [{'id': f'{i:016x}', 'meta': {'title': f'Episode {i}'}, 'plan': {},
                 'action': {'action': 'failed', 'topic': 'full'} if i == 0 else {},
                 'generated': False, 'trashed': False,
                 'status': '生成失败' if i == 0 else '待生成选题'} for i in range(41)]
        with patch.object(web, 'episodes', return_value=rows):
            soup = BeautifulSoup(web.page(), 'html.parser')
            self.assertEqual(len(soup.select('.article-column .episode')), 20)
            self.assertIsNotNone(soup.select('.task-sidebar .log'))
            failed = BeautifulSoup(web.page('failed'), 'html.parser')
            self.assertIn('最近一次生成失败', failed.get_text())
            last = BeautifulSoup(web.page('all', 3), 'html.parser')
            self.assertEqual(len(last.select('.episode')), 1)
            self.assertIn('Episode 0', last.get_text())
            self.assertEqual(len(failed.select('.episode')), 1)

    def test_full_preview_is_visible_on_card_and_sidebar(self):
        from bs4 import BeautifulSoup
        collector.run()
        iid = next((self.root / 'auto_inbox').glob('*.json')).stem
        self.assertEqual(self.pipeline_main(['--auto-only', '--episode-id', iid, '--full-episode']), 0)
        self.write('dashboard_state.json', {'last_task': {'kind': 'draft', 'exit_code': 0,
                   'episode_id': iid, 'topic_id': 'full'}})
        soup = BeautifulSoup(web.page('review'), 'html.parser')
        self.assertIsNotNone(soup.select_one('.article-detail').find('a', href=f'/draft/{iid}/full'))
        self.assertIsNotNone(soup.select_one('.task-sidebar .log'))

    def test_idle_page_preserves_selection_and_formats_times(self):
        from bs4 import BeautifulSoup
        self.assertEqual(web.display_time('2026-11-20T09:00:00+00:00'), '2026-11-20 17:00')
        self.assertEqual(web.display_time('invalid'), '尚无记录')
        soup = BeautifulSoup(web.page(), 'html.parser')
        self.assertIsNone(soup.find('meta', attrs={'http-equiv': 'refresh'}))
        web.ACTIVE['kind'] = 'refresh'
        soup = BeautifulSoup(web.page(), 'html.parser')
        self.assertIsNotNone(soup.find('meta', attrs={'http-equiv': 'refresh'}))
        self.assertTrue(all(b.has_attr('disabled') for b in soup.select('button[type=submit]')))

    def test_source_errors_are_summarized_with_folded_evidence(self):
        from bs4 import BeautifulSoup
        self.write('collection_report.json', {'source_results': [{'name': 'Fixture', 'status': 'error',
                   'error': 'SSLError: secret-free diagnostic'}], 'skipped': []})
        soup = BeautifulSoup(web.source_status_html(), 'html.parser')
        self.assertIn('安全连接失败', soup.get_text())
        detail = soup.select_one('details.technical')
        self.assertFalse(detail.has_attr('open'))
        self.assertIn('SSLError', detail.get_text())
        detail.decompose()
        self.assertNotIn('SSLError', soup.get_text())

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell only')
    def test_powershell_wrapper_preserves_exit_code_and_plan_only_arguments(self):
        source = Path(__file__).resolve().parents[1] / 'run_daily.ps1'
        shutil.copy2(source, self.root / source.name)
        script = self.root / 'daily_plan.py'
        script.write_text('import sys\nprint(sys.argv[1:])\nraise SystemExit(0)\n', encoding='utf-8')
        command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                   '-File', str(self.root / source.name)]
        result = subprocess.run(command, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = next((self.root / 'logs').glob('daily_*.log'))
        self.assertIn("['--max-plans', '2']", log.read_text(encoding='utf-8-sig'))
        script.write_text('import sys\nprint(sys.argv[1:])\nraise SystemExit(7)\n', encoding='utf-8')
        result = subprocess.run(command + ['-CollectOnly'], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertTrue(any("['--collect-only']" in p.read_text(encoding='utf-8-sig')
                            for p in (self.root / 'logs').glob('daily_*.log')))

    def test_collection_failure_is_nonzero(self):
        with patch.object(daily_plan, 'run_step', return_value=1):
            self.assertEqual(daily_plan.main([]), 1)
        self.model.assert_not_called()

    def test_collect_only_never_calls_model(self):
        with patch.object(daily_plan, 'run_step', side_effect=self.step):
            self.assertEqual(daily_plan.main(['--collect-only']), 0)
        self.model.assert_not_called()

    def test_missing_transcript_is_visible_and_never_staged(self):
        cfg = collector.base.load_json(collector.SETTINGS)
        cfg['sources'][0]['require_transcript_url'] = True
        self.write('auto_sources.json', cfg)
        result = collector.run()
        self.assertEqual(result['source_results'][0]['status'], 'no_public_transcript')
        self.assertEqual(result['source_results'][0]['recent_entries'], 1)
        self.assertEqual(result['queued_count'], 0)
        self.assertEqual(result['skipped'][0]['reason'], 'no public full transcript link in feed')
        self.model.assert_not_called()

    def test_source_status_shows_missing_text_and_escapes_errors(self):
        self.write('collection_report.json', {'source_results': [
            {'name': 'Fixture', 'status': 'no_public_transcript', 'recent_entries': 2,
             'transcript_candidates': 0, 'queued': 0, 'error': '<script>bad</script>'}], 'skipped': []})
        html = web.source_status_html()
        self.assertIn('未取得通过校验的全文', html)
        self.assertIn('近期节目 2', html)
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_dashboard_rejects_second_listener(self):
        with web.LocalServer(('127.0.0.1', 0), web.Handler) as first:
            with self.assertRaises(OSError):
                web.LocalServer(first.server_address, web.Handler)

    def test_transcript_download_error_is_not_reported_as_success(self):
        with patch.object(collector, 'fetch_transcript', side_effect=OSError('Connection failed')):
            result = collector.run()
        self.assertEqual(result['error_count'], 1)
        self.assertEqual(result['source_results'][0]['status'], 'error')
        self.assertEqual(result['queued_count'], 0)
        self.model.assert_not_called()

    def test_plan_failure_held_until_explicit_retry(self):
        self.model.side_effect = RuntimeError('Simulated model unavailable')
        with patch.object(daily_plan, 'run_step', side_effect=self.step):
            self.assertEqual(daily_plan.main([]), 1)
            self.assertEqual(daily_plan.main([]), 0)
        self.assertEqual(self.model.call_count, 1)
        self.assertTrue(daily_plan.read_json(daily_plan.STATE_PATH, {})['plan_failures'])

    def test_zero_plan_limit(self):
        with patch.object(daily_plan, 'run_step', side_effect=self.step):
            self.assertEqual(daily_plan.main(['--max-plans', '0']), 0)
        self.model.assert_not_called()

    def test_web_plan_failure_is_held_and_success_clears_it(self):
        iid = self.prepare()
        with patch.object(web.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)):
            web.process_task('plan', iid)
        self.assertIn(iid, web.get_state()['plan_failures'])
        with patch.object(web.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            web.process_task('plan', iid)
        self.assertNotIn(iid, web.get_state()['plan_failures'])

    def test_failed_draft_is_not_success_when_old_draft_exists(self):
        iid = self.prepare()
        with patch.object(web.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)), \
                patch.object(web, 'latest_draft', return_value=self.root / 'old.html'):
            web.process_task('draft', iid, 't01')
        self.assertEqual(web.get_state()['actions'][iid]['action'], 'failed')

    def test_invalid_plan_limit(self):
        with self.assertRaises(SystemExit) as error:
            daily_plan.main(['--max-plans', '-1'])
        self.assertEqual(error.exception.code, 2)
        self.model.assert_not_called()

    def test_legacy_auto_entry_cannot_draft(self):
        self.prepare()
        self.model.reset_mock()
        self.assertEqual(self.pipeline_main(['--auto-only']), 1)
        self.model.assert_not_called()
        self.assertFalse(list((self.root / 'output').rglob('wechat.html')))

    def test_collect_plan_http_approval_draft_preview_and_dedup(self):
        iid = self.prepare()
        self.assertEqual(self.model.call_count, 1)
        self.assertFalse(list((self.root / 'output').rglob('wechat.html')))
        with patch.object(daily_plan, 'run_step', side_effect=self.step):
            self.assertEqual(daily_plan.main([]), 0)
        self.assertEqual(self.model.call_count, 1)

        def run_child(args, **kwargs):
            return subprocess.CompletedProcess(args, self.pipeline_main(args[2:]))

        def schedule(kind, episode='', topic=''):
            web.process_task(kind, episode, topic)
            return True, 'Started'

        server = web.LocalServer(('127.0.0.1', 0), web.Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        with patch.object(web, 'PORT', port), patch.object(web, 'schedule', side_effect=schedule), \
                patch.object(web.subprocess, 'run', side_effect=run_child):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            self.addCleanup(conn.close)

            def request(method, path, fields=None):
                data = urlencode(fields or {})
                conn.request(method, path, data, {'Content-Type': 'application/x-www-form-urlencoded'})
                response = conn.getresponse()
                return response.status, response.read().decode('utf-8')

            self.assertEqual(request('GET', '/')[0], 200)
            self.assertEqual(request('POST', '/reject', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
            self.assertIn(iid, web.get_state()['rejected'])
            self.assertEqual(request('POST', '/unreject', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
            self.assertNotIn(iid, web.get_state()['rejected'])
            self.assertEqual(request('POST', '/retryplan', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
            self.assertEqual(self.model.call_count, 1)
            with patch.object(web, 'schedule', return_value=(True, 'Started')) as full:
                self.assertEqual(request('POST', '/full', {'csrf': 'invalid', 'episode_id': iid})[0], 403)
                full.assert_not_called()
                self.assertEqual(request('POST', '/full', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
                full.assert_called_once_with('draft', iid, 'full')
                full.return_value = (False, 'Busy')
                self.assertEqual(request('POST', '/full', {'csrf': web.SECRET, 'episode_id': iid})[0], 409)
            with patch.object(web, 'schedule', return_value=(True, 'Started')) as refresh:
                self.assertEqual(request('POST', '/refresh', {'csrf': 'invalid'})[0], 403)
                refresh.assert_not_called()
                self.assertEqual(request('POST', '/refresh', {'csrf': web.SECRET})[0], 303)
                refresh.assert_called_once_with('refresh')
                refresh.return_value = (False, 'Busy')
                self.assertEqual(request('POST', '/refresh', {'csrf': web.SECRET})[0], 409)
            self.assertEqual(self.model.call_count, 1)
            fields = {'episode_id': iid, 'topic_id': 't01', 'csrf': 'invalid'}
            self.assertEqual(request('POST', '/approve', fields)[0], 403)
            self.assertEqual(self.model.call_count, 1)
            fields.update(csrf=web.SECRET, topic_id='t99')
            self.assertEqual(request('POST', '/approve', fields)[0], 400)
            self.assertEqual(self.model.call_count, 1)
            fields['topic_id'] = 't01'
            self.assertEqual(request('POST', '/approve', fields)[0], 303)
            self.assertEqual(self.model.call_count, 2)
            self.assertEqual(request('POST', '/full', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
            self.assertEqual(self.model.call_count, 3)
            status, full_html = request('GET', f'/draft/{iid}/full')
            self.assertEqual(status, 200)
            self.assertIn('border-left:5px solid #D84B38', full_html)
            self.assertEqual(request('POST', '/full', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
            self.assertEqual(self.model.call_count, 3)
            status, html = request('GET', f'/draft/{iid}/t01')
            self.assertEqual(status, 200)
            self.assertIn('border-left:5px solid #D84B38', html)
            self.assertNotIn('EDITOR_CHECK_MD', html)
            self.assertEqual(request('POST', '/approve', fields)[0], 303)
            self.assertEqual(self.model.call_count, 3)
        draft = web.latest_draft(iid, 't01').parent
        self.assertTrue((draft / 'editor_check.md').exists())
        self.assertEqual(json.loads((draft / 'source.json').read_text(encoding='utf-8'))['status'],
                         'requires_human_review_not_published')
        self.assertFalse(list(self.root.rglob('x_thread.md')))


if __name__ == '__main__':
    unittest.main()
