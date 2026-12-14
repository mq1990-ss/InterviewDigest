"""V5.2: Topic-first, full-transcript editorial workflow; WeChat drafts only.

Run with: python pipeline.py [--check | --dry-run]
No external API keys are stored here and no automatic posting occurs.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from html import escape as html_escape
from urllib.parse import urlparse

import storage

import email.utils
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config.json"
STYLE_GUIDE = ROOT / "wechat_style_guide.md"
STATE = ROOT / "processed.json"
INBOX = ROOT / "inbox"
AUTO_INBOX = ROOT / "auto_inbox"
OUTPUT = ROOT / "output"
WORK = ROOT / "work"
USER_AGENT = "InterviewDigestMVP/1.0 (personal editorial monitoring)"
MARKERS = {
    "wechat": ("<<<WECHAT_MD>>>", "<<<END_WECHAT_MD>>>"),
    "qc": ("<<<EDITOR_CHECK_MD>>>", "<<<END_EDITOR_CHECK_MD>>>"),
}


def log(s: str):
    print(f"[{dt.datetime.now().astimezone().isoformat(timespec='seconds')}] {s}", flush=True)


def load_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else (default if default is not None else {})


def save_json(path: Path, value):
    storage.atomic_write_json(path, value)


def clean_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for e in soup.select("script, style, nav, footer, header, aside, form, noscript"):
        e.decompose()
    root = (soup.select_one("article .entry-content") or soup.select_one("article")
            or soup.select_one("main") or soup.body or soup)
    text = root.get_text(separator="\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def clean_vtt(text: str) -> str:
    rows = []
    previous = None
    for line in text.replace("\r", "").split("\n"):
        line = line.strip()
        if (not line or line.upper().startswith("WEBVTT") or line.startswith("NOTE")
            or "-->" in line or re.fullmatch(r"\d+", line)
            or line.startswith("STYLE") or line.startswith("REGION")
            or line.startswith(("Kind:", "Language:"))):
            continue
        line = re.sub(r'<(?:\d{2}:)?\d{2}:\d{2}\.\d{3}>', '', line)
        line = BeautifulSoup(line, "html.parser").get_text(" ", strip=True)
        if line and line != previous:
            rows.append(line)
            previous = line
    return "\n".join(rows)


def retrieve(url: str, accept: str = "text/html", max_bytes: int = 3_000_000) -> tuple[bytes, str]:
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError(f"Invalid HTTP(S) URL: {url}")
    response = requests.get(url, headers={"User-Agent": USER_AGENT, "Accept": accept}, timeout=(10, 35))
    response.raise_for_status()
    if len(response.content) > max_bytes:
        raise ValueError(f"Source larger than {max_bytes} bytes: {url}")
    return response.content, response.headers.get("content-type", "")


def podcast_transcript_urls(xml: bytes) -> dict[str, str]:
    """Best-effort podcast:transcript parsing via standard XML tags."""
    import xml.etree.ElementTree as ET
    out: dict[str, str] = {}
    try:
        root = ET.fromstring(xml)
        for item in root.findall(".//item"):
            key = (item.findtext("guid") or item.findtext("link") or item.findtext("title") or "").strip()
            for child in item.iter():
                if child.tag.endswith("}transcript") or child.tag == "podcast:transcript":
                    url = child.get("url", "")
                    typ = child.get("type", "").lower()
                    if url.startswith(("https://", "http://")) and any(x in typ or x in url.lower() for x in ("vtt", "srt", "plain", "text")):
                        out[key] = url
                        break
    except ET.ParseError:
        pass
    return out


def parse_publication_date(value: str) -> dt.datetime | None:
    if not value:
        return None
    try:
        obj = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            obj = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if obj.tzinfo is None:
        obj = obj.replace(tzinfo=dt.timezone.utc)
    return obj.astimezone(dt.timezone.utc)


def child_text(element, tag: str) -> str:
    """Read RSS or Atom child regardless of its namespace."""
    for c in element:
        if c.tag.split('}')[-1] == tag:
            return (c.text or '').strip()
    return ''


def parse_rss_entries(xml: bytes) -> list[dict]:
    """Read ordinary RSS 2.0, Atom feeds, content:encoded and podcast:transcript."""
    root = ET.fromstring(xml)
    transcript_urls = podcast_transcript_urls(xml)
    results = []
    entries = root.findall('.//item')
    if not entries:
        entries = root.findall('.//{*}entry')
    for entry in entries:
        title = child_text(entry, 'title') or 'Untitled'
        link = child_text(entry, 'link')
        if not link:
            for c in entry:
                if c.tag.split('}')[-1] == 'link' and c.get('href') and c.get('rel', 'alternate') == 'alternate':
                    link = c.get('href', '')
                    break
        key = child_text(entry, 'guid') or child_text(entry, 'id') or link
        published = (child_text(entry, 'pubDate') or child_text(entry, 'published')
                     or child_text(entry, 'updated'))
        body = child_text(entry, 'encoded') or child_text(entry, 'content')
        summary = child_text(entry, 'description') or child_text(entry, 'summary')
        results.append({
            'title': title, 'link': link, 'key': key or title,
            'published': parse_publication_date(published),
            'body_html': body, 'summary_html': summary,
            'transcript_url': transcript_urls.get(key) or transcript_urls.get(link) or transcript_urls.get(title)
        })
    return results


def discover_rss(config: dict) -> list[dict]:
    candidates: list[dict] = []
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=config['lookback_days'])
    for source in config.get('sources', []):
        if not source.get('enabled'):
            continue
        url = source['feed_url']
        try:
            xml, _ = retrieve(url, 'application/rss+xml, application/xml, */*', max_bytes=5_000_000)
            feed_entries = parse_rss_entries(xml)
            log(f"RSS {source['name']}: {len(feed_entries)} entries")
            for entry in feed_entries:
                pub = entry['published']
                if pub and pub < cutoff:
                    continue
                title = entry['title']
                include = source.get('title_any') or []
                if include and not any(s.lower() in title.lower() for s in include):
                    continue
                link = entry['link']
                if not link:
                    continue
                key = str(entry['key'])
                candidates.append({
                    'id': hashlib.sha256((source['name'] + '|' + key).encode()).hexdigest()[:16],
                    'name': source['name'], 'title': title, 'url': link,
                    'published': pub.isoformat() if pub else '', 'type': 'rss',
                    'transcript_url': entry['transcript_url'],
                    'body_html': entry['body_html'],
                    'summary_html': entry['summary_html'],
                })
        except Exception as exc:
            log(f"WARN RSS unavailable: {source['name']}: {exc}")
    return candidates


def discover_manual() -> list[dict]:
    found = []
    INBOX.mkdir(exist_ok=True)
    for p in sorted(INBOX.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_file() or p.name.startswith("_") or p.suffix.lower() not in (".txt", ".md", ".vtt"):
            continue
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
        head = raw[:2000]
        title = re.search(r"(?m)^TITLE:\s*(.+)$", head)
        link = re.search(r"(?m)^SOURCE_URL:\s*(\S+)", head)
        # Many user-supplied transcripts start with a plain episode title, not TITLE:.
        first_line = raw.lstrip('\ufeff').splitlines()[0].strip() if raw.strip() else ''
        inferred_title = first_line if first_line and len(first_line) <= 180 and not first_line.startswith(('>>', '[', 'http')) else p.stem
        found.append({
            "id": hashlib.sha256(("manual|" + p.name + "|" + hashlib.sha256(raw.encode()).hexdigest()).encode()).hexdigest()[:16],
            "name": "manual_inbox", "title": title.group(1).strip() if title else inferred_title,
            "url": link.group(1).strip() if link else "",
            "published": "", "type": "manual", "path": str(p),
        })
    return found


def discover_auto() -> list[dict]:
    """Read validated auto-collected transcripts with their original metadata.

    Auto collector is independent of the LLM and does not mark episodes processed.
    """
    found = []
    if not AUTO_INBOX.exists():
        return found
    for meta_path in sorted(AUTO_INBOX.glob("*.json")):
        try:
            meta = load_json(meta_path)
            if not isinstance(meta, dict) or meta.get("status") != "transcript_ready":
                continue
            digest = meta_path.stem
            path = AUTO_INBOX / f"{digest}.txt"
            if not path.is_file():
                continue
            found.append({
                "id": digest,
                "name": str(meta["source"]),
                "title": str(meta["title"]),
                "url": str(meta["url"]),
                "published": str(meta.get("published", "")),
                "type": "auto", "path": str(path),
            })
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            log(f"WARN invalid auto metadata {meta_path.name}: {exc}")
    return found


def get_text(candidate: dict) -> str:
    if candidate["type"] in ("manual", "auto"):
        path = Path(candidate["path"])
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        return clean_vtt(text) if path.suffix.lower() == ".vtt" else text
    if candidate.get("transcript_url"):
        raw, ctype = retrieve(candidate["transcript_url"], max_bytes=10_000_000)
        text = raw.decode("utf-8-sig", errors="replace")
        if ".vtt" in candidate["transcript_url"] or "vtt" in ctype:
            return clean_vtt(text)
        if "html" in ctype:
            return clean_html(text)
        return text
    if candidate.get("body_html"):
        body = clean_html(candidate["body_html"])
        if len(body) >= 1200:
            return body
    raw, content_type = retrieve(candidate["url"], max_bytes=10_000_000)
    if "html" not in content_type.lower() and not candidate["url"].endswith(".txt"):
        raise ValueError("No readable published transcript. Put a .txt/.md/.vtt transcript into inbox/.")
    return clean_html(raw.decode("utf-8-sig", errors="replace"))


def split_chunks(text: str, chunk_chars: int, max_chunks: int) -> list[str]:
    """Chunk by paragraph; never silently drop part of the source."""
    chunks: list[str] = []
    current = ""
    for paragraph in re.split(r"\n\s*\n", text):
        if not paragraph.strip():
            continue
        # Long single paragraphs are split, never removed.
        pieces = [paragraph[i:i + chunk_chars] for i in range(0, len(paragraph), chunk_chars)]
        for piece in pieces:
            if current and len(current) + len(piece) + 2 > chunk_chars:
                chunks.append(current)
                current = ""
            if len(piece) > chunk_chars:
                raise AssertionError("Chunk oversized")
            current = f"{current}\n\n{piece}" if current else piece
    if current:
        chunks.append(current)
    if len(chunks) > max_chunks:
        raise ValueError(f"Transcript too long ({len(chunks)} chunks): raise max_chunks or use licensed shorter source")
    return chunks


def opencode_executable() -> str:
    native = shutil.which("opencode.exe") if os.name == "nt" else None
    if native:
        return native
    exe = shutil.which("opencode.cmd") if os.name == "nt" else None
    if exe:
        native = Path(exe).parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
        if native.is_file():
            return str(native)
    exe = exe or shutil.which("opencode")
    if not exe:
        raise FileNotFoundError("OpenCode CLI not found in PATH. Try: opencode --version")
    return exe


def prepare_opencode_cwd() -> Path:
    """Return an isolated working directory outside ROOT so project AGENTS.md never leaks into LLM calls."""
    runner = Path(tempfile.gettempdir()) / "InterviewDigest_opencode_runner"
    runner.mkdir(parents=True, exist_ok=True)
    src_cfg = ROOT / "opencode.json"
    dst_cfg = runner / "opencode.json"
    if src_cfg.is_file():
        desired = src_cfg.read_text(encoding="utf-8")
        if not dst_cfg.is_file() or dst_cfg.read_text(encoding="utf-8", errors="replace") != desired:
            storage.atomic_write_text(dst_cfg, desired)
    leaked_agents = runner / "AGENTS.md"
    if leaked_agents.exists():
        leaked_agents.unlink()
    return runner


_LAST_USAGE_EVENTS: list[dict] = []


def reset_usage_log() -> None:
    _LAST_USAGE_EVENTS.clear()


def pop_usage_summary() -> dict:
    if not _LAST_USAGE_EVENTS:
        return {}
    total_in = sum(int(e.get("input_tokens", 0) or 0) for e in _LAST_USAGE_EVENTS)
    total_out = sum(int(e.get("output_tokens", 0) or 0) for e in _LAST_USAGE_EVENTS)
    total_cost = round(sum(float(e.get("cost_usd", 0.0) or 0.0) for e in _LAST_USAGE_EVENTS), 6)
    calls = list(_LAST_USAGE_EVENTS)
    _LAST_USAGE_EVENTS.clear()
    summary = {"calls": len(calls), "input_tokens": total_in, "output_tokens": total_out}
    if total_cost > 0:
        summary["cost_usd"] = total_cost
    return summary


def _extract_event_usage(event: dict) -> dict | None:
    containers = []
    if isinstance(event.get("part"), dict):
        containers.append(event["part"])
    containers.append(event)
    in_tok = 0
    out_tok = 0
    cost = 0.0
    found = False
    for box in containers:
        tokens = box.get("tokens") or box.get("usage")
        if isinstance(tokens, dict):
            i = tokens.get("input") or tokens.get("input_tokens") or tokens.get("prompt_tokens") or 0
            o = tokens.get("output") or tokens.get("output_tokens") or tokens.get("completion_tokens") or 0
            if isinstance(i, (int, float)) and i > 0:
                in_tok = max(in_tok, int(i))
                found = True
            if isinstance(o, (int, float)) and o > 0:
                out_tok = max(out_tok, int(o))
                found = True
        c = box.get("cost") if box.get("cost") is not None else box.get("cost_usd")
        if isinstance(c, (int, float)) and c > 0:
            cost = max(cost, float(c))
            found = True
    if not found:
        return None
    return {"input_tokens": in_tok, "output_tokens": out_tok, "cost_usd": cost}


def opencode_run(textfile: Path, prompt: str, model: str, tag: str) -> str:
    executable = opencode_executable()
    if Path(executable).suffix.lower() in (".cmd", ".bat") and "\n" in prompt:
        raise RuntimeError("A native OpenCode executable is required on Windows: batch wrappers truncate multiline prompts")
    cmd = [executable, "run", "--model", model, "--format", "json",
           "--file", str(textfile.resolve()), "--title", f"InterviewDigest-{tag}", prompt]
    log(f"OpenCode {tag}: started")
    cp = subprocess.run(cmd, cwd=prepare_opencode_cwd(), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    if cp.returncode:
        raise RuntimeError(f"OpenCode returned {cp.returncode}: {cp.stderr[-1200:] or cp.stdout[-1200:]}")
    texts = []
    errors = []
    call_in = 0
    call_out = 0
    call_cost = 0.0
    has_usage = False
    for line in cp.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "text" and isinstance(event.get("part"), dict):
            value = event["part"].get("text")
            if isinstance(value, str):
                texts.append(value)
        if event.get("type") == "error":
            errors.append(str(event.get("error", "unknown")))
        usage = _extract_event_usage(event)
        if usage:
            has_usage = True
            call_in += usage["input_tokens"]
            call_out += usage["output_tokens"]
            call_cost += usage["cost_usd"]
    if errors:
        raise RuntimeError("OpenCode events: " + "; ".join(errors)[-900:])
    if has_usage:
        _LAST_USAGE_EVENTS.append({
            "tag": tag, "model": model,
            "input_tokens": call_in, "output_tokens": call_out,
            "cost_usd": round(call_cost, 6),
        })
        log(f"OpenCode {tag}: usage input={call_in}, output={call_out}, cost=${call_cost:.5f}")
    result = "\n".join(texts).strip()
    if not result:
        raise ValueError("OpenCode returned no text events. Check model access and logs.")
    return result


def source_header(item: dict) -> str:
    return f"节目来源：{item['name']}\n标题：{item['title']}\n原始链接：{item['url'] or 'unknown'}\n发布时间：{item['published'] or 'unknown'}\n"


def summarize_chunk(chunk: str, item: dict, seq: int, total: int, model: str, temp: Path) -> str:
    """Only for transcripts too large for the full-source pass. Preserve opposing reasoning."""
    p = temp / f"chunk_{seq:02d}.txt"
    p.write_text(source_header(item) + f"\n原文第 {seq}/{total} 段：\n" + chunk, encoding="utf-8")
    prompt = (
        "你是访谈论证分析员。按原文对话顺序写中文高保真结构笔记，建议1800—3000汉字。"
        "必须逐项保留：讨论问题、双方不同立场、每一方的推理依据、数据与不确定性、条件与反驳、论证转折。"
        "遇到自动转录疑点，原样标注[转录待核实]，不可纠正成确定事实。"
        "人物身份如果不确定，就用发言者甲/乙。不要把整场节目当成多场访谈。"
        "保留每个重要论证的英文检索短语（不复制长篇原文）；不制造新的统计、出处或引语。"
        "直接输出笔记，不使用工具，不修改文件。"
    )
    return opencode_run(p, prompt, model, f"extract-{seq}")


def outline_prompt() -> str:
    return (
        "你是中文财经科技访谈资深编辑。附件是完整的英文节目转录，而非研究笔记。"
        "只根据附件建立中文编辑提纲（建议1500—2500汉字），不写成稿。"
        "首先确认这是一场节目还是多场独立访谈，并写明来源标题、主持/嘉宾身份的证据程度。"
        "按对谈推进顺序梳理3—5个主要议题。每个议题记录：主要观点、双方分歧、论据链、反驳、最重要的具体数字、"
        "最有价值的反直觉洞察、关键的英文检索短语。保留有意义的转折，不要仅列8条摘要。"
        "只要转录可能有误，记录为[待核实]，不要自作主张修正。"
        "不要调用工具、修改文件，不得添加外部事实，只输出编辑提纲。"
    )


def final_prompt() -> str:
    style = STYLE_GUIDE.read_text(encoding="utf-8").strip() if STYLE_GUIDE.exists() else ""
    style_block = ("\n【风格与排版指导：仅提供写作方式，绝不是事实来源】\n" + style[:14000] + "\n【结束】\n") if style else ""
    return (
        "你是擅长科技、商业、资本市场的中文深度编译编辑。附件包含【原始英文访谈原文】（可能附有结构导航），"
        "除为知名嘉宾/机构补充 1—2 句公开客观履历外，全部事实与观点均以原始英文访谈为唯一依据。\n"
        "本次输出采用《晚点 LatePost》式【高密度访谈精读笔记 + 近完整对话实录】三段式结构：\n"
        "1. 【# 标题】：受访者 / 节目名 + 最具锋芒的核心命题或问句。\n"
        "2. 【## 受访者介绍】（100—180字）：写清他是谁、当下所处位置与独特视角；允许为知名嘉宾/机构补充 1—2 句公开客观履历，"
        "但必须将所有补充的外部背景逐条写进 EDITOR_CHECK_MD 供人工核对；不知名嘉宾或无把握背景严格只写原文内容，绝不编造。\n"
        "3. 【## 核心精炼】（600—1000字速读区）：先用 1—2 句总领整场访谈主线与核心张力，再列 4—6 条高密度要点（`- **加粗核心判断**：2—3 句关键论据、数字或双方分歧`）。\n"
        "4. 【## 议题标题】（3—8个带观点的二级标题，展开近完整 Q&A 对话实录）：\n"
        "   - 节内直接采用原味 Q&A 对话体，如 `**主持人（或具体人名）**：提问/追问` 与 `**受访者（具体人名）**：第一人称回答`；\n"
        "   - 只删口播广告、无信息量寒暄与纯口癖，保留所有实质提问、完整推理链、具体案例、数字、反驳与交锋，绝不压扁成第三人称会议纪要；\n"
        "   - 长回答按逻辑拆成 80—150 字自然短段，关键判断句用 `**...**` 加粗；\n"
        "   - 每 1—2 个议题自然穿插 1 个金句高亮框（Markdown `> 锐利金句或核心洞见`），不要加「观点摘录（编者意译）：」标签，也不要把金句框堆在结尾。\n"
        "5. 【## 结语】与【## 来源与说明】：简短收束留白，末尾固定 4 行（节目、原标题、原始链接、编译整理说明）。\n"
        "【写作与排版红线】：\n"
        "- 严禁在 WECHAT_MD 正文里写「未独立核实」「更适合作为受访者描述」「访谈未展开」「止于方向性描述」「待核实」等审稿免责句，"
        "也不要重复「笔记称」「据称」「材料显示」；所有转录疑点、数字口径、人名拼写、补充履历与版权边界一律写入 EDITOR_CHECK_MD。\n"
        "- 全篇使用成熟自然的中文与全角标点，中文与英文/数字间留半角空格，统一使用直角引号「」或规范中文双引号，不混用。\n"
        "- 全文只有一个一级标题 `# `，其余章节使用 `## `；不要调用工具或修改文件。\n"
        + style_block +
        "严格仅按以下两个分隔标记返回内容，不要代码围栏、JSON或额外说明：\n"
        "<<<WECHAT_MD>>>\n"
        "# 受访者或节目名：核心问题或锋利判断\n\n"
        "## 受访者介绍\n\n"
        "100—180字介绍他是谁、代表作/机构以及为何值得读。\n\n"
        "## 核心精炼\n\n"
        "1—2句总领整场对谈主线与核心张力。\n\n"
        "- **加粗核心判断**：2—3句关键论据、数字或双方分歧。\n"
        "- **加粗核心判断**：...\n\n"
        "## 议题一：有观点的二级标题\n\n"
        "**主持人**：还原有锋芒的提问？\n\n"
        "**受访者**：第一人称回答，拆成80—150字短段，**关键句加粗**。\n\n"
        "> 原汁原味的锐利金句或核心洞见\n\n"
        "## 议题二：后续议题（按原文推进覆盖完整对话）\n\n...\n\n"
        "## 结语\n\n简短收束，指出留下的关键变量或悬念。\n\n"
        "## 来源与说明\n\n"
        "节目：...\n\n原标题：...\n\n来源链接：...\n\n说明：根据公开英文访谈编译整理，部分背景信息与译法请以原始节目为准。\n"
        "<<<END_WECHAT_MD>>>\n"
        "<<<EDITOR_CHECK_MD>>>\n"
        "## 编辑复核（仅供内部，不是文章）\n"
        "- 补充履历核对：列出所有从原文外补充的嘉宾/机构客观背景；\n"
        "- 转录疑点核对：人名、数字、日期和明显矛盾信息，附能定位的英文关键词；\n"
        "- 观点归属与版权核查：核对发言归属、分歧表述、来源链接与版权边界。\n"
        "<<<END_EDITOR_CHECK_MD>>>\n"
    )


_SAFE_IMG_FILE_RE = re.compile(r"^[a-z0-9_-]+\.(?:png|jpg|jpeg|webp)$")
_EXCLUDED_IMG_HEADINGS = frozenset({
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


def _heading_norm_key(text: str) -> str:
    return re.sub(r"[\s:：，。！？、,.\-—]+", "", str(text or "")).casefold()


def _build_figure_html(slot: dict) -> str:
    file_name = str(slot.get("file") or "").strip()
    if not _SAFE_IMG_FILE_RE.fullmatch(file_name):
        return ""
    slot_id = re.sub(r"[^a-z0-9_-]", "", str(slot.get("id") or "image").lower()) or "image"
    caption = str(slot.get("caption") or "").strip()
    alt_text = html_escape(caption or str(slot.get("label") or "公众号配图"), quote=True)
    cap_html = (
        f'<figcaption style="font-size:13px;line-height:1.65;color:#8C8C8C;margin-top:8px;">'
        f'{html_escape(caption)}</figcaption>'
        if caption else ""
    )
    return (
        f'<figure data-slot="{html_escape(slot_id, quote=True)}" '
        f'style="margin:24px 0 28px 0;text-align:center;">'
        f'<img src="images/{html_escape(file_name, quote=True)}" alt="{alt_text}" '
        f'style="width:100%;max-width:100%;height:auto;display:block;border-radius:6px;border:1px solid #ECE8E1;">'
        f'{cap_html}</figure>'
    )


def _insert_after_heading_first_para(heading_tag, figure_soup) -> None:
    anchor = heading_tag
    nxt = heading_tag.find_next_sibling()
    if nxt is not None and nxt.name == "p":
        anchor = nxt
    anchor.insert_after(figure_soup)


_QA_QUESTION_SPEAKER_RE = re.compile(
    r"^(?:主持人|主持|记者|主播|编者|访谈者|提问|追问|晚点(?:LatePost)?|问)"
    r"|(?:^(?:host|interviewer|moderator|q\d*)$)",
    re.I,
)


def _collect_section_siblings(h2_tag) -> list:
    """Collect all direct sibling nodes after `h2_tag` up to the next <h2>."""
    nodes = []
    cur = h2_tag.next_sibling
    while cur is not None:
        if getattr(cur, "name", None) == "h2":
            break
        nxt = cur.next_sibling
        nodes.append(cur)
        cur = nxt
    return nodes


def _wrap_h2_section(soup: BeautifulSoup, h2_tag, card_kind: str, section_style: str) -> tuple[object | None, list]:
    """Wrap sibling elements of a section heading into a styled <section>."""
    siblings = _collect_section_siblings(h2_tag)
    meaningful = [n for n in siblings if getattr(n, "name", None) or str(n).strip()]
    if not meaningful:
        return None, []
    wrapper = soup.new_tag("section", attrs={"data-card": card_kind, "style": section_style})
    h2_tag.insert_after(wrapper)
    for node in siblings:
        wrapper.append(node)
    return wrapper, meaningful


def _classify_qa_paragraph(p_tag) -> tuple[str | None, object | None]:
    """Identify speaker-prefixed Q&A paragraphs (`question` / `answer`) cleanly."""
    if p_tag.parent is None or p_tag.parent.name in ("blockquote", "section", "li"):
        return None, None
    first_child = None
    for child in p_tag.contents:
        if getattr(child, "name", None) or str(child).strip():
            first_child = child
            break
    if first_child is None or getattr(first_child, "name", None) != "strong":
        return None, None
    speaker_raw = first_child.get_text(" ", strip=True).strip()
    if not speaker_raw:
        return None, None
    has_colon_inside = speaker_raw.endswith((":", "："))
    next_text = ""
    nxt = first_child.next_sibling
    while nxt is not None and not getattr(nxt, "name", None) and not str(nxt):
        nxt = nxt.next_sibling
    if nxt is not None and not getattr(nxt, "name", None):
        next_text = str(nxt).lstrip()
    has_colon_after = next_text.startswith((":", "："))
    if not (has_colon_inside or has_colon_after):
        return None, None
    speaker_name = speaker_raw.rstrip(":：").strip()
    if not (1 <= len(speaker_name) <= 32):
        return None, None
    full_text = p_tag.get_text(" ", strip=True).strip()
    is_question = bool(
        _QA_QUESTION_SPEAKER_RE.search(speaker_name)
        or (full_text.endswith(("？", "?")) and len(full_text) <= 180)
    )
    return ("question" if is_question else "answer"), first_child


def render_wechat_html(markdown_text: str, item: dict | None = None, images: list[dict] | None = None) -> str:
    """Create a standalone WeChat-like preview using safe, inline-styled HTML.

    This is an editable local preview, not a guarantee of pixel-identical WeChat rendering.
    No third-party branding, copied photographs, or fabricated metadata are included.
    """
    import mistune
    markdown_text, _ = normalize_article_structure(markdown_text)
    body_html = mistune.create_markdown(escape=True)(markdown_text)
    soup = BeautifulSoup(body_html, "html.parser")
    for tag in soup.find_all(True):
        if tag.name == 'h1':
            tag['style'] = ('font-size:24px;line-height:1.45;font-weight:700;color:#141414;'
                            'margin:4px 0 12px 0;letter-spacing:.2px;')
        elif tag.name == 'h2':
            tag['style'] = ('font-size:20px;line-height:1.5;font-weight:700;color:#151515;'
                            'border-left:5px solid #D84B38;padding-left:13px;'
                            'margin:38px 0 16px 0;')
        elif tag.name == 'h3':
            tag['style'] = ('font-size:17.5px;line-height:1.55;font-weight:700;color:#151515;'
                            'margin:24px 0 12px 0;')
        elif tag.name == 'p':
            tag['style'] = ('font-size:16px;line-height:1.95;color:#222222;'
                            'margin:0 0 16px 0;letter-spacing:.15px;')
        elif tag.name == 'strong':
            tag['style'] = 'font-weight:700;color:#141414;'
        elif tag.name == 'a':
            href = tag.get('href', '')
            if not href.startswith(('https://', 'http://')):
                tag.unwrap()
            else:
                tag['style'] = 'color:#5677a5;text-decoration:none;'
                tag['rel'] = 'noopener noreferrer'
        elif tag.name == 'blockquote':
            tag['style'] = ('background:#F4F1EC;border-left:4px solid #D84B38;padding:16px 18px;'
                            'margin:22px 0 26px 0;border-radius:0 6px 6px 0;')
        elif tag.name in ('ul', 'ol'):
            tag['style'] = 'margin:6px 0 18px 20px;padding:0;color:#222222;'
        elif tag.name == 'li':
            tag['style'] = 'font-size:15.5px;line-height:1.85;margin:0 0 10px 0;'
        elif tag.name == 'hr':
            tag['style'] = 'border:0;border-top:1px solid #E7E4DF;margin:32px 0;'

    for quote in soup.find_all('blockquote'):
        for p in quote.find_all('p'):
            p['style'] = 'font-size:15.5px;line-height:1.9;color:#1E1E1E;margin:0 0 10px 0;'
        for p in quote.find_all('p', recursive=False)[-1:]:
            p['style'] = p.get('style', '').replace('margin:0 0 10px 0;', 'margin:0;')

    # Card styling for profile/editor intro, key takeaways summary, and quiet source footer.
    compact_h2_style = ('font-size:18px;line-height:1.5;font-weight:700;color:#151515;'
                        'border-left:5px solid #D84B38;padding-left:12px;margin:24px 0 12px 0;')
    all_h2 = soup.find_all('h2')
    has_dialogue_h2 = any(
        h.get_text(' ', strip=True).strip() not in _EXCLUDED_IMG_HEADINGS
        for h in all_h2
    )
    for header in all_h2:
        title_txt = header.get_text(' ', strip=True).strip()
        if title_txt in ('受访者介绍', '编者按'):
            header['style'] = compact_h2_style
            card, _ = _wrap_h2_section(
                soup,
                header,
                'profile',
                'background:#F4F1EC;border-left:3px solid #D84B38;'
                'border-radius:0 8px 8px 0;padding:16px 18px;margin:0 0 26px 0;',
            )
            if card is not None:
                ps = card.find_all('p')
                for p in ps:
                    p['style'] = 'font-size:15px;line-height:1.85;color:#2E2E2E;margin:0 0 10px 0;'
                if ps:
                    ps[-1]['style'] = ps[-1]['style'].replace('margin:0 0 10px 0;', 'margin:0;')
        elif title_txt == '核心精炼':
            header['style'] = compact_h2_style
            card, _ = _wrap_h2_section(
                soup,
                header,
                'summary',
                'background:#F8F7F4;border:1px solid #EAE6DE;border-radius:8px;'
                'padding:18px 20px;margin:0 0 28px 0;',
            )
            if card is not None:
                for p in card.find_all('p'):
                    p['style'] = 'font-size:15.5px;line-height:1.85;color:#1F1F1F;margin:0 0 12px 0;'
                for lst in card.find_all(['ul', 'ol']):
                    lst['style'] = 'margin:6px 0 0 18px;padding:0;color:#262626;'
                lis = card.find_all('li')
                for li in lis:
                    li['style'] = 'font-size:15px;line-height:1.85;color:#262626;margin:0 0 11px 0;'
                if lis:
                    lis[-1]['style'] = lis[-1]['style'].replace('margin:0 0 11px 0;', 'margin:0;')
                elif card.find_all('p'):
                    last_p = card.find_all('p')[-1]
                    last_p['style'] = last_p['style'].replace('margin:0 0 12px 0;', 'margin:0;')
                if has_dialogue_h2:
                    divider = BeautifulSoup(
                        '<div data-role="dialogue-divider" style="display:flex;align-items:center;gap:12px;'
                        'margin:34px 0 6px 0;color:#8C8C8C;font-size:12px;letter-spacing:2px;">'
                        '<span style="flex:1;height:1px;background:#E6E2DA;"></span>'
                        '<span>完整对话实录</span>'
                        '<span style="flex:1;height:1px;background:#E6E2DA;"></span>'
                        '</div>',
                        'html.parser',
                    )
                    card.insert_after(divider)
        elif title_txt == '来源与说明':
            header['style'] = ('font-size:15px;line-height:1.5;font-weight:700;color:#666666;'
                               'border-left:4px solid #C8C2B8;padding-left:10px;margin:36px 0 12px 0;')
            card, _ = _wrap_h2_section(
                soup,
                header,
                'source',
                'border-top:1px solid #E7E4DF;padding-top:12px;margin-top:4px;'
                'color:#737373;font-size:13.5px;line-height:1.8;',
            )
            if card is not None:
                ps = card.find_all('p')
                for p in ps:
                    p['style'] = 'font-size:13.5px;line-height:1.8;color:#737373;margin:0 0 6px 0;'
                if ps:
                    ps[-1]['style'] = ps[-1]['style'].replace('margin:0 0 6px 0;', 'margin:0;')

    # Visual Q&A styling for dialogue paragraphs outside cards and blockquotes.
    for p in soup.find_all('p'):
        qa_kind, speaker_tag = _classify_qa_paragraph(p)
        if qa_kind == 'question':
            p['data-qa'] = 'question'
            p['style'] = ('font-size:16px;line-height:1.85;font-weight:700;color:#141414;'
                          'background:#FAF8F5;border-left:3px solid #D84B38;padding:10px 14px;'
                          'border-radius:0 6px 6px 0;margin:24px 0 12px 0;')
            if speaker_tag is not None:
                speaker_tag['style'] = 'font-weight:700;color:#B83B2A;'
        elif qa_kind == 'answer':
            p['data-qa'] = 'answer'
            if speaker_tag is not None:
                speaker_tag['style'] = 'font-weight:700;color:#9E3526;'

    item = item or {}
    meta_parts = ['访谈精读']
    if item.get('name') and str(item['name']).lower() not in ('manual_inbox', '待核对来源'):
        meta_parts.append(str(item['name']))
    if item.get('published'):
        # Publication date is data from original source, never the user's WeChat publish time.
        meta_parts.append(str(item['published'])[:10])
    meta = html_escape('  ·  '.join(meta_parts))
    wrapper = (f'<p style="font-size:12px;line-height:1.7;color:#A3A3A3;margin:0 0 22px 0;">'
               f'{meta}</p>')
    meta_node = BeautifulSoup(wrapper, 'html.parser').find('p')
    # Insert metadata immediately after the first h1. No image is inserted without permission.
    first_h1 = soup.find('h1')
    if first_h1:
        first_h1.insert_after(meta_node)
    else:
        soup.insert(0, meta_node)
    if images:
        h2_tags = soup.find_all('h2')
        content_h2s = [
            tag for tag in h2_tags
            if tag.get_text(' ', strip=True).strip() not in _EXCLUDED_IMG_HEADINGS
        ]
        fallback_idx = 0
        for slot in images:
            if not isinstance(slot, dict):
                continue
            fig_html = _build_figure_html(slot)
            if not fig_html:
                continue
            fig_node = BeautifulSoup(fig_html, 'html.parser')
            role = str(slot.get('role') or 'inline').lower()
            if role == 'cover':
                meta_node.insert_after(fig_node)
                continue
            target_text = str(slot.get('after_heading') or '').strip()
            target_tag = None
            if target_text:
                target_tag = next(
                    (tag for tag in h2_tags if tag.get_text(' ', strip=True).strip() == target_text),
                    None,
                )
                if target_tag is None:
                    norm_target = _heading_norm_key(target_text)
                    target_tag = next(
                        (tag for tag in h2_tags if _heading_norm_key(tag.get_text(' ', strip=True)) == norm_target),
                        None,
                    )
            if target_tag is None and content_h2s:
                target_tag = content_h2s[fallback_idx % len(content_h2s)]
                fallback_idx += 1
            if target_tag is not None:
                _insert_after_heading_first_para(target_tag, fig_node)
            else:
                soup.append(fig_node)
    content = str(soup)
    return ("<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>公众号中文稿排版预览（待审核）</title></head>"
            "<body style=\"background:#fff;margin:0;padding:28px 18px;\">"
            "<article style=\"max-width:690px;margin:auto;font-family:'Microsoft YaHei',"
            "'PingFang SC',Arial,sans-serif;\">" + content + "</article></body></html>\n")

def _clean_model_markdown(body: str) -> str:
    """Remove standalone markdown fences / prefatory chatter, not actual article content."""
    body = body.strip().lstrip("\ufeff")
    fence = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*?)\n```", body, flags=re.I | re.S)
    if fence:
        body = fence.group(1).strip()
    return body


def _is_article_markdown(body: str) -> bool:
    """Conservative guard: never turn arbitrary errors or chat into a purported article."""
    if len(body) < 400:
        return False
    if len(re.findall(r"(?m)^\s*#{1,3}\s+\S", body)) < 2:
        return False
    if len(re.findall(r"[\u4e00-\u9fff]", body)) < 100:
        return False
    return True


def separate_editorial_appendix(article: str) -> tuple[str, str]:
    """Separate internal review appendices, including headings with subtitles.

    Examples: '## 编辑复核：重要转录疑点', '# 发布前检查（内部）'.
    """
    english_heading = re.search(
        r'(?mi)^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*|__|`)?EDITOR_CHECK_MD(?:\*\*|__|`)?[ \t]*$',
        article,
    )
    heading = re.search(
        r'(?m)^\s*#{1,6}\s*(?:编辑(?:复核|核查)|发布前(?:编辑)?(?:复核|检查)|内部(?:事实)?核查|事实核查清单|待核实事项)'
        r'(?:\s*(?:清单|待办))?(?:\s*[：:（(—\-].*)?\s*$',
        article,
    )
    if english_heading and (not heading or english_heading.start() < heading.start()):
        heading = english_heading
    if not heading:
        return article, ''
    body = article[:heading.start()].rstrip()
    body = re.sub(r'(?:\n\s*(?:---|___|\*\*\*)\s*)+$', '', body).rstrip()
    return body + '\n', article[heading.start():].strip() + '\n'


def normalize_article_structure(article: str) -> tuple[str, str]:
    """Correct formatting deterministically without inventing new interview claims.

    - Remove internal editor checklists.
    - Reserve level-1 heading for the article title.
    - If no editor introduction is present, reuse the article's existing opening
      paragraph as its editorial introduction, without generating new content.
    """
    article, internal = separate_editorial_appendix(article)
    headings = list(re.finditer(r'(?m)^#\s+\S', article))
    if len(headings) > 1:
        for m in reversed(headings[1:]):
            article = article[:m.start()] + '#' + article[m.start():]
    if not re.search(r'(?m)^#{2,3}\s*(?:受访者介绍|编者按)(?:\s|$)', article):
        m = re.match(r'(?s)\A(#[^\n]+\n+)(.*)\Z', article.strip())
        if m:
            title, rest = m.groups()
            para = re.match(r'(?s)\A([^\n#>][^\n]*)(?:\n\n|\Z)', rest)
            if para and 55 <= len(para.group(1).strip()) <= 900:
                body = para.group(1).strip()
                tail = rest[para.end():].lstrip('\n')
                article = title + '## 编者按\n\n' + body + '\n\n' + tail
    return article.rstrip() + '\n', internal


def parse_outputs(raw: str) -> dict[str, str]:
    """Parse a compliant response; also accept complete Markdown with missing markers.

    Missing editor checklist is explicitly flagged rather than fabricated. Truncated,
    error-only and unstructured responses remain in _needs_attention for inspection.
    """
    result: dict[str, str] = {}
    for key, (start, end) in MARKERS.items():
        m = re.search(re.escape(start) + r"\s*(.*?)\s*" + re.escape(end), raw, flags=re.DOTALL)
        if m and len(m.group(1).strip()) >= 30:
            result[key] = _clean_model_markdown(m.group(1).strip()) + "\n"

    if 'wechat' not in result:
        # If the model omitted a closing marker, recover only up to another marker.
        start_tag, _ = MARKERS['wechat']
        pos = raw.find(start_tag)
        if pos >= 0:
            candidate = raw[pos + len(start_tag):]
            for marker in (MARKERS['qc'][0], MARKERS['qc'][1], MARKERS['wechat'][1]):
                if marker in candidate:
                    candidate = candidate.split(marker, 1)[0]
            candidate = _clean_model_markdown(candidate)
        else:
            # Model may return well-formed Markdown without any specified marker.
            candidate = raw
            for marker in (MARKERS['qc'][0], MARKERS['wechat'][1]):
                if marker in candidate:
                    candidate = candidate.split(marker, 1)[0]
            # Begin at the article heading, excluding preamble if present.
            heading = re.search(r"(?m)^#\s+[^\n]+", candidate)
            if heading:
                candidate = candidate[heading.start():]
            candidate = _clean_model_markdown(candidate)
        if _is_article_markdown(candidate):
            result['wechat'] = candidate + "\n"
        else:
            raise ValueError("Model response did not contain a complete Markdown article; check saved _raw_response.txt")

    # The HTML renderer must never receive internal edit/review notes.
    clean_wechat, extra_qc = normalize_article_structure(result['wechat'])
    if len(clean_wechat) >= 400:
        result['wechat'] = clean_wechat
        if extra_qc:
            result['qc'] = (result.get('qc', '').rstrip() + '\n\n' + extra_qc).strip() + '\n'

    if 'qc' not in result:
        result['qc'] = (
            "## 编辑复核（自动补充待办）\n\n"
            "- 模型没有按约定返回完整复核清单，此文件是待办提醒，不代表已核实。\n"
            "- 人工复核嘉宾身份、组织、日期、数字及其原始来源。\n"
            "- 核对所有摘录是否为编者意译；直接引述须逐字比对原文。\n"
            "- 检查授权、翻译转载许可、图片使用权限和原文链接。\n"
        )
    return result


def save_article_outputs(item: dict, cfg: dict, sections: dict[str, str], *, source_meta: dict | None = None) -> Path:
    """Single writer used by normal and offline recovery paths."""
    today = dt.datetime.now().strftime("%Y-%m-%d")
    dest = OUTPUT / today / item['id']
    dest.mkdir(parents=True, exist_ok=True)
    (dest / 'wechat.md').write_text(sections['wechat'], encoding='utf-8')
    (dest / 'wechat.html').write_text(render_wechat_html(sections['wechat'], item), encoding='utf-8')
    (dest / 'editor_check.md').write_text(sections['qc'], encoding='utf-8')
    meta = {k: v for k, v in item.items() if k not in ('body_html', 'summary_html')}
    meta.update({'generated_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                 'model': cfg['model'], 'status': 'requires_human_review_not_published',
                 'generation_scope': 'wechat_only'})
    usage_summary = pop_usage_summary()
    if usage_summary:
        meta['llm_usage'] = usage_summary
    if source_meta:
        meta.update(source_meta)
    save_json(dest / 'source.json', meta)
    return dest


def recover_raw_responses(cfg: dict) -> int:
    """Convert existing eligible raw response TXT files without another model call."""
    error_dir = OUTPUT / '_needs_attention'
    files = sorted(error_dir.glob('*_raw_response.txt')) if error_dir.exists() else []
    if not files:
        log('No saved raw responses in output/_needs_attention')
        return 0
    manual = {x['id']: x for x in discover_manual()}
    state = load_json(STATE, {'done': {}})
    recovered = 0
    for file in files:
        article_id = file.name.removesuffix('_raw_response.txt')
        try:
            sections = parse_outputs(file.read_text(encoding='utf-8-sig', errors='replace'))
        except ValueError as exc:
            log(f'REQUIRES ATTENTION: {file.name} -> {exc}')
            continue
        item = manual.get(article_id) or {
            'id': article_id, 'name': '待核对来源', 'title': '待核对标题',
            'published': '', 'url': '', 'type': 'recovered_raw',
        }
        dest = save_article_outputs(item, cfg, sections, source_meta={
            'recovered_from_raw_response': str(file),
            'source_metadata_must_be_verified': article_id not in manual,
        })
        # Retain raw files for audit; stop duplicate attempts on the same item.
        def _mark_recovered(cur):
            cur.setdefault('done', {})[article_id] = {
                'title': item['title'], 'dir': str(dest),
                'at': dt.datetime.now(dt.timezone.utc).isoformat(),
                'recovered': True,
            }
        state = storage.update_json(STATE, _mark_recovered, default={'done': {}})
        log(f'RECOVERED: {dest}')
        recovered += 1
    log(f'Recovered {recovered}/{len(files)} raw responses. No model requests made.')
    return 0 if recovered == len(files) else 1


def process_one(item: dict, cfg: dict) -> Path:
    if cfg.get('_full_episode'):
        from editorial_v52 import process_full_episode
        return process_full_episode(item, cfg)
    if cfg.get("topic_first_enabled", False):
        from editorial_v52 import process_topics
        return process_topics(item, cfg)
    text = get_text(item)
    if len(text.strip()) < cfg["min_source_chars"]:
        raise ValueError(f"Source too short ({len(text)} chars): only an excerpt; needs transcript")
    model = cfg["model"]
    full_limit = int(cfg.get('max_direct_chars', 400000))
    with tempfile.TemporaryDirectory(prefix="interview_", dir=WORK) as folder:
        temp = Path(folder)
        if len(text) <= full_limit:
            # V5 critical change: keep 100% of the original transcript in final drafting.
            original = temp / 'original_transcript.txt'
            original.write_text(source_header(item) + "\n【完整英文原始访谈 / FULL TRANSCRIPT】\n" + text, encoding='utf-8')
            log(f"FULL TRANSCRIPT mode: {len(text)} chars; no 900-character chunk summaries")
            outline = opencode_run(original, outline_prompt(), model, 'editorial-outline')
            source_file = temp / 'editor_input.txt'
            source_file.write_text(
                source_header(item) + "\n【完整英文原始访谈 / FULL TRANSCRIPT】\n" + text
                + "\n\n【结构提纲：仅作为导航，若冲突以英文原文为准】\n" + outline,
                encoding='utf-8')
            mode = 'full_transcript_plus_outline'
            chunks_count = 1
        else:
            # A clearly disclosed fallback; long sources still incur information loss.
            chunks = split_chunks(text, cfg["chunk_chars"], cfg["max_chunks"])
            log(f"WARNING: long transcript {len(text)} chars exceeds {full_limit}; using detailed chunk notes")
            notes = [summarize_chunk(chunk, item, idx, len(chunks), model, temp)
                     for idx, chunk in enumerate(chunks, 1)]
            source_file = temp / 'editor_input.txt'
            source_file.write_text(source_header(item) +
                "\n【重要：以下为英文原文的分段提取，不是完整原文。不要伪称逐段核对。】\n" +
                "\n\n".join(f"第{i}段：\n{note}" for i, note in enumerate(notes, 1)), encoding='utf-8')
            mode = 'detailed_chunks_no_original_in_final'
            chunks_count = len(chunks)
        raw = opencode_run(source_file, final_prompt(), model, 'wechat-draft')
        try:
            sections = parse_outputs(raw)
        except ValueError:
            error_dir = OUTPUT / "_needs_attention"
            error_dir.mkdir(parents=True, exist_ok=True)
            (error_dir / (item["id"] + "_raw_response.txt")).write_text(raw, encoding="utf-8")
            raise
    return save_article_outputs(item, cfg, sections, source_meta={
        'source_characters': len(text), 'chunk_count': chunks_count,
        'source_processing_mode': mode,
        'complete_original_provided_to_writer': mode == 'full_transcript_plus_outline',
        'long_source_fallback_warning': mode != 'full_transcript_plus_outline',
    })


def rerender_latest_article() -> int:
    """Repair the latest saved draft locally without calling a model or modifying state."""
    candidates = list(OUTPUT.glob('*/**/wechat.md')) if OUTPUT.exists() else []
    if not candidates:
        log('No existing output/**/wechat.md draft available to re-render')
        return 1
    source_file = max(candidates, key=lambda p: p.stat().st_mtime)
    dest = source_file.parent
    original = source_file.read_text(encoding='utf-8-sig')
    cleaned, extracted_qc = normalize_article_structure(original)
    if not _is_article_markdown(cleaned):
        log(f'Cannot safely re-render: incomplete article in {source_file}')
        return 1
    html_file = dest / 'wechat.html'
    md_backup = dest / 'wechat.before_v5_1.md'
    html_backup = dest / 'wechat.before_v5_1.html'
    if not md_backup.exists():
        md_backup.write_text(original, encoding='utf-8')
    if html_file.exists() and not html_backup.exists():
        html_backup.write_text(html_file.read_text(encoding='utf-8'), encoding='utf-8')
    meta = load_json(dest / 'source.json', {})
    item = {'name': meta.get('name', ''), 'published': meta.get('published', '')}
    source_file.write_text(cleaned, encoding='utf-8')
    html_file.write_text(render_wechat_html(cleaned, item), encoding='utf-8')
    if extracted_qc:
        qc_file = dest / 'editor_check.md'
        existing = qc_file.read_text(encoding='utf-8') if qc_file.exists() else ''
        if extracted_qc.strip() not in existing:
            qc_file.write_text(existing.rstrip() + '\n\n' + extracted_qc, encoding='utf-8')
    log(f'RE-RENDERED (zero model calls): {html_file}')
    log(f'Previous draft backups: {md_backup.name}, {html_backup.name}')
    return 0


def check(cfg: dict):
    log("Checking OpenCode")
    exe = opencode_executable()
    result = subprocess.run([exe, "models"], cwd=prepare_opencode_cwd(), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=75)
    if result.returncode:
        raise RuntimeError(result.stderr[-800:] or result.stdout[-800:])
    if cfg["model"] in result.stdout:
        log(f"OK: model is available: {cfg['model']}")
    else:
        log(f"WARNING: model is not in `opencode models`: {cfg['model']}. Select a free model shown in output and update config.json")
        for line in result.stdout.splitlines():
            if "free" in line.lower() or "deepseek" in line.lower():
                log("  " + line)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Check local OpenCode model catalog")
    parser.add_argument("--plan-only", action="store_true", help="Prepare topic plans only; no articles; does invoke model")
    parser.add_argument("--recover-plan", action="store_true", help="Recover saved topic-plan raw responses without any model call")
    parser.add_argument("--recover-topic", type=str, default="", help="Restore a saved focused draft t01 from raw response; zero model calls")
    parser.add_argument("--topic-ids", type=str, default="", help="Choose topic IDs e.g. t01,t03 (requires topic-first mode)")
    parser.add_argument('--full-episode', action='store_true', help='Explicitly approve a full-episode article for --episode-id')
    parser.add_argument("--auto-only", action="store_true", help="Process ONLY auto-collected full transcripts; used by daily task")
    parser.add_argument("--max-items", type=int, default=0, help="Temporary daily cap on model-generated drafts without changing config.json")
    parser.add_argument("--retry-auto", action="store_true", help="Retry previously failed auto candidates once; may incur a model call")
    parser.add_argument("--episode-id", type=str, default="", help="Select one episode ID, including previously processed episodes")
    parser.add_argument("--dry-run", action="store_true", help="Discover candidates, do not invoke LLM or modify state")
    parser.add_argument("--recover", action="store_true", help="Offline recovery of saved raw responses, no model call")
    parser.add_argument("--rerender", action="store_true", help="Reformat latest saved draft, no model calls")
    parser.add_argument("--force", action="store_true", help="Regenerate even if a cached plan or draft already exists")
    args = parser.parse_args()
    if args.full_episode and (not args.episode_id or args.topic_ids or args.plan_only or args.recover or args.recover_topic or args.recover_plan):
        parser.error('--full-episode requires --episode-id and cannot be combined with topic, plan or recovery modes')
    cfg = load_json(CONFIG)
    cfg['_full_episode'] = args.full_episode
    cfg['_force'] = args.force
    if args.max_items:
        cfg["max_items_per_run"] = max(1, min(args.max_items, 10))
    if args.topic_ids:
        cfg["_cli_topic_ids"] = [x.strip() for x in args.topic_ids.split(",") if x.strip()]
    if args.check:
        check(cfg)
        return 0
    if args.recover:
        return recover_raw_responses(cfg)
    if args.rerender:
        return rerender_latest_article()
    if args.recover_topic:
        from editorial_v52 import recover_focused_topic
        return recover_focused_topic(cfg, args.recover_topic, args.episode_id)
    WORK.mkdir(exist_ok=True)
    OUTPUT.mkdir(exist_ok=True)
    state = load_json(STATE, {"done": {}})
    processed = state.setdefault("done", {})
    candidates = discover_auto() if args.auto_only else (discover_manual() + discover_auto() + discover_rss(cfg))
    trashed = load_json(ROOT / 'dashboard_state.json', {}).get('trashed', {})
    candidates = [x for x in candidates if x['id'] not in trashed]
    if args.episode_id:
        candidates = [x for x in candidates if x["id"] == args.episode_id]
        if not candidates:
            log(f"No source found for --episode-id {args.episode_id}; source file must still be in inbox or RSS")
            return 1
    else:
        failures_held = state.setdefault("auto_failures_held", {})
        candidates = [x for x in candidates if x["id"] not in processed
                      and (args.retry_auto or x["type"] != "auto" or x["id"] not in failures_held)]
    # prioritise inbox, then newest RSS entries
    candidates.sort(key=lambda x: (1 if x["type"] == "manual" else 0, x["published"]), reverse=True)
    log(f"Unprocessed candidates: {len(candidates)}")
    if args.dry_run:
        for x in candidates[:20]:
            log(f"DRY-RUN [{x['type']}] ID={x['id']} {x['title']} | {x['url'] or x.get('path')}")
        return 0
    if args.recover_plan:
        from editorial_v52 import recover_saved_topic_plan
        failures = 0
        for item in candidates[:cfg.get("max_items_per_run", 2)]:
            try:
                recover_saved_topic_plan(item, cfg)
            except Exception as exc:
                failures += 1
                log(f"PLAN RECOVERY FAILED: {item['title']} -> {type(exc).__name__}: {exc}")
        log("Saved-plan recovery complete; no model requests made and no articles generated")
        return 1 if failures else 0
    if args.plan_only:
        if not cfg.get("topic_first_enabled", False):
            log("ERROR: --plan-only requires topic_first_enabled=true in config.json")
            return 1
        from editorial_v52 import plan_topics_only
        failures = 0
        for item in candidates[:cfg.get("max_items_per_run",2)]:
            try:
                plan_topics_only(item,cfg)
            except Exception as exc:
                failures += 1
                log(f"PLAN FAILED: {item['title']} -> {type(exc).__name__}: {exc}")
        log("Topic plan preview complete; no articles generated and no sources marked done")
        return 1 if failures else 0
    if any(item['type'] == 'auto' for item in candidates) and (
            not args.episode_id or (not args.full_episode and (not args.topic_ids or not cfg.get('topic_first_enabled')))):
        log('ERROR: auto-collected articles require an explicitly approved episode and topic; use the dashboard or --plan-only')
        return 1
    count = 0
    failures = 0
    for item in candidates:
        if count >= cfg.get("max_items_per_run", 2):
            break
        try:
            log(f"PROCESSING: {item['title']}")
            path = process_one(item, cfg)
            done_key = item["id"] + ('/full' if args.full_episode else '')
            def _mark_done(cur):
                cur.setdefault("done", {})[done_key] = {
                    "title": item["title"], "dir": str(path),
                    "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                }
                if item["type"] == "auto" and not args.full_episode:
                    cur.setdefault("auto_failures_held", {}).pop(item["id"], None)
            state = storage.update_json(STATE, _mark_done, default={"done": {}})
            processed = state.setdefault("done", {})
            log(f"READY FOR REVIEW: {path}")
            count += 1
        except Exception as exc:
            failures += 1
            if item["type"] == "auto" and not args.full_episode:
                # Hold failed automatic episodes for human review. Prevent an unattended
                # task from repeatedly spending tokens on the same malformed response.
                err_text = f"{type(exc).__name__}: {exc}"[:2000]
                def _mark_held(cur):
                    cur.setdefault("auto_failures_held", {})[item["id"]] = {
                        "title": item["title"], "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "error": err_text,
                    }
                state = storage.update_json(STATE, _mark_held, default={"done": {}})
                log("AUTO FAILURE HELD: will not retry unattended; use --retry-auto manually")
            log(f"SKIPPED / FAILED: {item['title']} -> {type(exc).__name__}: {exc}")
    log(f"Done. Generated {count} draft set(s), failures/skips {failures}. Never auto-posted.")
    return 0 if not failures or count else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        log(f"FATAL: {type(exc).__name__}: {exc}")
        sys.exit(1)
