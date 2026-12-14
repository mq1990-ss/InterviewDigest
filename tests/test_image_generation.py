"""Zero-cost unit tests for WeChat illustration planning, Gemini image generation, and dashboard integration."""
import base64
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types as py_types
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import image_gen
import pipeline
import web_dashboard as web


SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)

SAMPLE_MD = """# 一位基金经理谈长期复利：为什么耐心是稀缺资产

## 编者按

这是一篇测试草稿的编者按，用来验证配图规划、排版嵌图与审稿预览交互是否正常工作。

## 问题一：短视考核如何扭曲配置决策？

**大多数机构并不是不知道长期价值，而是季度排名机制迫使他们提前兑现。** 当激励周期与资产回报周期错配时，波动率会被误当成风险本身。

## 问题二：怎样建立抗周期的持仓结构？

分散并不意味着把资金摊薄到不了解的行业，而是在不同现金流久期之间留出安全边际。

## 来源与说明

原标题：Long-term Compounding
说明：根据公开内容编译整理，非完整逐字译文。
"""


class TestImageGeneration(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "secrets").mkdir()
        (self.root / "auto_inbox").mkdir()
        (self.root / "output").mkdir()
        self.stack.enter_context(patch.object(image_gen, "ROOT", self.root))
        self.stack.enter_context(patch.object(web, "ROOT", self.root))
        self.stack.enter_context(patch.object(web, "STATE_FILE", self.root / "dashboard_state.json"))
        self.stack.enter_context(patch.object(web, "ACTIVE", {"kind": "", "episode_id": "", "topic_id": "", "slot_id": ""}))
        self.stack.enter_context(patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}))

    def _create_draft(self, iid="a" * 16, tid="full"):
        draft_dir = self.root / "output" / "2026-12-07" / iid / tid
        draft_dir.mkdir(parents=True, exist_ok=True)
        (draft_dir / "wechat.md").write_text(SAMPLE_MD, encoding="utf-8")
        item = {"id": iid, "name": "Invest Like the Best", "title": "Long-term Compounding", "published": "2026-12-01"}
        (draft_dir / "source.json").write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        (draft_dir / "editor_check.md").write_text("# 复核\n- 核对“long-term compounding”引述\n", encoding="utf-8")
        (draft_dir / "wechat.html").write_text(pipeline.render_wechat_html(SAMPLE_MD, item), encoding="utf-8")
        (self.root / "auto_inbox" / f"{iid}.json").write_text(
            json.dumps({"id": iid, "title": item["title"], "source": item["name"], "status": "transcript_ready"}),
            encoding="utf-8",
        )
        (self.root / "auto_inbox" / f"{iid}.txt").write_text("Long-term compounding requires patience.", encoding="utf-8")
        return draft_dir

    def _start_server(self):
        server = web.LocalServer(("127.0.0.1", 0), web.Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        self.stack.enter_context(patch.object(web, "PORT", port))
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(conn.close)

        def request(method, path, fields=None):
            data = urlencode(fields or {})
            headers = {"Content-Type": "application/x-www-form-urlencoded"} if method == "POST" else {}
            conn.request(method, path, data if method == "POST" else None, headers)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()

        return request

    def test_resolve_gemini_api_key_priority_and_redaction(self):
        self.assertEqual(image_gen.resolve_gemini_api_key(self.root), ("", ""))
        key_file = self.root / "secrets" / "gemini_api_key.txt"
        key_file.write_text("# comment\n  file-secret-key  \n", encoding="utf-8")
        self.assertEqual(image_gen.resolve_gemini_api_key(self.root), ("file-secret-key", "secrets/gemini_api_key.txt"))

        with patch.dict(os.environ, {"GOOGLE_API_KEY": "google-env-key"}):
            self.assertEqual(image_gen.resolve_gemini_api_key(self.root), ("google-env-key", "env:GOOGLE_API_KEY"))

        with patch.dict(os.environ, {"GEMINI_API_KEY": "gemini-env-key", "GOOGLE_API_KEY": "google-env-key"}):
            self.assertEqual(image_gen.resolve_gemini_api_key(self.root), ("gemini-env-key", "env:GEMINI_API_KEY"))

    def test_extract_headings_and_normalize_slots(self):
        title, headings = image_gen.extract_article_headings(SAMPLE_MD)
        self.assertEqual(title, "一位基金经理谈长期复利：为什么耐心是稀缺资产")
        self.assertEqual(headings, ["问题一：短视考核如何扭曲配置决策？", "问题二：怎样建立抗周期的持仓结构？"])

        cfg = image_gen.load_image_config({"image_generation": {"max_inline_images": 2}})
        slots = image_gen.normalize_manifest_slots(
            [
                {"id": "cover", "role": "cover", "aspect_ratio": "bad-ratio",
                 "quote_text": "价格是你付出的，价值是你得到的", "guest_name": "Howard Marks", "guest_role": "橡树资本联合创始人",
                 "prompt": "Dark studio portrait on the right"},
                {"id": "inline_01", "role": "inline", "after_heading": "不存在的小节", "prompt": "Two timelines diverging", "file": "../evil.png"},
                {"id": "inline_02", "role": "inline", "after_heading": "问题二怎样建立抗周期的持仓结构", "prompt": "Balanced pillars"},
                {"id": "inline_03", "role": "inline", "after_heading": "问题一：短视考核如何扭曲配置决策？", "prompt": "Should be capped"},
            ],
            headings,
            cfg,
        )
        self.assertEqual([s["id"] for s in slots], ["cover", "inline_01", "inline_02"])
        self.assertEqual(slots[0]["aspect_ratio"], "21:9")
        self.assertFalse(slots[0]["embedded"])
        self.assertEqual(slots[0]["quote_text"], "价格是你付出的，价值是你得到的")
        self.assertEqual(slots[0]["guest_name"], "Howard Marks")
        self.assertEqual(slots[0]["guest_role"], "橡树资本联合创始人")
        self.assertEqual(slots[1]["after_heading"], headings[0])
        self.assertEqual(slots[1]["file"], "")
        self.assertTrue(slots[1]["embedded"])
        self.assertEqual(slots[2]["after_heading"], headings[1])

    def test_plan_images_for_draft_uses_opencode_and_caches(self):
        draft_dir = self._create_draft()
        fake_plan = json.dumps({
            "slots": [
                {"id": "cover", "role": "cover", "caption": "时间与复利", "prompt": "Minimalist geometric compass and growing tree rings"},
                {"id": "inline_01", "role": "inline", "after_heading": "问题一：短视考核如何扭曲配置决策？", "caption": "短期波动与长期曲率", "prompt": "Contrast jagged line with smooth upward curve"},
            ]
        }, ensure_ascii=False)
        with patch.object(pipeline, "opencode_run", return_value=f"```json\n{fake_plan}\n```") as mock_run:
            manifest = image_gen.plan_images_for_draft(draft_dir, {"model": "openai/gpt-6-luna"})
            self.assertEqual(len(manifest["slots"]), 2)
            self.assertTrue((draft_dir / "images" / "manifest.json").is_file())
            manifest2 = image_gen.plan_images_for_draft(draft_dir, {"model": "openai/gpt-6-luna"})
            self.assertEqual(manifest2["slots"][0]["caption"], "时间与复利")
            self.assertEqual(mock_run.call_count, 1)

    def test_generate_images_with_mocked_gemini_sdk_and_redacts_secret(self):
        draft_dir = self._create_draft()
        secret_val = "super-secret-api-key-999"
        (self.root / "secrets" / "gemini_api_key.txt").write_text(secret_val, encoding="utf-8")

        manifest = {
            "version": 1,
            "provider": "gemini",
            "model": "gemini-3.1-flash-image-preview",
            "image_size": "1K",
            "slots": [
                {"id": "cover", "role": "cover", "label": "公众号封面图", "aspect_ratio": "21:9",
                 "after_heading": "", "caption": "复利的尺度", "prompt": "Centered brass compass",
                 "status": "planned", "file": "", "embedded": False},
                {"id": "inline_01", "role": "inline", "label": "文内配图 1", "aspect_ratio": "16:9",
                 "after_heading": "问题一：短视考核如何扭曲配置决策？", "caption": "周期错配", "prompt": "Misaligned gears",
                 "status": "planned", "file": "", "embedded": True},
            ],
        }
        image_gen.save_manifest(draft_dir, manifest)

        captured_calls = []

        class _FakeModels:
            def generate_content(self, *, model, contents, config):
                captured_calls.append({"model": model, "contents": contents, "config": config})
                if "Misaligned gears" in contents:
                    raise RuntimeError(f"upstream failed with key={secret_val}")
                part = py_types.SimpleNamespace(
                    text=None,
                    inline_data=py_types.SimpleNamespace(data=SAMPLE_PNG, mime_type="image/png"),
                )
                return py_types.SimpleNamespace(
                    parts=[part],
                    usage_metadata=py_types.SimpleNamespace(prompt_token_count=10, candidates_token_count=20, total_token_count=30),
                )

        class _FakeClient:
            def __init__(self, api_key=None):
                self.api_key = api_key
                self.models = _FakeModels()

        with patch("google.genai.Client", _FakeClient):
            res = image_gen.generate_images_for_draft(draft_dir, root=self.root)

        self.assertEqual(len(captured_calls), 2)
        first_cfg = captured_calls[0]["config"].model_dump(exclude_none=True)
        self.assertEqual(first_cfg["response_modalities"], ["IMAGE"])
        self.assertEqual(first_cfg["image_config"]["aspect_ratio"], "21:9")
        self.assertEqual(first_cfg["image_config"]["image_size"], "1K")

        cover_slot, inline_slot = res["slots"]
        self.assertEqual(cover_slot["status"], "ready")
        self.assertEqual(cover_slot["file"], "cover.png")
        self.assertTrue((draft_dir / "images" / "cover.png").is_file())
        self.assertEqual(inline_slot["status"], "failed")
        self.assertNotIn(secret_val, inline_slot["error"])
        self.assertIn("***", inline_slot["error"])

        # Cover has embedded=False by default, so wechat.html stays clean until user enables embedding.
        html = (draft_dir / "wechat.html").read_text(encoding="utf-8")
        self.assertNotIn("cover.png", html)

    def test_render_wechat_html_inserts_cover_and_inline_safely(self):
        base_html = pipeline.render_wechat_html(SAMPLE_MD, {"name": "Test Show"})
        self.assertNotIn("<figure", base_html)

        with_imgs = pipeline.render_wechat_html(
            SAMPLE_MD,
            {"name": "Test Show"},
            images=[
                {"id": "cover", "role": "cover", "file": "cover.png", "caption": "封面 <script>x</script>"},
                {"id": "inline_01", "role": "inline", "file": "inline_01.png",
                 "after_heading": "问题一：短视考核如何扭曲配置决策？", "caption": "周期图注"},
                {"id": "bad", "role": "inline", "file": "../evil.png", "caption": "ignore"},
            ],
        )
        self.assertIn('src="images/cover.png"', with_imgs)
        self.assertIn('src="images/inline_01.png"', with_imgs)
        self.assertNotIn("<script>x</script>", with_imgs)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", with_imgs)
        self.assertNotIn("evil.png", with_imgs)
        # Cover appears before 编者按; inline_01 appears after 问题一 heading and before 问题二.
        self.assertLess(with_imgs.index("images/cover.png"), with_imgs.index("编者按"))
        self.assertLess(with_imgs.index("问题一：短视考核如何扭曲配置决策？"), with_imgs.index("images/inline_01.png"))
        self.assertLess(with_imgs.index("images/inline_01.png"), with_imgs.index("问题二：怎样建立抗周期的持仓结构？"))

    def test_dashboard_routes_preview_image_serving_zip_plan_generate_and_update(self):
        iid = "a" * 16
        draft_dir = self._create_draft(iid, "full")
        img_dir = draft_dir / "images"
        img_dir.mkdir()
        (img_dir / "cover.png").write_bytes(SAMPLE_PNG)
        (img_dir / "inline_01.png").write_bytes(SAMPLE_PNG)
        image_gen.save_manifest(draft_dir, {
            "version": 1,
            "model": "gemini-3.1-flash-image-preview",
            "slots": [
                {"id": "cover", "role": "cover", "label": "公众号封面图", "aspect_ratio": "21:9",
                 "after_heading": "", "caption": "封面图题", "prompt": "Editorial cover",
                 "status": "ready", "file": "cover.png", "embedded": False},
                {"id": "inline_01", "role": "inline", "label": "文内配图 1", "aspect_ratio": "16:9",
                 "after_heading": "问题一：短视考核如何扭曲配置决策？", "caption": "图注一", "prompt": "Editorial inline",
                 "status": "ready", "file": "inline_01.png", "embedded": True},
            ],
        })
        image_gen.rerender_draft_html(draft_dir)

        request = self._start_server()

        # Preview rewrites local images to /draft-image/... and activates images drawer tab.
        st, _, body = request("GET", f"/preview/{iid}/full?drawer=images")
        html = body.decode("utf-8")
        self.assertEqual(st, 200)
        self.assertIn(f'src="/draft-image/{iid}/full/inline_01.png?v=', html)
        self.assertIn('data-default-tab="images"', html)
        self.assertIn("公众号配图", html)

        # Standalone /draft/ inlines images as data URIs for sandbox CSP.
        st, _, body = request("GET", f"/draft/{iid}/full")
        self.assertEqual(st, 200)
        self.assertIn("data:image/png;base64,", body.decode("utf-8"))

        # Image route serves PNG and blocks invalid filenames.
        st, hdrs, raw = request("GET", f"/draft-image/{iid}/full/inline_01.png")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")
        self.assertEqual(raw, SAMPLE_PNG)
        self.assertEqual(request("GET", f"/draft-image/{iid}/full/../manifest.json")[0], 404)

        # ZIP endpoint packs generated images.
        st, hdrs, zip_bytes = request("GET", f"/draft-images-zip/{iid}/full")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "application/zip")
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["00_cover.png", "01_inline_01.png"])

        # /images/generate requires configured API key.
        st, _, _ = request("POST", "/images/generate", {"csrf": web.SECRET, "episode_id": iid, "topic_id": "full"})
        self.assertEqual(st, 400)

        # With key configured, /images/generate and /images/plan schedule tasks and redirect back to preview.
        (self.root / "secrets" / "gemini_api_key.txt").write_text("test-key", encoding="utf-8")
        with patch.object(web, "schedule", return_value=(True, "started")) as sched:
            st, hdrs, _ = request("POST", "/images/plan", {
                "csrf": web.SECRET, "episode_id": iid, "topic_id": "full", "return_to": f"/preview/{iid}/full?drawer=images",
            })
            self.assertEqual(st, 303)
            self.assertEqual(hdrs.get("Location"), f"/preview/{iid}/full?drawer=images")
            sched.assert_called_with("image_plan", iid, "full", force=False, enqueue=False)

            st, hdrs, _ = request("POST", "/images/generate", {
                "csrf": web.SECRET, "episode_id": iid, "topic_id": "full", "slot": "cover", "force": "1",
            })
            self.assertEqual(st, 303)
            sched.assert_called_with("image_generate", iid, "full", force=True, enqueue=False, slot="cover")

        # Busy task returns 409.
        with patch.object(web, "schedule", return_value=(False, "busy")):
            self.assertEqual(request("POST", "/images/generate", {
                "csrf": web.SECRET, "episode_id": iid, "topic_id": "full",
            })[0], 409)

        # /images/update saves metadata & toggles cover embedding in wechat.html.
        st, hdrs, _ = request("POST", "/images/update", {
            "csrf": web.SECRET,
            "episode_id": iid,
            "topic_id": "full",
            "slot": "cover",
            "caption": "新封面说明",
            "quote_text": "耐心是最稀缺的复利资产",
            "guest_name": "张三",
            "guest_role": "长期价值投资人",
            "aspect_ratio": "16:9",
            "prompt": "Updated prompt",
            "embedded": "1",
        })
        self.assertEqual(st, 303)
        self.assertEqual(hdrs.get("Location"), f"/preview/{iid}/full?drawer=images")
        updated_html = (draft_dir / "wechat.html").read_text(encoding="utf-8")
        self.assertIn("images/cover.png", updated_html)
        self.assertIn("新封面说明", updated_html)
        saved_manifest = image_gen.load_manifest(draft_dir)
        self.assertEqual(saved_manifest["slots"][0]["quote_text"], "耐心是最稀缺的复利资产")
        self.assertEqual(saved_manifest["slots"][0]["guest_name"], "张三")
        self.assertEqual(saved_manifest["slots"][0]["guest_role"], "长期价值投资人")

        # local_return permits preview paths and rejects external URLs.
        self.assertEqual(web.local_return(f"/preview/{iid}/full?drawer=images"), f"/preview/{iid}/full?drawer=images")
        self.assertEqual(web.local_return(f"https://evil.example/preview/{iid}/full"), "/")

    def test_cover_reference_image_passed_only_to_cover_and_blocks_traversal(self):
        draft_dir = self._create_draft()
        (self.root / "secrets" / "gemini_api_key.txt").write_text("ref-test-key", encoding="utf-8")
        ref_dir = self.root / "style_references"
        ref_dir.mkdir()
        (ref_dir / "cover_interview_reference.png").write_bytes(SAMPLE_PNG)

        # Traversal reference path must be rejected.
        bad_cfg = image_gen.load_image_config({
            "image_generation": {"cover_style_preset": "interview_quote_card", "cover_reference_image": "../outside.png"}
        })
        self.assertIsNone(image_gen.resolve_cover_reference_path(bad_cfg, self.root))

        good_cfg = {
            "model": "openai/gpt-6-luna",
            "image_generation": {
                "model": "gemini-3.1-flash-image-preview",
                "cover_style_preset": "interview_quote_card",
                "cover_reference_image": "style_references/cover_interview_reference.png",
            },
        }
        image_gen.save_manifest(draft_dir, {
            "version": 1,
            "model": "gemini-3.1-flash-image-preview",
            "slots": [
                {"id": "cover", "role": "cover", "label": "公众号封面图", "aspect_ratio": "21:9",
                 "quote_text": "长期主义是稀缺品", "guest_name": "Test Guest", "guest_role": "投资人",
                 "prompt": "Right side calm portrait", "status": "planned", "file": "", "embedded": False},
                {"id": "inline_01", "role": "inline", "label": "文内配图 1", "aspect_ratio": "16:9",
                 "after_heading": "问题一：短视考核如何扭曲配置决策？", "caption": "曲线对比",
                 "prompt": "Minimalist chart diagram", "status": "planned", "file": "", "embedded": True},
            ],
        })

        seen_contents = []

        class _FakeModels:
            def generate_content(self, *, model, contents, config):
                seen_contents.append(contents)
                part = py_types.SimpleNamespace(
                    text=None,
                    inline_data=py_types.SimpleNamespace(data=SAMPLE_PNG, mime_type="image/png"),
                )
                return py_types.SimpleNamespace(parts=[part])

        class _FakeClient:
            def __init__(self, api_key=None):
                self.models = _FakeModels()

        with patch("google.genai.Client", _FakeClient):
            image_gen.generate_images_for_draft(draft_dir, cfg=good_cfg, root=self.root)

        self.assertEqual(len(seen_contents), 2)
        # Cover receives multimodal [prompt, Part] with the reference bytes; inline receives plain text prompt.
        self.assertIsInstance(seen_contents[0], list)
        self.assertEqual(len(seen_contents[0]), 2)
        self.assertIn("长期主义是稀缺品", seen_contents[0][0])
        self.assertEqual(seen_contents[0][1].inline_data.data, SAMPLE_PNG)
        self.assertIsInstance(seen_contents[1], str)
        self.assertNotIn("长期主义是稀缺品", seen_contents[1])

    def test_plan_images_prefers_gemini_when_key_configured(self):
        draft_dir = self._create_draft()
        (self.root / "secrets" / "gemini_api_key.txt").write_text("plan-key", encoding="utf-8")
        fake_json = json.dumps({
            "slots": [
                {"id": "cover", "role": "cover", "quote_text": "每股价值决定长期回报",
                 "guest_name": "Thomas Reiner", "guest_role": "Altimeter 合伙人",
                 "prompt": "Right side portrait"},
                {"id": "inline_01", "role": "inline", "after_heading": "问题一：短视考核如何扭曲配置决策？",
                 "caption": "估值与稀释拉扯", "prompt": "Balance scale illustration"},
            ]
        }, ensure_ascii=False)
        captured = []

        class _FakeModels:
            def generate_content(self, *, model, contents, config):
                captured.append((model, config.model_dump(exclude_none=True)))
                return py_types.SimpleNamespace(text=fake_json)

        class _FakeClient:
            def __init__(self, api_key=None):
                self.models = _FakeModels()

        with patch("google.genai.Client", _FakeClient), patch.object(pipeline, "opencode_run") as mock_oc:
            manifest = image_gen.plan_images_for_draft(draft_dir, {"model": "openai/gpt-6-luna"}, root=self.root)

        mock_oc.assert_not_called()
        self.assertEqual(captured[0][0], "gemini-3-flash-preview")
        self.assertEqual(captured[0][1]["response_mime_type"], "application/json")
        self.assertEqual(manifest["slots"][0]["quote_text"], "每股价值决定长期回报")

    def test_bind_local_server_falls_back_on_winerror_10013(self):
        orig_cls = web.LocalServer
        tried_ports = []

        def fake_server_factory(addr, handler_cls):
            host, port = addr
            tried_ports.append(port)
            if port == 8876:
                raise PermissionError(10013, "access denied")
            return orig_cls((host, 0), handler_cls)

        with patch.object(web, "PORT", 8876), patch.object(web, "LocalServer", side_effect=fake_server_factory):
            srv, actual_port = web.bind_local_server(8876, allow_fallback=True)
            self.addCleanup(srv.server_close)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 5)
            self.addCleanup(srv.shutdown)
            self.assertEqual(tried_ports[:2], [8876, 18876])
            self.assertEqual(web.PORT, actual_port)
            conn = http.client.HTTPConnection("127.0.0.1", actual_port, timeout=5)
            self.addCleanup(conn.close)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            payload = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()
