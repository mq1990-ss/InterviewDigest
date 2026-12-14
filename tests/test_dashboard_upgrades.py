"""Regression tests for upgraded v5.5 reading dashboard features and bug fixes."""
import contextlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import daily_plan
import dashboard_ui
import editorial_v52
import pipeline
import web_dashboard as web


class TestDashboardUpgrades(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for module, field, value in [
            (web, 'ROOT', self.root),
            (web, 'STATE_FILE', self.root / 'dashboard_state.json'),
            (daily_plan, 'ROOT', self.root),
            (daily_plan, 'STATE_PATH', self.root / 'dashboard_state.json'),
            (web, 'ACTIVE', {'kind': '', 'episode_id': '', 'topic_id': '', 'started_at': ''}),
            (web, 'TASK_QUEUE', []),
            (web, 'ACTIVE_PROC', None),
            (web, 'CANCEL_REQUESTED', False),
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

        def request(method, path, fields=None, headers=None):
            hdrs = {'Content-Type': 'application/x-www-form-urlencoded'}
            if headers:
                hdrs.update(headers)
            body = urlencode(fields or {}) if method == 'POST' else None
            conn.request(method, path, body, hdrs)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read().decode('utf-8')

        return request

    def _make_auto_episode(self, iid='a' * 16, source='Odd Lots - Official Transcripts',
                           title='Market Episode', published='2026-11-26T08:00:00Z', with_draft=False):
        inbox = self.root / 'auto_inbox'
        inbox.mkdir(exist_ok=True)
        (inbox / f'{iid}.json').write_text(json.dumps({
            'id': iid, 'source': source, 'title': title, 'published': published, 'status': 'transcript_ready',
        }), encoding='utf-8')
        (inbox / f'{iid}.txt').write_text('Host: We discuss supply chains and cold start problems.\n' * 30, encoding='utf-8')
        if with_draft:
            d = self.root / 'output' / '2026-11-26' / iid / 'full'
            d.mkdir(parents=True, exist_ok=True)
            (d / 'wechat.html').write_text(
                '<!doctype html><html><body><article style="max-width:690px;"><h1>中文标题</h1><p>正文内容。</p><script>bad()</script></article></body></html>',
                encoding='utf-8',
            )
            (d / 'wechat.md').write_text('# 中文标题\n\n正文内容。\n', encoding='utf-8')
            (d / 'editor_check.md').write_text('## 编辑复核\n- 核对 “cold start problems” 上下文。\n', encoding='utf-8')
            (d / 'source.json').write_text(json.dumps({
                'generated_at': '2026-11-26T10:00:00+00:00',
                'llm_usage': {'input_tokens': 12000, 'output_tokens': 2500, 'cost_usd': 0.003},
            }), encoding='utf-8')
        return iid

    def test_reject_drafted_episode_and_archive_lifecycle(self):
        iid = self._make_auto_episode(with_draft=True)
        request = self._start_server()

        # Rejecting an already-drafted episode must move its status to 已跳过
        st, _, _ = request('POST', '/reject', {'csrf': web.SECRET, 'episode_id': iid})
        self.assertEqual(st, 303)
        self.assertEqual(web.episodes()[0]['status'], '已跳过')

        # Unreject restores it back to 草稿待审核
        self.assertEqual(request('POST', '/unreject', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
        self.assertEqual(web.episodes()[0]['status'], '草稿待审核')

        # Archiving sets status 已归档, view=archived filters it, daily_plan skips it
        self.assertEqual(request('POST', '/archive', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
        self.assertEqual(web.episodes()[0]['status'], '已归档')
        self.assertEqual(daily_plan.find_pending(), [])
        _, _, archived_html = request('GET', '/?view=archived')
        self.assertIn('Market Episode', archived_html)

        # Unarchiving returns it to 草稿待审核
        self.assertEqual(request('POST', '/unarchive', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
        self.assertEqual(web.episodes()[0]['status'], '草稿待审核')

    def test_manual_duplicates_collapsed_preferring_drafted_entry(self):
        inbox = self.root / 'inbox'
        inbox.mkdir()
        body = 'TITLE: Duplicate Talk\n\nSpeaker 1: Identical transcript body.\n' * 10
        (inbox / 'copy_a.txt').write_text(body, encoding='utf-8')
        (inbox / 'copy_b.txt').write_text(body, encoding='utf-8')
        raw_entries = web.discover_manual_entries(dedupe=False)
        self.assertEqual(len(raw_entries), 2)
        target_id = next(iid for iid, meta in raw_entries if meta['_filename'] == 'copy_b.txt')
        d = self.root / 'output' / '2026-11-26' / target_id / 'full'
        d.mkdir(parents=True)
        (d / 'wechat.html').write_text('<article>Draft</article>', encoding='utf-8')

        rows = web.episodes()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], target_id)
        self.assertEqual(rows[0]['meta'].get('duplicate_files'), ['copy_a.txt'])
        # find_episode_source still resolves non-canonical duplicate IDs
        other_id = next(iid for iid, meta in raw_entries if meta['_filename'] == 'copy_a.txt')
        self.assertEqual(web.find_episode_source(other_id), 'manual')

    def test_sidebar_active_exclusivity_static_assets_and_manual_style(self):
        from bs4 import BeautifulSoup
        self._make_auto_episode()
        request = self._start_server()

        st, _, html_new = request('GET', '/?view=new')
        self.assertEqual(st, 200)
        soup = BeautifulSoup(html_new, 'html.parser')
        active_feeds = [a.get_text(strip=True) for a in soup.select('.feed.active')]
        self.assertTrue(any('本次新入库' in t for t in active_feeds))
        self.assertFalse(any('全部订阅' in t for t in active_feeds))

        st_css, hdr_css, css_body = request('GET', '/static/dashboard.css')
        self.assertEqual(st_css, 200)
        self.assertIn('text/css', hdr_css['Content-Type'])
        self.assertIn('.preview-shell', css_body)

        st_js, hdr_js, js_body = request('GET', '/static/dashboard.js')
        self.assertEqual(st_js, 200)
        self.assertIn('javascript', hdr_js['Content-Type'])
        self.assertIn('initPreviewAndReader', js_body)

        st_m, _, manual_html = request('GET', '/manual')
        self.assertEqual(st_m, 200)
        self.assertIn('/static/dashboard.css', manual_html)
        self.assertIn('manual-textarea', manual_html)

    def test_granular_lock_queue_cancel_and_health(self):
        iid_a = self._make_auto_episode('a' * 16, title='Episode A')
        iid_b = self._make_auto_episode('b' * 16, title='Episode B')
        request = self._start_server()

        with patch.object(web, 'ACTIVE', {'kind': 'draft', 'episode_id': iid_a, 'topic_id': 'full', 'started_at': '2026-11-27T15:00:00+08:00'}):
            st_h, _, health_raw = request('GET', '/health')
            self.assertEqual(st_h, 200)
            self.assertTrue(json.loads(health_raw)['busy'])

            # Triage on episode B succeeds while episode A is running
            self.assertEqual(request('POST', '/trash', {'csrf': web.SECRET, 'episode_id': iid_b, 'confirm': 'trash'})[0], 303)
            # Triage on episode A itself is blocked with 409; HTML Accept gets friendly error page
            st_a, _, err_html = request('POST', '/trash', {'csrf': web.SECRET, 'episode_id': iid_a, 'confirm': 'trash'},
                                        headers={'Accept': 'text/html'})
            self.assertEqual(st_a, 409)
            self.assertIn('返回工作台', err_html)

            # Queueing episode B (restore first) works while busy
            request('POST', '/restore', {'csrf': web.SECRET, 'episode_id': iid_b})
            st_q, _, _ = request('POST', '/full', {'csrf': web.SECRET, 'episode_id': iid_b, 'queue': '1'})
            self.assertEqual(st_q, 303)
            self.assertEqual(len(web.TASK_QUEUE), 1)
            self.assertEqual(web.TASK_QUEUE[0]['episode_id'], iid_b)

            # Remove queued task via /cancel queue_index=0
            self.assertEqual(request('POST', '/cancel', {'csrf': web.SECRET, 'queue_index': '0'})[0], 303)
            self.assertEqual(len(web.TASK_QUEUE), 0)

        # Verify /api/status JSON shape
        st_api, _, api_raw = request('GET', f'/api/status?episode={iid_a}')
        self.assertEqual(st_api, 200)
        api_data = json.loads(api_raw)
        self.assertIn('busy', api_data)
        self.assertIn('log', api_data)

    def test_preview_markdown_and_formatted_readers_with_xss_sanitization(self):
        iid = self._make_auto_episode(with_draft=True)
        request = self._start_server()

        st_p, _, preview_html = request('GET', f'/preview/{iid}/full')
        self.assertEqual(st_p, 200)
        self.assertIn('复制公众号富文本', preview_html)
        self.assertIn('cold start problems', preview_html)
        self.assertNotIn('<script>bad()</script>', preview_html)

        st_md, hdr_md, md_body = request('GET', f'/markdown/{iid}/full')
        self.assertEqual(st_md, 200)
        self.assertIn('text/markdown', hdr_md['Content-Type'])
        self.assertIn('# 中文标题', md_body)

        self.assertEqual(request('GET', f'/view/check/{iid}/full')[0], 200)
        self.assertEqual(request('GET', f'/view/original/{iid}')[0], 200)

    def test_force_flag_passes_to_pipeline_and_bypasses_editorial_cache(self):
        iid = self._make_auto_episode(with_draft=True)
        with patch.object(web, 'schedule', return_value=(True, 'Started')) as sched:
            request = self._start_server()
            self.assertEqual(request('POST', '/full', {'csrf': web.SECRET, 'episode_id': iid, 'force': '1'})[0], 303)
            sched.assert_called_once_with('draft', iid, 'full', force=True)

        # Verify editorial_v52 respects cfg['_force'] when regenerating full draft
        with patch.object(editorial_v52.base, 'OUTPUT', self.root / 'output'), \
                patch.object(editorial_v52.base, 'WORK', self.root / 'work'), \
                patch.object(editorial_v52, '_load_complete', return_value='Host: Full English transcript text ' * 40), \
                patch.object(editorial_v52.base, 'opencode_run', return_value=(
                    '<<<WECHAT_MD>>>\n# 新标题\n\n## 编者按\n\n导读。\n\n## 第一节\n\n' + '内容论据。' * 120 +
                    '\n\n## 第二节\n\n' + '更多论据。' * 120 + '\n\n> 观点摘录（编者意译）：关键结论。\n\n## 来源与说明\n\n来源。\n<<<END_WECHAT_MD>>>\n'
                    '<<<EDITOR_CHECK_MD>>>\n- 核对。\n<<<END_EDITOR_CHECK_MD>>>'
                )) as mock_llm:
            item = {'id': iid, 'title': 'Market Episode', 'name': 'Odd Lots', 'url': 'https://example.com', 'published': '2026-11-26'}
            editorial_v52.process_full_episode(item, {'model': 'mock', '_force': False, 'min_article_chinese_chars': 100})
            mock_llm.assert_not_called()
            editorial_v52.process_full_episode(item, {'model': 'mock', '_force': True, 'min_article_chinese_chars': 100})
            mock_llm.assert_called_once()

    def test_dynamic_sources_health_dots_and_usage_stats(self):
        self._make_auto_episode(with_draft=True)
        (self.root / 'auto_sources.json').write_text(json.dumps({
            'sources': [
                {'name': 'Odd Lots - Official Transcripts', 'enabled': True},
                {'name': 'Dwarkesh Patel Podcast', 'enabled': True},
            ]
        }), encoding='utf-8')
        (self.root / 'collection_report.json').write_text(json.dumps({
            'source_results': [
                {'name': 'Odd Lots - Official Transcripts', 'status': 'error', 'error': '503 Service Unavailable'},
            ],
            'skipped': [],
        }), encoding='utf-8')
        html = web.page()
        self.assertIn('Dwarkesh Patel Podcast', html)
        self.assertIn('health-dot error', html)
        self.assertIn('1 项异常', html)
        self.assertIn('本月产出', html)
        self.assertIn('12,000', html)


if __name__ == '__main__':
    unittest.main()
