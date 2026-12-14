"""TIP source selection and transcript-specific authentication regressions."""
import json
from pathlib import Path
import unittest

import collector


class TestTipSource(unittest.TestCase):
    def setUp(self):
        cfg = json.loads((Path(__file__).resolve().parents[1] / 'auto_sources.json').read_text(encoding='utf-8'))
        self.source = next(s for s in cfg['sources'] if s['name'].startswith('The Investor'))

    def test_feed_is_episode_category_not_sitewide_updates(self):
        self.assertEqual(self.source['feed_url'], 'https://www.theinvestorspodcast.com/category/episodes/feed/')

    def test_css_rule_does_not_mean_login_is_required(self):
        body = '[00:10:00] Host: This is the actual interview transcript. ' * 200
        html = ('<style>.restrict_transcript { color:red; }</style><article><div class="fusion-text">'
                + body + '<div class="expand-content">Final interview paragraph.</div></div>'
                '<p>' + 'Unrelated promotions. ' * 1000 + '</p></article>')
        text = collector.clean_page_html(html, self.source)
        self.assertIn('Final interview paragraph.', text)
        self.assertNotIn('Unrelated promotions.', text)

    def test_actual_login_gate_is_rejected(self):
        with self.assertRaises(PermissionError):
            collector.clean_page_html('<div class="restrict_transcript">Log in to view the transcript.</div>', self.source)
