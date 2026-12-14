"""Regression tests for source issue listing, self-diagnosis, targeted retry, and TIP manual-only config."""
import contextlib
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector
import verify_sources
import web_dashboard as web


class TestSourceDiagnostics(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for module, field, value in [
            (web, 'ROOT', self.root),
            (web, 'STATE_FILE', self.root / 'dashboard_state.json'),
            (web, 'ACTIVE', {'kind': '', 'episode_id': '', 'topic_id': '', 'started_at': ''}),
            (web, 'TASK_QUEUE', []),
            (collector, 'ROOT', self.root),
            (collector, 'SETTINGS', self.root / 'auto_sources.json'),
            (collector, 'STAGED', self.root / 'auto_inbox'),
            (collector, 'REPORT', self.root / 'collection_report.json'),
            (collector, 'STATE', self.root / 'collection_state.json'),
        ]:
            self.stack.enter_context(patch.object(module, field, value))
        web.invalidate_caches()
        self.addCleanup(web.invalidate_caches)

    def _start_server(self):
        server = web.LocalServer(('127.0.0.1', 0), web.Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        self.stack.enter_context(patch.object(web, 'PORT', port))
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        self.addCleanup(conn.close)

        def request(method, path, fields=None):
            body = urlencode(fields or {}) if method == 'POST' else None
            conn.request(method, path, body, {'Content-Type': 'application/x-www-form-urlencoded'})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read().decode('utf-8')

        return request

    def test_real_auto_sources_disables_tip_while_preserving_selectors(self):
        real_cfg = json.loads((Path(__file__).resolve().parents[1] / 'auto_sources.json').read_text(encoding='utf-8'))
        tip = next(s for s in real_cfg['sources'] if s['name'] == "The Investor's Podcast")
        self.assertFalse(tip['enabled'])
        self.assertIn('feed_url', tip)
        self.assertIn('.restrict_transcript', tip['login_wall_selectors'])

    def test_classify_source_error_categories(self):
        cases = [
            ("ProxyError('Unable to connect to proxy', [WinError 10061])", 'proxy_down', '代理未启动'),
            ("ConnectionAbortedError(10053, 'Connection aborted')", 'proxy_abort', '代理连接中断'),
            ('PermissionError: Login required or cookies expired', 'auth_cookie', 'Cookie 缺失或过期'),
            ('IpBlocked: YouTube is blocking requests (HTTP 429)', 'youtube_block', 'YouTube 限流'),
            ('503 Server Error: Service Unavailable', 'upstream_5xx', '源站临时故障'),
            ('SSLError: HTTPSConnectionPool', 'ssl_tls', '安全连接失败'),
            ('Read timed out', 'timeout', '请求超时'),
            ('no public full transcript link in feed', 'no_transcript', '无可用全文'),
        ]
        for raw, expected_code, expected_label in cases:
            res = web.classify_source_error(raw)
            self.assertEqual(res['code'], expected_code, raw)
            self.assertEqual(res['label'], expected_label, raw)

    def test_verify_sources_preflight_failure_preserves_previous_report(self):
        (self.root / 'auto_sources.json').write_text(json.dumps({
            'proxy_url': 'http://127.0.0.1:7899',
            'sources': [{'name': 'Source A', 'enabled': True}],
        }), encoding='utf-8')
        (self.root / 'collection_report.json').write_text(json.dumps({
            'source_results': [{'name': 'Source A', 'status': 'ready', 'queued': 0}],
            'errors': [],
        }), encoding='utf-8')
        with patch.object(verify_sources, 'check_proxy_tcp', return_value=(False, '本地代理 127.0.0.1:7899 未启动或无法连接')), \
                patch.object(collector, 'run') as run_mock:
            rc = verify_sources.main([])
        self.assertEqual(rc, 2)
        run_mock.assert_not_called()
        saved = json.loads((self.root / 'collection_report.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['source_results'][0]['name'], 'Source A')
        self.assertIn('preflight_error', saved)

    def test_verify_sources_only_failed_and_sources_merge_report(self):
        (self.root / 'auto_sources.json').write_text(json.dumps({
            'proxy_url': '',
            'sources': [
                {'name': 'Source A', 'enabled': True},
                {'name': 'Source B', 'enabled': True},
            ],
        }), encoding='utf-8')
        (self.root / 'collection_report.json').write_text(json.dumps({
            'preflight_error': {'message': 'old'},
            'source_results': [
                {'name': 'Source A', 'status': 'ready', 'recent_entries': 2, 'transcript_candidates': 2, 'queued': 0},
                {'name': 'Source B', 'status': 'error', 'recent_entries': 0, 'transcript_candidates': 0, 'queued': 0, 'error': 'Source B: 503'},
            ],
            'skipped': [{'source': 'Source A', 'reason': 'already queued'}, {'source': 'Source B', 'reason': 'old'}],
            'errors': ['Source B: 503'],
        }), encoding='utf-8')

        def fake_run(*, source_filter=''):
            self.assertEqual(source_filter, 'Source B')
            return {
                'queued': [{'source': 'Source B', 'id': 'b' * 16, 'title': 'Ep B'}],
                'skipped': [],
                'errors': [],
                'sources_checked': ['Source B'],
                'source_results': [{'name': 'Source B', 'status': 'ready', 'recent_entries': 1, 'transcript_candidates': 1, 'queued': 1}],
            }

        with patch.object(collector, 'run', side_effect=fake_run):
            rc = verify_sources.main(['--only-failed', '--skip-preflight'])
        self.assertEqual(rc, 0)
        merged = json.loads((self.root / 'collection_report.json').read_text(encoding='utf-8'))
        self.assertNotIn('preflight_error', merged)
        self.assertEqual(merged['error_count'], 0)
        self.assertEqual(len(merged['source_results']), 2)
        self.assertEqual(merged['source_results'][1]['status'], 'ready')
        self.assertEqual(len(list((self.root / 'logs').glob('source_check_*.json'))), 1)

    def test_retry_sources_and_diagnose_endpoints_and_ui_banner(self):
        from bs4 import BeautifulSoup
        (self.root / 'secrets').mkdir()
        future_exp = int(time.time()) + 86400
        (self.root / 'secrets' / 'colossus_cookies.txt').write_text(
            f'# Netscape HTTP Cookie File\n#HttpOnly_.colossus.com\tTRUE\t/\tTRUE\t{future_exp}\tsid\tvalue\n', encoding='utf-8',
        )
        (self.root / 'auto_sources.json').write_text(json.dumps({
            'proxy_url': 'http://127.0.0.1:7899',
            'sources': [
                {'name': 'Tim Ferriss - Official Transcripts', 'enabled': True, 'feed_url': 'https://tim.blog/feed/'},
                {'name': "Invest Like the Best - Patrick O'Shaughnessy", 'enabled': True,
                 'feed_url': 'https://feeds.megaphone.fm/CLS2859450455', 'cookies_file': 'secrets/colossus_cookies.txt'},
                {'name': "The Investor's Podcast", 'enabled': False, 'feed_url': 'https://www.theinvestorspodcast.com/category/episodes/feed/'},
            ],
        }), encoding='utf-8')
        (self.root / 'logs').mkdir()
        for idx in (1, 2):
            (self.root / 'logs' / f'source_check_20261130_0{idx}0000.json').write_text(json.dumps({
                'finished_at': f'2026-11-30T0{idx}:00:00+00:00',
                'source_results': [
                    {'name': 'Tim Ferriss - Official Transcripts', 'status': 'error', 'error': 'ProxyError: 10061'},
                    {'name': "Invest Like the Best - Patrick O'Shaughnessy", 'status': 'ready'},
                ],
            }), encoding='utf-8')
        (self.root / 'collection_report.json').write_text(json.dumps({
            'finished_at': '2026-11-30T02:00:00+00:00',
            'source_results': [
                {'name': 'Tim Ferriss - Official Transcripts', 'status': 'error',
                 'error': 'ProxyError: WinError 10061 Unable to connect to proxy'},
                {'name': "Invest Like the Best - Patrick O'Shaughnessy", 'status': 'ready', 'queued': 0},
            ],
            'skipped': [],
        }), encoding='utf-8')

        html = web.page()
        soup = BeautifulSoup(html, 'html.parser')
        banner = soup.select_one('.issue-banner')
        self.assertIsNotNone(banner)
        self.assertIn('1 项订阅源报错', banner.get_text())
        panel = soup.select_one('#source-issues-panel')
        self.assertIn('代理未启动', panel.get_text())
        self.assertIn('连续失败 2 次', panel.get_text())
        self.assertIn('单独重试', panel.get_text())
        # Disabled TIP appears under 手动录入 group
        self.assertIn('TIP · 仅手动录入', soup.select_one('.feed-sidebar').get_text())

        request = self._start_server()
        with patch.object(web, 'schedule', return_value=(True, 'Started')) as sched:
            st, _, _ = request('POST', '/retry-sources', {'csrf': web.SECRET, 'mode': 'failed'})
            self.assertEqual(st, 303)
            sched.assert_called_once_with('retry_sources', '', '__failed__')

            sched.reset_mock()
            st2, _, _ = request('POST', '/retry-sources', {'csrf': web.SECRET, 'source_name': 'Tim Ferriss - Official Transcripts'})
            self.assertEqual(st2, 303)
            sched.assert_called_once_with('retry_sources', '', 'Tim Ferriss - Official Transcripts')

        self.assertEqual(request('POST', '/retry-sources', {'csrf': web.SECRET, 'source_name': 'Unknown'})[0], 400)
        self.assertEqual(request('POST', '/api/diagnose', {'csrf': 'bad'})[0], 403)

        fake_conn = MagicMock()
        fake_conn.__enter__.return_value = fake_conn
        fake_resp = MagicMock(status_code=200)
        with patch.object(web.socket, 'create_connection', return_value=fake_conn), \
                patch.object(web.requests, 'get', return_value=fake_resp):
            st_d, _, body_d = request('POST', '/api/diagnose', {'csrf': web.SECRET})
        self.assertEqual(st_d, 200)
        diag = json.loads(body_d)
        self.assertTrue(diag['proxy']['http_ok'])
        self.assertEqual(diag['cookies'][0]['status'], 'ok')
        self.assertEqual(len(diag['sources']), 2)
        self.assertTrue(all(s['ok'] for s in diag['sources']))


if __name__ == '__main__':
    unittest.main()
