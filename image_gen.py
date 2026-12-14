"""WeChat article illustration planning and Gemini image generation."""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

import pipeline
import storage

ROOT = Path(__file__).resolve().parent

DEFAULT_IMAGE_CONFIG = {
    "provider": "gemini",
    "plan_model": "gemini-3-flash-preview",
    "model": "gemini-3.1-flash-image-preview",
    "image_size": "1K",
    "cover_aspect_ratio": "21:9",
    "inline_aspect_ratio": "16:9",
    "max_inline_images": 3,
    "style_preset": "editorial_finance",
    "cover_style_preset": "interview_quote_card",
    "cover_reference_image": "style_references/cover_interview_reference.png",
}

ALLOWED_ASPECT_RATIOS = frozenset({
    "21:9", "16:9", "4:3", "3:2", "1:1",
    "9:16", "3:4", "2:3", "5:4", "4:5",
})

EXCLUDED_HEADINGS = frozenset({
    "受访者介绍",
    "核心精炼",
    "完整对话实录",
    "编者按",
    "结语",
    "来源与说明",
    "参考来源",
    "编辑复核",
    "编辑复核清单",
})
SLOT_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
IMG_FILENAME_RE = re.compile(r"^[a-z0-9_-]+\.(?:png|jpg|jpeg|webp)$")

STYLE_DIRECTIVE = (
    "Editorial illustration in the style of The Economist and Financial Times. "
    "Warm off-white archival paper background (#F4F1EC), clean charcoal ink linework (#171717), "
    "subtle brick-red (#D84B38) and muted slate-blue (#5677A5) accents, generous negative space, "
    "crisp conceptual visual metaphor for finance and technology commentary. "
    "Strictly NO photorealistic human faces or portraits, NO real company logos or trademarks, "
    "NO watermarks, NO messy or illegible gibberish text."
)

COVER_SAFE_DIRECTIVE = (
    "Wide 21:9 horizontal composition with balanced breathing room on left and right edges "
    "and a seamless full-bleed background."
)

COVER_INTERVIEW_DIRECTIVE = (
    "Horizontal 21:9 widescreen WeChat article cover banner styled as a dark studio interview quote card. "
    "Color palette and lighting: deep charcoal-black background (#18181A) with a restrained deep burgundy-crimson "
    "ambient studio glow (#5E2326) softly radiating from the lower-left and upper-right edges, plus a subtle "
    "ultra-thin semi-transparent pale-gray rounded-corner open geometric frame behind the typography. "
    "Asymmetric two-column composition: the left 58% holds clean left-aligned bold crisp white Chinese quote text "
    "broken into 2-3 balanced lines with generous line spacing, followed below by a smaller white speaker name "
    "and a thin light-gray subtitle/role line; the right 42% features the subject cleanly framed from chest up "
    "with warm studio rim lighting blending naturally into the dark backdrop. "
    "Strictly DO NOT copy any brand logo, social handle, verified badge, Portuguese text, or original person's "
    "identity from the reference image. No watermarks, no illegible gibberish."
)

MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
}

EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def load_image_config(cfg: dict | None = None) -> dict:
    """Load `image_generation` settings merged with safe defaults."""
    if cfg is None:
        cfg = storage.read_json(ROOT / "config.json", {})
    raw = cfg.get("image_generation", {}) if isinstance(cfg, dict) else {}
    if not isinstance(raw, dict):
        raw = {}
    merged = dict(DEFAULT_IMAGE_CONFIG)
    for key in DEFAULT_IMAGE_CONFIG:
        if key in raw and raw[key] not in (None, ""):
            merged[key] = raw[key]
    try:
        merged["max_inline_images"] = max(0, min(6, int(merged["max_inline_images"])))
    except (TypeError, ValueError):
        merged["max_inline_images"] = DEFAULT_IMAGE_CONFIG["max_inline_images"]
    if str(merged["cover_aspect_ratio"]) not in ALLOWED_ASPECT_RATIOS:
        merged["cover_aspect_ratio"] = DEFAULT_IMAGE_CONFIG["cover_aspect_ratio"]
    if str(merged["inline_aspect_ratio"]) not in ALLOWED_ASPECT_RATIOS:
        merged["inline_aspect_ratio"] = DEFAULT_IMAGE_CONFIG["inline_aspect_ratio"]
    return merged


def resolve_gemini_api_key(root: Path | None = None) -> tuple[str, str]:
    """Resolve Gemini API key from env vars or `secrets/gemini_api_key.txt`."""
    base_root = ROOT if root is None else Path(root)
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val, f"env:{env_name}"
    key_file = base_root / "secrets" / "gemini_api_key.txt"
    if key_file.is_file():
        try:
            for line in key_file.read_text(encoding="utf-8-sig").splitlines():
                cleaned = line.strip()
                if cleaned and not cleaned.startswith("#"):
                    return cleaned, "secrets/gemini_api_key.txt"
        except OSError:
            pass
    return "", ""


def gemini_key_status(root: Path | None = None) -> dict:
    """Return non-secret Gemini API key configuration status for UI display."""
    key, source = resolve_gemini_api_key(root)
    return {
        "configured": bool(key),
        "source": source,
        "hint": "请将 Gemini API Key 写入 secrets/gemini_api_key.txt 或设置环境变量 GEMINI_API_KEY",
    }


def resolve_cover_reference_path(img_cfg: dict | None = None, root: Path | None = None) -> Path | None:
    """Resolve and validate the local cover style reference image inside `root`."""
    cfg = img_cfg if isinstance(img_cfg, dict) else load_image_config()
    if str(cfg.get("cover_style_preset") or "") != "interview_quote_card":
        return None
    rel = str(cfg.get("cover_reference_image") or "").strip()
    if not rel:
        return None
    base_root = (ROOT if root is None else Path(root)).resolve()
    cand = (base_root / rel).resolve()
    try:
        if not cand.is_relative_to(base_root) or not cand.is_file():
            return None
    except OSError:
        return None
    return cand


def _ensure_proxy_env(root: Path | None = None) -> None:
    """Populate proxy environment variables from `auto_sources.json` if unset."""
    if os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY"):
        return
    base_root = ROOT if root is None else Path(root)
    src = storage.read_json(base_root / "auto_sources.json", {})
    proxy = str(src.get("proxy_url", "") or "").strip()
    if proxy:
        os.environ["HTTP_PROXY"] = proxy
        os.environ["HTTPS_PROXY"] = proxy
        os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write binary file atomically in the target directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb",
            delete=False,
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        ) as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            temp_path = Path(out.name)
        for attempt in range(5):
            try:
                os.replace(temp_path, path)
                temp_path = None
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def sanitize_slot_id(slot_id: str) -> str:
    """Validate and return a safe image slot identifier."""
    cleaned = str(slot_id or "").strip()
    if not SLOT_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid slot id: {slot_id!r}")
    return cleaned


def extract_article_headings(markdown_text: str) -> tuple[str, list[str]]:
    """Extract main H1 title and content H2 headings suitable for inline images."""
    title = ""
    headings: list[str] = []
    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            heading = line[3:].strip()
            if heading and heading not in EXCLUDED_HEADINGS:
                headings.append(heading)
    return title, headings


def images_dir(draft_dir: Path) -> Path:
    return Path(draft_dir) / "images"


def manifest_path(draft_dir: Path) -> Path:
    return images_dir(draft_dir) / "manifest.json"


def load_manifest(draft_dir: Path) -> dict:
    """Load `images/manifest.json` from a draft directory, or return empty dict."""
    data = storage.read_json(manifest_path(draft_dir), {})
    return data if isinstance(data, dict) else {}


def save_manifest(draft_dir: Path, manifest: dict) -> Path:
    """Atomically write `images/manifest.json`."""
    path = manifest_path(draft_dir)
    storage.atomic_write_json(path, manifest)
    return path


def _heading_match_key(text: str) -> str:
    return re.sub(r"[\s:：，。！？、,.\-—]+", "", str(text or "")).casefold()


def _resolve_after_heading(candidate: str, headings: list[str], inline_index: int) -> str:
    if not headings:
        return ""
    if candidate in headings:
        return candidate
    cand_key = _heading_match_key(candidate)
    if cand_key:
        for h_text in headings:
            if _heading_match_key(h_text) == cand_key:
                return h_text
    return headings[inline_index % len(headings)]


def normalize_manifest_slots(raw_slots: list[dict], headings: list[str], img_cfg: dict) -> list[dict]:
    """Validate and normalize planned image slots for cover and inline placements."""
    cover_ratio = str(img_cfg.get("cover_aspect_ratio") or "21:9")
    inline_ratio = str(img_cfg.get("inline_aspect_ratio") or "16:9")
    max_inline = int(img_cfg.get("max_inline_images", 3))

    cover_slot: dict | None = None
    inline_slots: list[dict] = []
    seen_ids: set[str] = set()

    for item in raw_slots:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        raw_id = str(item.get("id") or "").strip().lower()
        if role == "cover" or raw_id == "cover":
            if cover_slot is not None:
                continue
            slot_id = "cover"
            role = "cover"
        else:
            role = "inline"
            if len(inline_slots) >= max_inline:
                continue
            slot_id = raw_id if (raw_id and SLOT_ID_RE.fullmatch(raw_id) and raw_id not in seen_ids and raw_id != "cover") else f"inline_{len(inline_slots) + 1:02d}"

        prompt = str(item.get("prompt") or "").strip()
        if not prompt:
            continue

        default_ratio = cover_ratio if role == "cover" else inline_ratio
        ratio = str(item.get("aspect_ratio") or default_ratio).strip()
        if ratio not in ALLOWED_ASPECT_RATIOS:
            ratio = default_ratio

        caption = str(item.get("caption") or "").strip()[:120]
        label = str(item.get("label") or ("公众号封面图" if role == "cover" else f"文内配图 {len(inline_slots) + 1}")).strip()[:48]
        after_heading = "" if role == "cover" else _resolve_after_heading(str(item.get("after_heading") or ""), headings, len(inline_slots))
        embedded = bool(item["embedded"]) if "embedded" in item else (role == "inline")

        file_name = str(item.get("file") or "").strip()
        if file_name and not IMG_FILENAME_RE.fullmatch(file_name):
            file_name = ""
        status = str(item.get("status") or "planned").strip().lower()
        if status not in ("planned", "ready", "failed"):
            status = "planned"

        normalized = {
            "id": slot_id,
            "role": role,
            "label": label,
            "aspect_ratio": ratio,
            "after_heading": after_heading,
            "caption": caption,
            "prompt": prompt[:1500],
            "status": status,
            "file": file_name,
            "mime_type": str(item.get("mime_type") or ""),
            "generated_at": str(item.get("generated_at") or ""),
            "error": str(item.get("error") or ""),
            "embedded": embedded,
        }
        if role == "cover":
            normalized["quote_text"] = str(item.get("quote_text") or "").strip()[:60]
            normalized["guest_name"] = str(item.get("guest_name") or "").strip()[:40]
            normalized["guest_role"] = str(item.get("guest_role") or "").strip()[:48]
        seen_ids.add(slot_id)
        if role == "cover":
            cover_slot = normalized
        else:
            inline_slots.append(normalized)

    result: list[dict] = []
    if cover_slot is not None:
        result.append(cover_slot)
    result.extend(inline_slots)
    return result


def plan_prompt(title: str, headings: list[str], img_cfg: dict) -> str:
    """Build the OpenCode prompt for generating a JSON illustration plan."""
    target_inline = min(int(img_cfg.get("max_inline_images", 3)), max(1, len(headings))) if headings else 1
    heading_lines = "\n".join(f"- {h}" for h in headings) if headings else "- （无独立二级小节，请结合全文核心论点配图）"
    cover_quote_mode = str(img_cfg.get("cover_style_preset") or "") == "interview_quote_card"
    if cover_quote_mode:
        cover_json_block = (
            "    {\n"
            '      "id": "cover",\n'
            '      "role": "cover",\n'
            '      "label": "公众号封面图",\n'
            '      "after_heading": "",\n'
            '      "caption": "简短中文封面图题（15字以内）",\n'
            '      "quote_text": "从本文受访者核心观点提炼的一句中文大字金句（10-20字，适合分2-3行排版）",\n'
            '      "guest_name": "受访者真实姓名（来自原文，无单人受访者时填节目名或留空）",\n'
            '      "guest_role": "受访者简短中文身份头衔（12字以内，必须来自原文，不确定则留空）",\n'
            '      "prompt": "English description of the right-side dark studio portrait or atmospheric interview figure..."\n'
            "    },\n"
        )
        cover_constraint = (
            "3. cover 槽位用于横向 21:9 访谈金句封面（左文右人暗调棚拍风）："
            "quote_text/guest_name/guest_role 必须忠实来自原文且精炼；"
            "cover.prompt 用英文描述画面右侧 42% 区域的视觉主体 -- 若原文有明确公众受访者，描绘其在深炭黑与暗酒红轮廓光下的从容半身肖像（自然神态、商务或日常得体着装）；若无明确单人肖像或为纯论文，描绘暗调高级访谈剪影或极简意象主体。绝不添加任何虚构公司 Logo 或账号水印。\n"
            "4. inline 文内插图保持 The Economist / FT 浅米纸感社论插画风，prompt 用英文编写视觉隐喻，禁止真人面孔、真实公司 Logo、水印或大段乱码文字；不要杜撰原文没有的公司、数据或人物。"
        )
    else:
        cover_json_block = (
            "    {\n"
            '      "id": "cover",\n'
            '      "role": "cover",\n'
            '      "label": "公众号封面图",\n'
            '      "after_heading": "",\n'
            '      "caption": "简短中文封面图题（15字以内）",\n'
            '      "prompt": "Detailed English image generation prompt for Gemini..."\n'
            "    },\n"
        )
        cover_constraint = (
            "3. 严禁要求生成真人照片、人物面孔、真实公司 Logo、水印或大段乱码文字；封面图需强调画面左右留白、背景无缝通铺。\n"
            "4. 不要杜撰文章原文没有提到的公司、数据或人物。"
        )
    return (
        "你是财经与科技深度译介公众号的视觉编辑。请阅读附件中的中文公众号文章草稿，为其规划一套配图方案。\n\n"
        f"文章标题：{title or '未命名文章'}\n"
        f"可选正文小节（after_heading 必须从以下小节标题中原样挑选）：\n{heading_lines}\n\n"
        "严格输出要求（仅输出一个 JSON 对象，不要附加任何解释或 Markdown 正文）：\n"
        "{\n"
        '  "slots": [\n'
        + cover_json_block +
        "    {\n"
        '      "id": "inline_01",\n'
        '      "role": "inline",\n'
        '      "label": "文内配图 1",\n'
        '      "after_heading": "从上方可选正文小节中原样复制一个标题",\n'
        '      "caption": "简短中文图注，概括本图表达的核心概念或对比关系（24字以内）",\n'
        '      "prompt": "Detailed English image generation prompt for Gemini..."\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "约束：\n"
        f"1. 必须包含 1 个 cover 槽位，以及 {target_inline} 个 inline 槽位（id 依次为 inline_01, inline_02...）。\n"
        "2. prompt 必须使用英文编写，描述具体的视觉隐喻、几何结构、层次对比或概念图景。\n"
        + cover_constraint
    )


def extract_plan_json(raw: str) -> dict:
    """Extract JSON plan object from model text output."""
    text = raw.strip().lstrip("\ufeff")
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S | re.I)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Illustration planner did not return a JSON object")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict) or not isinstance(data.get("slots"), list):
        raise ValueError("Illustration plan JSON must contain a 'slots' list")
    return data


def _compose_generation_prompt(
    slot: dict,
    img_cfg: dict | None = None,
    *,
    has_reference: bool = False,
) -> str:
    base = str(slot.get("prompt") or "").strip()
    cfg = img_cfg if isinstance(img_cfg, dict) else load_image_config()
    if slot.get("role") == "cover":
        if str(cfg.get("cover_style_preset") or "") == "interview_quote_card":
            quote_text = str(slot.get("quote_text") or slot.get("caption") or "").strip()
            guest_name = str(slot.get("guest_name") or "").strip()
            guest_role = str(slot.get("guest_role") or "").strip()
            parts = [COVER_INTERVIEW_DIRECTIVE]
            if has_reference:
                parts.append(
                    "Use the attached image ONLY as a visual layout, lighting, dark charcoal/burgundy gradient, "
                    "and thin geometric border style reference, re-adapted into a wide 21:9 horizontal banner. "
                    "Replace ALL text, branding, and person from the reference with the new content below."
                )
            text_lines: list[str] = []
            if quote_text:
                text_lines.append(f'Main bold white Chinese headline quote (render crisply in 2-3 lines on left): "{quote_text}"')
            if guest_name:
                text_lines.append(f'Speaker name below quote (smaller white medium font): "{guest_name}"')
            if guest_role:
                text_lines.append(f'Subtitle below name (small light-gray font): "{guest_role}"')
            if text_lines:
                parts.append("Typography to render cleanly with accurate Chinese characters: " + " | ".join(text_lines))
            if base:
                parts.append(f"Right-side visual subject: {base}")
            return " ".join(parts)
        return f"{STYLE_DIRECTIVE} {COVER_SAFE_DIRECTIVE} Scene: {base}"
    return f"{STYLE_DIRECTIVE} Scene: {base}"


def _is_transient_network_error(exc: Exception) -> bool:
    """Return True for transient TLS/socket/proxy drops worth a brief retry."""
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(tok in msg for tok in (
        "connecterror", "unexpected_eof", "eof occurred", "ssl", "remoteprotocolerror",
        "readtimeout", "connecttimeout", "connectionreset", "econnreset", "timed out",
    ))


def _plan_with_gemini(md_text: str, prompt: str, *, model: str, api_key: str) -> str:
    """Use Gemini text model with JSON output mode to plan article illustrations."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    full_prompt = f"{prompt}\n\n---\n以下为完整文章草稿：\n\n{md_text[:120000]}"
    response = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=model,
                contents=full_prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            break
        except Exception as exc:
            if attempt < 2 and _is_transient_network_error(exc):
                time.sleep(1.5 * (attempt + 1))
                continue
            msg = str(exc).replace(api_key, "***")
            raise RuntimeError(f"Gemini plan API error: {type(exc).__name__}: {msg}") from exc
    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return text.strip()
    parts = getattr(response, "parts", None)
    if not parts:
        candidates = getattr(response, "candidates", None) or []
        if candidates and getattr(candidates[0], "content", None):
            parts = getattr(candidates[0].content, "parts", None)
    collected = [getattr(p, "text", "") for p in (parts or []) if isinstance(getattr(p, "text", None), str)]
    joined = "\n".join(t for t in collected if t.strip()).strip()
    if not joined:
        raise RuntimeError("Gemini planner returned empty text")
    return joined


def plan_images_for_draft(draft_dir: Path, cfg: dict | None = None, *, force: bool = False, root: Path | None = None) -> dict:
    """Create or return `images/manifest.json` for a generated WeChat draft."""
    draft_dir = Path(draft_dir)
    md_path = draft_dir / "wechat.md"
    if not md_path.is_file():
        raise FileNotFoundError(f"Draft markdown not found: {md_path}")

    existing = load_manifest(draft_dir)
    if existing.get("slots") and not force:
        return existing

    base_root = ROOT if root is None else Path(root)
    _ensure_proxy_env(base_root)
    full_cfg = cfg if isinstance(cfg, dict) else storage.read_json(base_root / "config.json", {})
    img_cfg = load_image_config(full_cfg)
    text_model = str(full_cfg.get("model") or "openai/gpt-6-luna")
    md_text = md_path.read_text(encoding="utf-8-sig", errors="replace")
    title, headings = extract_article_headings(md_text)
    prompt = plan_prompt(title, headings, img_cfg)

    api_key, key_source = resolve_gemini_api_key(base_root)
    plan_model = str(img_cfg.get("plan_model") or "").strip()
    if api_key and plan_model:
        pipeline.log(f"Gemini image plan ({key_source}): model={plan_model}")
        raw = _plan_with_gemini(md_text, prompt, model=plan_model, api_key=api_key)
    else:
        raw = pipeline.opencode_run(md_path, prompt, text_model, f"imgplan-{draft_dir.parent.name}")

    plan_data = extract_plan_json(raw)
    slots = normalize_manifest_slots(plan_data.get("slots", []), headings, img_cfg)
    if not slots:
        raise ValueError("Illustration planner returned zero valid image slots")

    manifest = {
        "version": 1,
        "provider": img_cfg["provider"],
        "plan_model": plan_model if (api_key and plan_model) else text_model,
        "model": img_cfg["model"],
        "image_size": img_cfg["image_size"],
        "style_preset": img_cfg["style_preset"],
        "title": title,
        "planned_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "slots": slots,
    }
    save_manifest(draft_dir, manifest)
    return manifest


def _extract_response_image(response) -> tuple[bytes, str, str]:
    """Return `(image_bytes, mime_type, text_feedback)` from a Gemini response."""
    parts = getattr(response, "parts", None)
    if not parts:
        candidates = getattr(response, "candidates", None) or []
        if candidates and getattr(candidates[0], "content", None):
            parts = getattr(candidates[0].content, "parts", None)
    text_notes: list[str] = []
    for part in parts or []:
        text = getattr(part, "text", None)
        if isinstance(text, str) and text.strip():
            text_notes.append(text.strip())
        inline_data = getattr(part, "inline_data", None)
        if inline_data is not None:
            raw_bytes = getattr(inline_data, "data", None)
            if isinstance(raw_bytes, str):
                raw_bytes = base64.b64decode(raw_bytes)
            elif isinstance(raw_bytes, bytearray):
                raw_bytes = bytes(raw_bytes)
            if isinstance(raw_bytes, bytes) and raw_bytes:
                mime = str(getattr(inline_data, "mime_type", None) or "image/png").lower()
                return raw_bytes, mime, " ".join(text_notes)
    return b"", "", " ".join(text_notes)


def generate_image_bytes(
    prompt: str,
    *,
    aspect_ratio: str,
    model: str,
    image_size: str = "1K",
    api_key: str,
    reference_image_path: Path | None = None,
) -> tuple[bytes, str, dict]:
    """Call Gemini API (`google-genai`) and return `(image_bytes, mime_type, usage)`."""
    if not api_key:
        raise RuntimeError("Gemini API key is missing")
    from google import genai
    from google.genai import types

    ratio = aspect_ratio if aspect_ratio in ALLOWED_ASPECT_RATIOS else "16:9"
    image_cfg_kwargs: dict[str, str] = {"aspect_ratio": ratio}
    if image_size and model != "gemini-2.5-flash-image":
        image_cfg_kwargs["image_size"] = image_size

    contents: object = prompt
    if reference_image_path is not None:
        ref_path = Path(reference_image_path)
        if ref_path.is_file():
            ref_mime = EXT_TO_MIME.get(ref_path.suffix.lower(), "image/png")
            ref_part = types.Part.from_bytes(data=ref_path.read_bytes(), mime_type=ref_mime)
            contents = [prompt, ref_part]

    client = genai.Client(api_key=api_key)
    response = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(**image_cfg_kwargs),
                ),
            )
            break
        except Exception as exc:
            if attempt < 2 and _is_transient_network_error(exc):
                time.sleep(1.5 * (attempt + 1))
                continue
            msg = str(exc).replace(api_key, "***")
            raise RuntimeError(f"Gemini image API error: {type(exc).__name__}: {msg}") from exc

    img_bytes, mime_type, text_feedback = _extract_response_image(response)
    if not img_bytes:
        note = text_feedback[:240].replace(api_key, "***") if text_feedback else "no inline image returned"
        raise RuntimeError(f"Gemini did not return an image ({note})")

    usage: dict[str, int] = {}
    um = getattr(response, "usage_metadata", None)
    if um is not None:
        for field in ("prompt_token_count", "candidates_token_count", "total_token_count"):
            val = getattr(um, field, None)
            if isinstance(val, int):
                usage[field] = val
    return img_bytes, mime_type, usage


def _cleanup_old_slot_files(img_dir: Path, slot_id: str, keep_name: str) -> None:
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        cand = img_dir / f"{slot_id}{ext}"
        if cand.name != keep_name and cand.is_file():
            try:
                cand.unlink()
            except OSError:
                pass


def generate_images_for_draft(
    draft_dir: Path,
    cfg: dict | None = None,
    *,
    slot_id: str = "",
    force: bool = False,
    root: Path | None = None,
) -> dict:
    """Generate one or all planned illustrations for a draft and rerender `wechat.html`."""
    draft_dir = Path(draft_dir)
    base_root = ROOT if root is None else Path(root)
    api_key, key_source = resolve_gemini_api_key(base_root)
    if not api_key:
        raise RuntimeError(
            "未配置 Gemini API Key。请将密钥写入 secrets/gemini_api_key.txt，"
            "或设置环境变量 GEMINI_API_KEY / GOOGLE_API_KEY。"
        )
    _ensure_proxy_env(base_root)

    full_cfg = cfg if isinstance(cfg, dict) else storage.read_json(base_root / "config.json", {})
    img_cfg = load_image_config(full_cfg)
    manifest = load_manifest(draft_dir)
    if not manifest.get("slots"):
        manifest = plan_images_for_draft(draft_dir, full_cfg, force=False, root=base_root)

    target_slot = sanitize_slot_id(slot_id) if slot_id else ""
    slots = manifest.get("slots", [])
    matched = [s for s in slots if not target_slot or s.get("id") == target_slot]
    if target_slot and not matched:
        raise ValueError(f"Slot not found in manifest: {target_slot}")

    img_dir = images_dir(draft_dir)
    img_dir.mkdir(parents=True, exist_ok=True)
    model = str(manifest.get("model") or img_cfg["model"])
    image_size = str(manifest.get("image_size") or img_cfg["image_size"])
    cover_ref = resolve_cover_reference_path(img_cfg, base_root)
    pipeline.log(
        f"Gemini image gen ({key_source}): model={model}, target={target_slot or 'all'}, "
        f"cover_ref={cover_ref.name if cover_ref else 'none'}"
    )

    attempted = 0
    succeeded = 0
    errors: list[str] = []

    for slot in matched:
        sid = sanitize_slot_id(slot["id"])
        existing_file = img_dir / slot["file"] if slot.get("file") else None
        if slot.get("status") == "ready" and existing_file and existing_file.is_file() and not force and not target_slot:
            continue
        attempted += 1
        try:
            ref_for_slot = cover_ref if slot.get("role") == "cover" else None
            img_bytes, mime_type, usage = generate_image_bytes(
                _compose_generation_prompt(slot, img_cfg, has_reference=(ref_for_slot is not None)),
                aspect_ratio=str(slot.get("aspect_ratio") or img_cfg["inline_aspect_ratio"]),
                model=model,
                image_size=image_size,
                api_key=api_key,
                reference_image_path=ref_for_slot,
            )
            ext = MIME_TO_EXT.get(mime_type.lower(), ".png")
            out_name = f"{sid}{ext}"
            _atomic_write_bytes(img_dir / out_name, img_bytes)
            _cleanup_old_slot_files(img_dir, sid, out_name)
            slot["status"] = "ready"
            slot["file"] = out_name
            slot["mime_type"] = mime_type
            slot["generated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            slot["error"] = ""
            if usage:
                slot["usage"] = usage
            succeeded += 1
            pipeline.log(f"Generated {sid} -> {out_name} ({len(img_bytes):,} bytes)")
        except Exception as exc:
            err_msg = str(exc).replace(api_key, "***")[:400]
            slot["status"] = "failed"
            slot["error"] = err_msg
            errors.append(f"{sid}: {err_msg}")
            pipeline.log(f"Image slot {sid} failed: {err_msg}")
        save_manifest(draft_dir, manifest)

    manifest["model"] = model
    manifest["image_size"] = image_size
    manifest["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    save_manifest(draft_dir, manifest)
    rerender_draft_html(draft_dir)

    if attempted > 0 and succeeded == 0 and errors:
        raise RuntimeError("; ".join(errors))
    return manifest


def rerender_draft_html(draft_dir: Path) -> Path:
    """Re-render `wechat.html` using `wechat.md`, `source.json`, and ready embedded images."""
    draft_dir = Path(draft_dir)
    md_path = draft_dir / "wechat.md"
    if not md_path.is_file():
        raise FileNotFoundError(f"Draft markdown not found: {md_path}")

    md_text = md_path.read_text(encoding="utf-8-sig", errors="replace")
    item = storage.read_json(draft_dir / "source.json", {})
    manifest = load_manifest(draft_dir)
    img_dir = images_dir(draft_dir)

    embedded_slots: list[dict] = []
    for slot in manifest.get("slots", []):
        if not isinstance(slot, dict):
            continue
        file_name = str(slot.get("file") or "").strip()
        if (
            slot.get("status") == "ready"
            and bool(slot.get("embedded"))
            and IMG_FILENAME_RE.fullmatch(file_name)
            and (img_dir / file_name).is_file()
        ):
            embedded_slots.append(slot)

    html = pipeline.render_wechat_html(md_text, item if isinstance(item, dict) else None, images=embedded_slots)
    out_path = draft_dir / "wechat.html"
    storage.atomic_write_text(out_path, html)
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="InterviewDigest WeChat image planner & Gemini generator")
    parser.add_argument("--draft-dir", required=True, help="Draft directory containing wechat.md")
    parser.add_argument("--action", required=True, choices=("plan", "generate", "render"))
    parser.add_argument("--slot", default="", help="Optional slot id (e.g., cover, inline_01)")
    parser.add_argument("--force", action="store_true", help="Force regenerate existing plan or images")
    args = parser.parse_args(argv)

    draft_dir = Path(args.draft_dir).resolve()
    try:
        if args.action == "plan":
            manifest = plan_images_for_draft(draft_dir, force=args.force)
            pipeline.log(f"Image plan saved: {manifest_path(draft_dir)} ({len(manifest.get('slots', []))} slots)")
        elif args.action == "generate":
            manifest = generate_images_for_draft(draft_dir, slot_id=args.slot, force=args.force)
            ready = sum(1 for s in manifest.get("slots", []) if s.get("status") == "ready")
            pipeline.log(f"Image generation complete: {ready}/{len(manifest.get('slots', []))} ready")
        else:
            out = rerender_draft_html(draft_dir)
            pipeline.log(f"Rerendered WeChat HTML: {out}")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
