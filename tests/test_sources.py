import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector


class TestSources(unittest.TestCase):
    def test_srt_preserves_repeated_speech_and_numbers(self):
        text = ('1\r\n00:00:01,000 --> 00:00:02,000\r\nSpeaker 1: Hello\r\n\r\n'
                '2\r\n00:00:02,000 --> 00:00:03,000\r\nSpeaker 1: Hello\r\n2026\r\n')
        self.assertEqual(collector.clean_srt(text), 'Speaker 1: Hello\nSpeaker 1: Hello\n2026')

    def test_srt_rejects_partial_or_empty_cues(self):
        for text in ('Not a subtitle', '1\n00:00:01,000 --> 00:00:02,000\n',
                     '1\n00:00:01,000 --> 00:00:02,000\nHello\n\nBroken cue'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                collector.clean_srt(text)

    def test_omny_plain_content_type_still_decodes_srt(self):
        entry = {'link': 'https://omny.fm/show',
                 'transcript_url': 'https://api.omny.fm/clip/transcript?format=SubRip&t=123'}
        source = {'allowed_hosts': ['omny.fm']}
        with patch.object(collector, 'retrieve_bounded', return_value=(
                b'1\n00:00:01,000 --> 00:00:02,000\nSpeaker 1: Complete words.\n', 'text/plain')):
            self.assertEqual(collector.fetch_transcript(entry, source), 'Speaker 1: Complete words.')

    def test_feed_declared_transcript_need_not_have_transcript_in_path(self):
        source = {'allowed_hosts': ['example.com']}
        self.assertEqual(collector.lex_transcript_link(
            {'transcript_url': 'https://example.com/episode123.srt'}, source),
            'https://example.com/episode123.srt')
        for url in ('https://example.com.evil.test/episode123.srt', 'file://example.com/a'):
            self.assertEqual(collector.lex_transcript_link({'transcript_url': url}, source), '')

    def test_podcastai_reads_published_metadata_without_executing_scripts(self):
        data = [{'handle': 1, 'title': 2, 'publishedAt': 3, 'transcriptURL': 4},
                'safe123', 'Test Episode', '2026-11-13T08:30:00.000Z', 'https://data-1.podcastai.com/test.json']
        raw = ('<script id="__NUXT_DATA__" type="application/json">' + json.dumps(data) + '</script>').encode()
        entries = collector.parse_podcastai_page(raw, {'feed_url': 'https://www.themebfabershow.com/'})
        self.assertEqual(entries[0]['link'], 'https://www.themebfabershow.com/episodes/safe123')
        self.assertEqual(entries[0]['published'].year, 2026)
        with self.assertRaises(ValueError):
            collector.parse_podcastai_page(b'<html>Login required</html>', {'feed_url': 'https://example.com'})

    def test_podcastai_uses_full_transcript_not_summary(self):
        data = {'summary': 'Misleading summary', 'results': {'channels': [
            {'alternatives': [{'transcript': 'The complete published words.', 'summary': 'Short summary'}]}]}}
        self.assertEqual(collector.clean_podcastai_transcript(json.dumps(data)), 'The complete published words.')
        data['results']['channels'] *= 2
        with self.assertRaises(ValueError):
            collector.clean_podcastai_transcript(json.dumps(data))


if __name__ == '__main__':
    unittest.main()
