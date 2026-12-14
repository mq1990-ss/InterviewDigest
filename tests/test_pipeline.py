import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline

class TestPipeline(unittest.TestCase):
    def test_parse_output(self):
        text = ''.join(f'{start}\nExample content that is over thirty characters long\n{end}\n'
                       for start, end in pipeline.MARKERS.values())
        sections = pipeline.parse_outputs(text)
        self.assertEqual(set(sections), {'wechat', 'qc'})

    def test_podcast_transcript_url(self):
        rss = b'''<rss xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel><item><guid>abc</guid><title>Test</title><podcast:transcript url="https://example.com/ep.vtt" type="text/vtt"/></item></channel></rss>'''
        self.assertEqual(pipeline.podcast_transcript_urls(rss)['abc'], 'https://example.com/ep.vtt')

    def test_split_chunks_no_loss(self):
        src = 'A' * 700 + '\n\n' + 'B' * 1100 + '\n\n' + 'C' * 950
        chunks = pipeline.split_chunks(src, 1000, 8)
        self.assertEqual(''.join(chunks).replace('\n', ''), src.replace('\n', ''))
        self.assertTrue(all(len(c) <= 1000 for c in chunks))

    def test_rss_items_and_dates(self):
        rss = b'''<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item><guid>xx1</guid><title>Podcast Transcript</title><link>https://example.com/1</link><pubDate>Thu, 12 Nov 2026 06:00:00 GMT</pubDate><content:encoded><![CDATA[<p>Real transcript</p>]]></content:encoded></item></channel></rss>'''
        entries = pipeline.parse_rss_entries(rss)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['key'], 'xx1')
        self.assertEqual(entries[0]['body_html'], '<p>Real transcript</p>')
        self.assertEqual(entries[0]['published'].year, 2026)

    def test_mocked_generation_writes_only_wechat_and_check(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'sample.txt'
            source.write_text('TITLE: Test Interview\nSOURCE_URL: https://example.com/interview\n' + ('An interview remark. ' * 200), encoding='utf-8')
            item = {'id': 'safeid', 'type': 'manual', 'title': 'Test Interview', 'url': 'https://example.com/interview', 'name': 'manual_inbox', 'published': '', 'path': str(source)}
            answer = ''.join(start + '\n' + ('A detailed well structured summary. ' * 10) + '\n' + end + '\n' for start, end in pipeline.MARKERS.values())
            config = {'min_source_chars': 1200, 'chunk_chars': 24000, 'max_chunks': 8, 'model': 'opencode/deepseek-v4.1-flash-free'}
            (root / 'work').mkdir()
            with patch.object(pipeline, 'WORK', root / 'work'), patch.object(pipeline, 'OUTPUT', root / 'output'), patch.object(pipeline, 'opencode_run', return_value=answer):
                dest = pipeline.process_one(item, config)
                self.assertTrue((dest / 'wechat.md').exists())
                self.assertTrue((dest / 'wechat.html').exists())
                self.assertFalse((dest / 'x_thread.md').exists())
                self.assertTrue((dest / 'editor_check.md').exists())

    def test_wechat_html_layout_and_safety(self):
        article = ("# 测试标题\n\n## 编者按\n\n本文是试排版，不代表任何真实采访。\n\n"
                   "## 问题一：观点从何而来？\n\n**首先明确依据。** 这是一段正文。\n\n"
                   "> **观点摘录（编者意译）**：这里是明确标注的编辑性概述。\n\n"
                   "<script>alert('not allowed')</script>\n\n"
                   "## 来源与说明\n\n来源：https://example.com/abc\n")
        html = pipeline.render_wechat_html(article, {'name': 'Test Program', 'published': '2026-11-12'})
        self.assertIn('border-left:5px solid #D84B38', html)
        self.assertIn('background:#F4F1EC', html)
        self.assertIn('2026-11-12', html)
        self.assertNotIn('<script>', html)
        self.assertIn('编者按', html)
        self.assertIn('观点摘录（编者意译）', html)

    def test_v6_html_cards_qa_and_normalize_compatibility(self):
        article = (
            "# 陈默谈工程可靠性：冗余为什么不是安全感？\n\n"
            "## 受访者介绍\n\n"
            "陈默是分布式系统架构师，长期负责交易级底层排障。\n\n"
            "在算力集群频繁扩缩容的背景下，他的实战视角颇具参考价值。\n\n"
            "## 核心精炼\n\n"
            "本场对谈聚焦自动化容灾的边界与失败成本。\n\n"
            "- **冗余不等于高可用**：状态同步复杂度会放大局部抖动。\n"
            "- **可观测性先于自动切流**：没有清晰审计链条，自愈脚本更容易雪崩。\n\n"
            "## 议题一：为什么自动容灾会放大事故？\n\n"
            "**主持人**：为什么多活架构有时还是会一起挂掉？\n\n"
            "**陈默**：因为真实故障往往伴随丢包和信号失真，探针自己也会误判。\n\n"
            "> 真正拖垮系统的，往往是信息残缺时同时自作聪明的自愈脚本。\n\n"
            "## 来源与说明\n\n"
            "节目：示例播客\n\n"
            "来源链接：https://example.com/ep\n"
        )
        normalized, internal = pipeline.normalize_article_structure(article)
        self.assertEqual(internal, '')
        self.assertIn('## 受访者介绍', normalized)
        self.assertNotIn('## 编者按', normalized)

        html = pipeline.render_wechat_html(article, {'name': 'Tech Show', 'published': '2026-12-10'})
        self.assertIn('data-card="profile"', html)
        self.assertIn('data-card="summary"', html)
        self.assertIn('data-card="source"', html)
        self.assertIn('data-role="dialogue-divider"', html)
        self.assertIn('完整对话实录', html)
        self.assertIn('data-qa="question"', html)
        self.assertIn('data-qa="answer"', html)

    def test_wechat_style_guide_loaded(self):
        prompt = pipeline.final_prompt()
        self.assertIn('受访者介绍', prompt)
        self.assertIn('核心精炼', prompt)
        self.assertNotIn('<<<X_THREAD_MD>>>', prompt)
        self.assertIn('<<<WECHAT_MD>>>', prompt)
        self.assertIn('<<<EDITOR_CHECK_MD>>>', prompt)

    def test_vtt_cleaning(self):
        src = 'WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello\n\n00:00:03.000 --> 00:00:04.000\nHello\nWorld\n'
        self.assertEqual(pipeline.clean_vtt(src), 'Hello\nWorld')

if __name__ == '__main__':
    unittest.main()

