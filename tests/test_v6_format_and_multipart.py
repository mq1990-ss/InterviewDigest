"""Unit tests for V6 interview digest format, multipart dialogue generation, and image compatibility."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import editorial_v52 as editorial
import image_gen
import pipeline


def _make_v6_article(body_repeat: int = 12) -> str:
    para = "在真实业务里，高可用的关键不是单纯堆砌冗余，而是让错误能够在可控边界内暴露并恢复。" * body_repeat
    return (
        "# 陈默谈分布式系统：可靠性为什么不是买出来的？\n\n"
        "## 受访者介绍\n\n"
        "陈默是一家基础设施软件公司的首席架构师，曾主导多家大型交易平台的底层容灾建设。\n\n"
        "## 核心精炼\n\n"
        "本场访谈聚焦大规模系统失效与恢复。\n\n"
        "- **冗余不等于高可用**：盲目增加节点会抬高状态同步复杂度。\n"
        "- **可观测性先于自动切流**：恢复机制必须先可验证再自动化。\n\n"
        "## 议题一：自动容灾何时反而放大故障？\n\n"
        "**主持人**：多活架构下为什么还是会出现全站级雪崩？\n\n"
        f"**陈默**：{para}\n\n"
        "> 真正拖垮系统的，往往是信息残缺时同时触发的自愈脚本。\n\n"
        "## 议题二：如何评估基础设施的真实 ROI？\n\n"
        "**主持人**：技术团队最应该紧盯哪项核心指标？\n\n"
        f"**陈默**：{para}\n\n"
        "## 结语\n\n"
        "容灾不是一次性采购，而是持续演练与边界管理。\n\n"
        "## 来源与说明\n\n"
        "节目：示例科技播客\n\n"
        "原标题：Why Redundancy Fails\n\n"
        "来源链接：https://example.com/ep\n\n"
        "说明：根据公开英文访谈编译整理，部分背景信息与译法请以原始节目为准。\n"
    )


class TestV6FormatAndMultipart(unittest.TestCase):
    def test_guard_article_accepts_v6_and_rejects_malformed_sections(self):
        v6 = _make_v6_article()
        editorial.guard_article({"wechat": v6, "qc": ""}, {"min_article_chinese_chars": 300})

        missing_summary = v6.replace("## 核心精炼\n\n", "")
        with self.assertRaisesRegex(ValueError, "Summary|核心精炼"):
            editorial.guard_article({"wechat": missing_summary, "qc": ""}, {"min_article_chinese_chars": 300})

        bloated_profile = v6.replace(
            "陈默是一家基础设施软件公司的首席架构师，曾主导多家大型交易平台的底层容灾建设。",
            "第一段。\n\n第二段。\n\n第三段。\n\n第四段导致超限。",
        )
        with self.assertRaisesRegex(ValueError, "Profile section malformed"):
            editorial.guard_article({"wechat": bloated_profile, "qc": ""}, {"min_article_chinese_chars": 300})

        leaked = v6 + "\n**EDITOR_CHECK_MD**\n- 核对日期。"
        with self.assertRaisesRegex(ValueError, "checklist"):
            editorial.guard_article({"wechat": leaked, "qc": ""}, {"min_article_chinese_chars": 300})

    def test_split_dialogue_parts_preserves_all_paragraphs(self):
        paras = [f"Paragraph {i}: " + ("word " * 80) for i in range(1, 15)]
        src = "\n\n".join(paras)
        parts = editorial.split_dialogue_parts(src, part_chars=1500, max_parts=12)
        self.assertGreater(len(parts), 1)
        self.assertEqual("".join(parts).replace("\n", ""), src.replace("\n", ""))

    def test_single_pass_does_not_force_takeaway_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "work").mkdir()
            (root / "output").mkdir()
            article = _make_v6_article()
            mock_resp = (
                f"<<<WECHAT_MD>>>\n{article}\n<<<END_WECHAT_MD>>>\n"
                "<<<EDITOR_CHECK_MD>>>\n- 补充履历核对：无。\n<<<END_EDITOR_CHECK_MD>>>"
            )
            item = {
                "id": "1111222233334444",
                "name": "Test Show",
                "title": "Why Redundancy Fails",
                "url": "https://example.com/ep",
                "published": "2026-12-10",
            }
            with patch.object(editorial.base, "WORK", root / "work"), \
                    patch.object(editorial.base, "OUTPUT", root / "output"), \
                    patch.object(editorial, "_load_complete", return_value="Host: Hello.\n\nGuest: World. " * 200), \
                    patch.object(editorial.base, "opencode_run", return_value=mock_resp) as mock_llm:
                dest = editorial.process_full_episode(
                    item,
                    {"model": "mock", "full_single_pass_max_chars": 80000, "min_article_chinese_chars": 300},
                )
            mock_llm.assert_called_once()
            md_text = (dest / "wechat.md").read_text(encoding="utf-8")
            self.assertNotIn("观点摘录（编者意译）", md_text)
            meta = json.loads((dest / "source.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["source_processing_mode"], "full_episode_v6_single_pass")

    def test_multipart_full_episode_splits_assembles_and_merges_qc(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "work").mkdir()
            (root / "output").mkdir()
            long_paras = [f"Section {i}: Host asks a sharp question. Guest explains details. " * 12 for i in range(1, 11)]
            long_text = "\n\n".join(long_paras)
            self.assertGreater(len(long_text), 5000)

            front_resp = (
                "<<<WECHAT_MD>>>\n"
                "# 某某谈超级计算机：算力集群如何跨过效率门槛？\n\n"
                "## 受访者介绍\n\n"
                "某受访者是一家系统公司的创始人，长期负责超算网络架构设计。\n\n"
                "## 核心精炼\n\n"
                "本场对谈聚焦超大规模训练集群的通信瓶颈。\n\n"
                "- **网络瓶颈大于单卡算力**：调度效率决定了实际训练吞吐。\n"
                "- **功耗与散热决定选址上限**：能源配套周期远长于芯片迭代。\n\n"
                "## 结语\n\n"
                "集群效率的较量才刚刚开始。\n\n"
                "## 来源与说明\n\n"
                "节目：Test Pod\n\n原标题：Scaling Clusters\n\n来源链接：https://example.com/cluster\n\n"
                "说明：根据公开英文访谈编译整理，部分背景信息与译法请以原始节目为准。\n"
                "<<<END_WECHAT_MD>>>\n"
                "<<<EDITOR_CHECK_MD>>>\n## 编辑复核\n- 补充履历核对：请核对受访者公司名称与所在行业履历。\n<<<END_EDITOR_CHECK_MD>>>"
            )
            part1_resp = (
                "<<<DIALOGUE_MD>>>\n"
                "# 误输出的一级标题应被剥离\n\n"
                "## 议题一：通信墙是如何形成的？\n\n"
                "**主持人**：为什么卡数翻倍后，有效算力没有线性增长？\n\n"
                "**受访者**：" + ("核心原因在于同步通信开销和长尾掉卡带来的整体等待时间。" * 10) + "\n\n"
                "> 决定万卡集群上限的，往往是最慢的那一张卡。\n"
                "<<<END_DIALOGUE_MD>>>\n"
                "<<<EDITOR_CHECK_MD>>>\n- 第 1 段核查：核对同步延迟口径。\n<<<END_EDITOR_CHECK_MD>>>"
            )
            part2_resp = (
                "<<<DIALOGUE_MD>>>\n"
                "## 议题二：电力配套为什么比芯片更难搞定？\n\n"
                "**主持人**：现在新建数据中心最大的约束是什么？\n\n"
                "**受访者**：" + ("变压器交付周期和电网接入审批，往往比采购 GPU 还要多花两年。" * 10) + "\n"
                "<<<END_DIALOGUE_MD>>>\n"
                "<<<EDITOR_CHECK_MD>>>\n- 第 2 段核查：核对变压器周期表述。\n<<<END_EDITOR_CHECK_MD>>>"
            )

            seen_tags = []
            seen_payloads = []

            def fake_run(file_path, prompt, model, tag):
                seen_tags.append(tag)
                seen_payloads.append(Path(file_path).read_text(encoding="utf-8"))
                if tag == "write-full-front":
                    return front_resp
                if tag == "write-full-part-01":
                    return part1_resp
                if tag == "write-full-part-02":
                    return part2_resp
                raise AssertionError(f"Unexpected tag: {tag}")

            item = {
                "id": "aaaa1111bbbb2222",
                "name": "Test Pod",
                "title": "Scaling Clusters",
                "url": "https://example.com/cluster",
                "published": "2026-12-10",
            }
            with patch.object(editorial.base, "WORK", root / "work"), \
                    patch.object(editorial.base, "OUTPUT", root / "output"), \
                    patch.object(editorial, "_load_complete", return_value=long_text), \
                    patch.object(editorial.base, "opencode_run", side_effect=fake_run):
                dest = editorial.process_full_episode(
                    item,
                    {
                        "model": "mock",
                        "full_single_pass_max_chars": 2000,
                        "full_dialogue_part_chars": 4500,
                        "min_article_chinese_chars": 300,
                    },
                )

            self.assertEqual(seen_tags, ["write-full-front", "write-full-part-01", "write-full-part-02"])
            self.assertNotIn("上一段结尾上下文", seen_payloads[1])
            self.assertIn("上一段结尾上下文", seen_payloads[2])

            md_text = (dest / "wechat.md").read_text(encoding="utf-8")
            self.assertNotIn("误输出的一级标题应被剥离", md_text)
            self.assertLess(md_text.index("## 核心精炼"), md_text.index("## 议题一：通信墙是如何形成的？"))
            self.assertLess(md_text.index("## 议题一：通信墙是如何形成的？"), md_text.index("## 议题二：电力配套为什么比芯片更难搞定？"))
            self.assertLess(md_text.index("## 议题二：电力配套为什么比芯片更难搞定？"), md_text.index("## 结语"))

            qc_text = (dest / "editor_check.md").read_text(encoding="utf-8")
            self.assertIn("请核对受访者公司名称", qc_text)
            self.assertIn("核对同步延迟口径", qc_text)
            self.assertIn("核对变压器周期表述", qc_text)

            meta = json.loads((dest / "source.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["source_processing_mode"], "full_episode_v6_multipart")
            self.assertEqual(meta["dialogue_part_count"], 2)

    def test_image_headings_and_rendering_compatibility_for_v6(self):
        v6 = _make_v6_article(body_repeat=4)
        title, headings = image_gen.extract_article_headings(v6)
        self.assertIn("陈默谈分布式系统", title)
        self.assertEqual(
            headings,
            ["议题一：自动容灾何时反而放大故障？", "议题二：如何评估基础设施的真实 ROI？"],
        )
        html = pipeline.render_wechat_html(
            v6,
            {"name": "Test Pod", "published": "2026-12-10"},
            images=[
                {"id": "cover", "role": "cover", "file": "cover.jpg", "caption": "封面"},
                {"id": "inline_01", "role": "inline", "file": "inline_01.jpg", "after_heading": headings[0], "caption": "插图一"},
            ],
        )
        self.assertLess(html.index("images/cover.jpg"), html.index("受访者介绍"))
        self.assertLess(html.index("议题一：自动容灾何时反而放大故障？"), html.index("images/inline_01.jpg"))
        self.assertLess(html.index("images/inline_01.jpg"), html.index("议题二：如何评估基础设施的真实 ROI？"))


if __name__ == "__main__":
    unittest.main()
