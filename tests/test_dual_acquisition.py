"""Regression tests for dual-mode acquisition: cookies.txt auth, YouTube Atom + captions, and automatic fallback."""
import contextlib
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector


class TestDualAcquisition(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for name, rel in (
            ('ROOT', '.'),
            ('SETTINGS', 'auto_sources.json'),
            ('STAGED', 'auto_inbox'),
            ('REPORT', 'collection_report.json'),
            ('STATE', 'collection_state.json'),
        ):
            self.stack.enter_context(patch.object(collector, name, self.root / rel))
        self.stack.enter_context(patch.object(collector.base, 'CONFIG', self.root / 'config.json'))
        (self.root / 'config.json').write_text(json.dumps({'max_direct_chars': 400000}), encoding='utf-8')

    @staticmethod
    def _yt_atom(video_id='abc123XYZ00', title='Full Interview Episode'):
        pub = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
            f'<entry><yt:videoId>{video_id}</yt:videoId><title>{title}</title>'
            f'<link rel="alternate" href="https://www.youtube.com/watch?v={video_id}"/>'
            f'<published>{pub}</published></entry></feed>'
        ).encode('utf-8')

    def test_cookie_path_traversal_is_blocked(self):
        with self.assertRaises(ValueError):
            collector.load_cookie_jar('../outside.txt')
        self.assertIsNone(collector.load_cookie_jar('secrets/missing.txt'))

    def test_youtube_handle_resolution_and_atom_parsing(self):
        fake_html = b'<html><head><link rel="alternate" type="application/rss+xml" href="https://www.youtube.com/feeds/videos.xml?channel_id=UC1234567890123456789012"></head></html>'
        with patch.object(collector, 'retrieve_bounded', return_value=(fake_html, 'text/html')):
            resolved = collector.resolve_youtube_feed_url('https://www.youtube.com/@ILTB_Podcast')
        self.assertEqual(resolved, 'https://www.youtube.com/feeds/videos.xml?channel_id=UC1234567890123456789012')

        entries = collector.parse_youtube_atom(self._yt_atom())
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['video_id'], 'abc123XYZ00')
        self.assertEqual(entries[0]['link'], 'https://www.youtube.com/watch?v=abc123XYZ00')

    def test_login_wall_triggers_automatic_youtube_fallback(self):
        pub = dt.datetime.now(dt.timezone.utc).strftime('%a, %d %b %Y %H:%M:%S GMT')
        rss = (
            '<rss><channel><item><guid>ep1</guid><title>Legend Interview</title>'
            f'<link>https://www.theinvestorspodcast.com/episodes/ep1/</link><pubDate>{pub}</pubDate>'
            '</item></channel></rss>'
        ).encode('utf-8')
        login_html = b'<html><body><div class="restrict_transcript">The full transcript is only available to logged-in users.</div></body></html>'
        yt_atom = self._yt_atom(video_id='tip98765432', title='Legend Interview Full')
        long_caption = ('We study billionaires and long-term compounding businesses in depth. ' * 200)

        cfg = {
            'lookback_days': 14,
            'max_new_per_run': 1,
            'sources': [{
                'name': "The Investor's Podcast",
                'enabled': True,
                'feed_url': 'https://www.theinvestorspodcast.com/feed/',
                'allowed_hosts': ['www.theinvestorspodcast.com', 'www.youtube.com'],
                'min_chars': 1200,
                'min_english_words': 100,
                'cookies_file': 'secrets/tip_cookies.txt',
                'login_wall_markers': ['only available to logged-in users'],
                'fallback_feed_url': 'https://www.youtube.com/feeds/videos.xml?channel_id=UC1234567890123456789012',
                'fallback_feed_format': 'youtube',
            }],
        }
        (self.root / 'auto_sources.json').write_text(json.dumps(cfg), encoding='utf-8')

        def fake_retrieve(url, accept, **kwargs):
            if 'theinvestorspodcast.com/feed' in url:
                return rss, 'application/xml'
            if 'theinvestorspodcast.com/episodes' in url:
                return login_html, 'text/html'
            if 'youtube.com/feeds/videos.xml' in url:
                return yt_atom, 'application/xml'
            raise AssertionError(f'Unexpected URL: {url}')

        with patch.object(collector, 'retrieve_bounded', side_effect=fake_retrieve), \
                patch.object(collector, 'fetch_youtube_transcript', return_value=long_caption):
            report = collector.run()

        self.assertEqual(report['queued_count'], 1)
        self.assertEqual(report['error_count'], 0)
        self.assertTrue(report['source_results'][0]['fallback_used'])
        self.assertEqual(report['queued'][0]['mode'], 'fallback_youtube')

    def test_youtube_caption_falls_back_from_api_to_ytdlp(self):
        with patch.object(collector, '_fetch_youtube_via_api', side_effect=ImportError('no api')), \
                patch.object(collector, '_fetch_youtube_via_ytdlp', return_value='Fallback caption text.'):
            text = collector.fetch_youtube_transcript('abc123XYZ00')
        self.assertEqual(text, 'Fallback caption text.')

    def test_auto_sources_config_all_nine_enabled_and_valid(self):
        real_cfg = json.loads((Path(__file__).resolve().parents[1] / 'auto_sources.json').read_text(encoding='utf-8'))
        self.assertEqual(len(real_cfg['sources']), 9)
        self.assertTrue(all(s['enabled'] for s in real_cfg['sources']))


if __name__ == '__main__':
    unittest.main()
