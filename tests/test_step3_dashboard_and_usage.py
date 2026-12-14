"""Regression tests for Step 3: dashboard UX/409 fixes, editor_check route, inbox visibility, unhold, and LLM usage."""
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
import pipeline
import web_dashboard as web


class TestStep3DashboardAndUsage(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for name, rel in (('ROOT', '.'), ('STATE_FILE', 'dashboard_state.json')):
            self.stack.enter_context(patch.object(web, name, self.root / rel))
        self.stack.enter_context(patch.object(web, 'ACTIVE', {'kind': '', 'episode_id': ''}))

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
            data = urlencode(fields or {})
            conn.request(method, path, data, {'Content-Type': 'application/x-www-form-urlencoded'})
            resp = conn.getresponse()
            return resp.status, resp.read().decode('utf-8')

        return request

    def test_approve_and_retryplan_return_409_when_busy_and_unhold_works(self):
        iid = 'a' * 16
        (self.root / 'auto_inbox').mkdir()
        (self.root / 'auto_inbox' / f'{iid}.json').write_text(json.dumps({
            'id': iid, 'title': 'Busy Ep', 'source': 'Test', 'status': 'transcript_ready',
        }), encoding='utf-8')
        (self.root / 'auto_inbox' / f'{iid}.txt').write_text('hello world', encoding='utf-8')
        plan_dir = self.root / 'output' / '_topic_plans' / iid
        plan_dir.mkdir(parents=True)
        (plan_dir / 'topic_plan.json').write_text(json.dumps({
            'topics': [{'id': 't01', 'title': 'Topic One'}],
        }), encoding='utf-8')
        (self.root / 'processed.json').write_text(json.dumps({
            'done': {}, 'auto_failures_held': {iid: {'error': 'Timeout'}},
        }), encoding='utf-8')

        request = self._start_server()
        with patch.object(web, 'schedule', return_value=(False, 'Busy')):
            self.assertEqual(request('POST', '/approve', {'csrf': web.SECRET, 'episode_id': iid, 'topic_id': 't01'})[0], 409)
            self.assertEqual(request('POST', '/retryplan', {'csrf': web.SECRET, 'episode_id': iid})[0], 409)

        # Held notice appears on page and /unhold clears it
        status, html = request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('解除失败挂起', html)
        self.assertEqual(request('POST', '/unhold', {'csrf': web.SECRET, 'episode_id': iid})[0], 303)
        proc = json.loads((self.root / 'processed.json').read_text(encoding='utf-8'))
        self.assertNotIn(iid, proc.get('auto_failures_held', {}))

    def test_manual_paste_roundtrip_and_duplicate_without_model_call(self):
        request = self._start_server()
        text = ('Speaker 1: 原文内容 <script>not code</script> & context.\n' * 500).strip()
        fields = {'csrf': web.SECRET, 'title': 'Manual interview',
                  'source_url': 'https://example.com/episode', 'transcript': text}
        with patch.object(web, 'schedule') as schedule:
            self.assertEqual(request('POST', '/manual', fields)[0], 303)
            self.assertEqual(request('POST', '/manual', fields)[0], 303)
            schedule.assert_not_called()
        rows = web.episodes()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['status'], '待生成选题')
        with patch.object(pipeline, 'INBOX', self.root / 'inbox'):
            item, = pipeline.discover_manual()
        self.assertEqual(item['id'], rows[0]['id'])
        self.assertEqual(item['url'], fields['source_url'])
        self.assertTrue(Path(item['path']).read_text(encoding='utf-8').endswith(text + '\n'))

    def test_manual_invalid_form_preserves_text_and_csrf_blocks_write(self):
        request = self._start_server()
        fields = {'csrf': web.SECRET, 'title': 'Title', 'source_url': 'javascript:alert(1)',
                  'transcript': '</textarea><script>alert(1)</script>'}
        status, body = request('POST', '/manual', fields)
        self.assertEqual(status, 400)
        self.assertIn('&lt;/textarea&gt;&lt;script&gt;', body)
        self.assertFalse((self.root / 'inbox').exists())
        fields.update(csrf='wrong', source_url='')
        self.assertEqual(request('POST', '/manual', fields)[0], 403)
        self.assertFalse((self.root / 'inbox').exists())

    def test_manual_size_boundaries_and_no_auto_refresh(self):
        for title, url, text in [('', '', 'body'), ('a\nTITLE: b', '', 'body'),
                                 ('Title', '', '  '), ('Title', '', 'x' * 400001)]:
            with self.assertRaises(ValueError):
                web.save_manual_transcript(title, url, text)
        web.save_manual_transcript('Long transcript', '', '中' * 400000)
        request = self._start_server()
        with patch.object(web, 'ACTIVE', {'kind': 'draft', 'episode_id': ''}):
            status, body = request('GET', '/manual')
        self.assertEqual(status, 200)
        self.assertNotIn('http-equiv="refresh"', body)
        self.assertIn('name="transcript"', body)

    def test_check_route_multi_topic_links_and_manual_inbox(self):
        # Manual inbox file appears in dashboard
        inbox = self.root / 'inbox'
        inbox.mkdir()
        (inbox / 'my_manual.txt').write_text('TITLE: Manual Interview\nSOURCE_URL: https://example.com/m\nHello transcript.\n', encoding='utf-8')
        rows = web.episodes()
        self.assertEqual(len(rows), 1)
        iid = rows[0]['id']
        self.assertEqual(rows[0]['meta']['title'], 'Manual Interview')

        # Create two topic drafts t01 and t02 with editor_check.md and llm_usage
        for tid in ('t01', 't02'):
            d = self.root / 'output' / '2026-11-23' / iid / tid
            d.mkdir(parents=True)
            (d / 'wechat.html').write_text(f'<html><body>Draft {tid}</body></html>', encoding='utf-8')
            (d / 'editor_check.md').write_text(f'## 编辑复核 {tid}\n- 核对专名\n', encoding='utf-8')
            (d / 'source.json').write_text(json.dumps({'llm_usage': {'input_tokens': 10000, 'output_tokens': 2000, 'cost_usd': 0.002}}), encoding='utf-8')

        request = self._start_server()
        status, html = request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(f'/draft/{iid}/t01', html)
        self.assertIn(f'/draft/{iid}/t02', html)
        self.assertIn(f'/check/{iid}/t01', html)
        self.assertIn(f'/check/{iid}/t02', html)

        chk_status, chk_body = request('GET', f'/check/{iid}/t01')
        self.assertEqual(chk_status, 200)
        self.assertIn('编辑复核 t01', chk_body)

    def test_opencode_run_records_token_usage(self):
        pipeline.reset_usage_log()
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / 'in.txt'
            sample.write_text('content', encoding='utf-8')
            events = [
                json.dumps({'type': 'text', 'part': {'text': 'hello'}}),
                json.dumps({'type': 'step_finish', 'part': {'tokens': {'input': 12345, 'output': 2345}, 'cost': 0.0024}}),
            ]
            cp = subprocess.CompletedProcess([], 0, stdout='\n'.join(events) + '\n', stderr='')
            with patch.object(pipeline, 'opencode_executable', return_value='opencode'), \
                    patch.object(pipeline.subprocess, 'run', return_value=cp):
                out = pipeline.opencode_run(sample, 'prompt', 'openai/gpt-6-luna', 'test')
        self.assertEqual(out, 'hello')
        summary = pipeline.pop_usage_summary()
        self.assertEqual(summary['input_tokens'], 12345)
        self.assertEqual(summary['output_tokens'], 2345)
        self.assertAlmostEqual(summary['cost_usd'], 0.0024, places=5)


if __name__ == '__main__':
    unittest.main()
