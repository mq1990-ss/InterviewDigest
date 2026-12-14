"""Regression tests for Step 2: raised character limits, updated sources, and article quality gates."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector
import editorial_v52 as editorial

ROOT = Path(__file__).resolve().parents[1]


class TestStep2LimitsAndQuality(unittest.TestCase):
    def test_config_and_sources_support_long_transcripts(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(cfg.get("max_direct_chars", 0), 400000)

        src = json.loads((ROOT / "auto_sources.json").read_text(encoding="utf-8"))
        by_name = {s["name"]: s for s in src["sources"]}
        lex = by_name["Lex Fridman - Official Transcripts"]
        self.assertTrue(lex["enabled"])
        self.assertGreaterEqual(lex["max_chars"], 400000)

        ilb = by_name["Invest Like the Best - Patrick O'Shaughnessy"]
        self.assertTrue(ilb["enabled"])
        self.assertTrue(ilb.get("cookies_file"))
        self.assertTrue(ilb.get("fallback_feed_url"))

        # A 208,409-char Lex Fridman transcript (previously rejected) must now pass length validation
        long_text = ("Lex Fridman: Let us talk carefully about engineering and science. " * 3200)
        self.assertGreater(len(long_text), 200000)
        ok, reason = collector.looks_like_transcript(long_text, lex, "Lex Episode", "https://lexfridman.com/ep-transcript")
        self.assertTrue(ok, reason)

    def test_guard_article_rejects_bloated_editor_intro(self):
        body_para = "这是一个包含具体论据与反驳条件的长自然段，用于满足正文字数要求。" * 15
        bad_intro = "\n\n".join([
            "第一段编者按介绍背景。",
            "第二段继续展开正文内容。",
            "第三段因为漏写二级标题被吞进编者按。",
        ])
        article = (
            "# 测试标题\n\n## 编者按\n\n" + bad_intro +
            "\n\n## 第一节\n\n" + body_para +
            "\n\n## 第二节\n\n" + body_para +
            "\n\n> 观点摘录（编者意译）：关键结论。\n\n## 来源与说明\n\n来源说明。\n"
        )
        with self.assertRaises(ValueError) as ctx:
            editorial.guard_article({"wechat": article, "qc": ""}, {"min_article_chinese_chars": 300})
        self.assertIn("Editor intro malformed", str(ctx.exception))

    def test_normalize_full_takeaway_prefers_substantive_claim_paragraph(self):
        filler = "节目开场时两位主持人寒暄了近十分钟，聊到了纽约近期的天气、通勤状况以及上周刚结束的行业晚宴，随后才切入主题。"
        insight = "嘉宾指出，真正的核心矛盾在于财政资源有限，问题在于安全支出与福利支出都难以收缩，这意味着稳健货币最终会成为最先被牺牲的一环。"
        article = f"# 标题\n\n## 编者按\n\n简短导读。\n\n## 正文\n\n{filler}\n\n{insight}\n\n## 来源与说明\n\n来源。\n"
        parts = {"wechat": article, "qc": ""}
        editorial.normalize_full_takeaway(parts)
        self.assertIn("> 观点摘录（编者意译）：" + insight, parts["wechat"])
        self.assertNotIn("> 观点摘录（编者意译）：" + filler, parts["wechat"])


if __name__ == "__main__":
    unittest.main()
