"""A blocked YouTube exit must not cause repeated requests through the same exit."""
import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import collector
import storage


class IpBlocked(Exception):
    pass


class TestYouTubeCooldown(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / 'state.json'
        patcher = patch.object(collector, 'STATE', self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_ip_block_stops_fallback_and_next_caption_request(self):
        with patch.object(collector, '_fetch_youtube_via_api', side_effect=IpBlocked('blocked')) as api, \
                patch.object(collector, '_fetch_youtube_via_ytdlp') as fallback:
            for video in ('CXUGcp2PmnU', 'nS3sR1Wn2VU'):
                with self.assertRaisesRegex(RuntimeError, 'cooldown'):
                    collector.fetch_youtube_transcript(video, proxy_url='http://127.0.0.1:7899')
            self.assertEqual(api.call_count, 1)
            fallback.assert_not_called()

    def test_ytdlp_429_also_starts_cooldown(self):
        with patch.object(collector, '_fetch_youtube_via_api', side_effect=OSError('connection failed')) as api, \
                patch.object(collector, '_fetch_youtube_via_ytdlp', side_effect=RuntimeError('HTTP Error 429: Too Many Requests')) as fallback:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, 'cooldown'):
                    collector.fetch_youtube_transcript('CXUGcp2PmnU')
            self.assertEqual(api.call_count, 1)
            self.assertEqual(fallback.call_count, 1)

    def test_expired_cooldown_allows_a_new_attempt(self):
        # Set up an actual block, then move its deadline into the past.
        with patch.object(collector, '_fetch_youtube_via_api', side_effect=IpBlocked('blocked')), \
                patch.object(collector, '_fetch_youtube_via_ytdlp'):
            with self.assertRaises(RuntimeError):
                collector.fetch_youtube_transcript('CXUGcp2PmnU')
        state = storage.read_json(self.state)
        for record in state['youtube_cooldowns'].values():
            record['retry_after'] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)).isoformat()
        storage.atomic_write_json(self.state, state)
        with patch.object(collector, '_fetch_youtube_via_api', return_value='Full transcript') as api:
            self.assertEqual(collector.fetch_youtube_transcript('CXUGcp2PmnU'), 'Full transcript')
            api.assert_called_once()
