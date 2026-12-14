"""Regressions reproduced with real v5.5 collection and model output."""
import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch

import collector
import editorial_v52
import pipeline
import storage


class TestAcceptanceRegressions(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows launcher regression')
    def test_native_launcher_preserves_multiline_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            probe = Path(td)/'argv.py'
            probe.write_text('import sys,json; print(json.dumps(sys.argv[1:]))', encoding='utf-8')
            wrapper = Path(td)/'argv.cmd'
            wrapper.write_text(f'@echo off\n"{sys.executable}" "{probe}" %*\n')
            prompt = 'FIRST\nSECOND <<<WECHAT_MD>>>\nLAST'
            batch = subprocess.run([str(wrapper), prompt], capture_output=True, text=True, check=True)
            native = subprocess.run([sys.executable, str(probe), prompt], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(batch.stdout), ['FIRST'])
            self.assertEqual(json.loads(native.stdout), [prompt])
            binary = Path(td)/'node_modules'/'@opencode'/'cli'/'bin'/'opencode.exe'
            binary.parent.mkdir(parents=True)
            binary.touch()
            with patch.object(pipeline.shutil, 'which', side_effect=lambda name: str(wrapper) if name == 'opencode.cmd' else None):
                self.assertEqual(pipeline.opencode_executable(), str(binary))

    def test_batch_launcher_cannot_silently_truncate_prompt(self):
        with patch.object(pipeline, 'opencode_executable', return_value='opencode.cmd'):
            with self.assertRaisesRegex(RuntimeError, 'truncate'):
                pipeline.opencode_run(Path('unused.txt'), 'FIRST\nLAST', 'unused', 'probe')

    def test_processes_do_not_lose_locked_updates(self):
        code = ('import storage,sys; from pathlib import Path; p=Path(sys.argv[1]); '
                '[storage.update_json(p, lambda d: {"count":d.get("count",0)+1}) for _ in range(20)]')
        with tempfile.TemporaryDirectory() as td:
            target = Path(td)/'state.json'
            children = [subprocess.Popen([sys.executable, '-B', '-c', code, str(target)],
                                         cwd=pipeline.ROOT) for _ in range(3)]
            self.assertEqual([p.wait(timeout=30) for p in children], [0, 0, 0])
            self.assertEqual(storage.read_json(target)['count'], 60)

    def test_youtube_rolling_captions_remove_timestamps_and_metadata(self):
        raw = ('WEBVTT\nKind: captions\nLanguage: en\n\n'
               '00:00:00.000 --> 00:00:01.000\nHello<00:00:00.500> world\n\n'
               '00:00:01.000 --> 00:00:02.000\nHello world\nNext sentence\n')
        self.assertEqual(pipeline.clean_vtt(raw), 'Hello world\nNext sentence')

    def test_english_checklist_is_separated_from_article(self):
        body = '# 标题\n\n## 编者按\n\n' + '这是需要保留的正文。' * 60
        raw = body + '\n\n**EDITOR_CHECK_MD**\n\n- 请核对预算传闻，不能当成已确认数字。\n'
        parts = pipeline.parse_outputs(raw)
        self.assertNotIn('EDITOR_CHECK_MD', parts['wechat'])
        self.assertNotIn('请核对预算', parts['wechat'])
        self.assertIn('请核对预算', parts['qc'])
        self.assertNotIn('自动补充待办', parts['qc'])

    def test_guard_rejects_internal_english_marker(self):
        body = ('# 标题\n\n## 编者按\n\n简短导读。\n\n## 第一节\n\n'
                + '这是正文中的具体论据。' * 100 + '\n\n## 第二节\n\n正文。\n\n'
                '> 观点摘录（编者意译）：核心观点。\n\n## 来源与说明\n\n来源。\n\n'
                '**EDITOR_CHECK_MD**\n\n- 核对数字。')
        with self.assertRaisesRegex(ValueError, 'checklist'):
            editorial_v52.guard_article({'wechat': body}, {'min_article_chinese_chars': 300})

    def test_short_preview_requests_fallback_and_is_not_ready(self):
        now = dt.datetime.now(dt.timezone.utc)
        entry = {'title': 'Interview', 'link': 'https://example.com/episode',
                 'published': now, 'transcript_url': ''}
        source = {'feed_url': 'https://example.com/feed', 'allowed_hosts': ['example.com'],
                  'min_chars': 7500, 'min_english_words': 100}
        report = {'queued': [], 'skipped': [], 'errors': []}
        detail = {'queued': 0}
        with tempfile.TemporaryDirectory() as td, \
                patch.object(collector, 'STAGED', Path(td)), \
                patch.object(collector, 'retrieve_bounded', return_value=(b'', 'application/xml')), \
                patch.object(pipeline, 'parse_rss_entries', return_value=[entry]), \
                patch.object(collector, 'fetch_transcript', return_value='Preview only. ' * 100):
            created, fallback = collector._collect_from_source(
                source, name='Fixture', cutoff=now-dt.timedelta(days=14), proxy_url='',
                dry_run=False, new_limit=1, created=0, seen={}, report=report,
                detail=detail, acquisition_mode='cookie_web')
        self.assertEqual(created, 0)
        self.assertTrue(fallback)
        self.assertNotEqual(detail['status'], 'ready')


if __name__ == '__main__':
    unittest.main()
