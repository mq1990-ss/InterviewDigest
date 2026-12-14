"""Colossus's public preview must never be mistaken for the full transcript."""
import json
from pathlib import Path
import unittest

import collector


class TestColossusAuth(unittest.TestCase):
    def setUp(self):
        cfg = json.loads((Path(__file__).resolve().parents[1] / 'auto_sources.json').read_text(encoding='utf-8'))
        self.source = next(s for s in cfg['sources'] if s['name'].startswith('Invest Like'))

    def test_public_preview_with_current_gate_requires_login(self):
        html = ('<article><div class="transcript">' + 'Preview text. ' * 1000 + '</div>'
                '<div class="content-gate__notice"><div>Access the full transcript</div>'
                '<div><a href="#login-popup">Log In</a> or <a>register</a>'
                'to view episode transcripts.</div></div></article>')
        with self.assertRaises(PermissionError):
            collector.clean_page_html(html, self.source)

    def test_login_popup_alone_does_not_block_full_transcript(self):
        text = 'Patrick: A substantive question. Guest: A substantive answer. ' * 180
        html = '<article><div class="transcript">' + text + '</div></article><div id="login-popup">Log in to Colossus</div>'
        self.assertEqual(collector.clean_page_html(html, self.source), text.strip())

    def test_colossus_selector_does_not_change_other_sources(self):
        html = '<div class="content-gate__notice">Access the full transcript</div>'
        self.assertFalse(collector.has_login_wall(html, {'login_wall_markers': ['specific other site marker']}))
