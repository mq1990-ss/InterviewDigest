"""Local-only review dashboard for InterviewDigest.

No external services, passwords or API keys. OpenCode uses the official credentials
already stored for the current Windows account. Does not post to WeChat/X.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import base64
import datetime as dt
import hashlib
from html import escape as h
from http.cookiejar import MozillaCookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse, urlencode
import webbrowser
import zipfile

import requests

import storage
import dashboard_ui
import image_gen

ROOT = Path(__file__).resolve().parent
ASSET_ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 8876
FALLBACK_PORTS = tuple(range(18876, 18896))
PORT = DEFAULT_PORT
SECRET = secrets.token_urlsafe(30)
LOCK = threading.RLock()
ACTIVE = {'kind': '', 'episode_id': '', 'topic_id': '', 'slot_id': '', 'started_at': ''}
ACTIVE_PROC: subprocess.Popen | None = None
_ORIG_SUBPROCESS_RUN = subprocess.run
CANCEL_REQUESTED = False
TASK_QUEUE: list[dict] = []
MAX_QUEUE = 10
STATE_FILE = ROOT / 'dashboard_state.json'
ID = re.compile(r'^[0-9a-f]{16}$')
TOPIC = re.compile(r'^t\d{2}$')
IMG_FILE = re.compile(r'^[a-z0-9_-]+\.(?:png|jpg|jpeg|webp)$')
SLOT_ID = re.compile(r'^[a-z0-9_-]{1,32}$')

_ASSET_VER_CACHE: dict[str, tuple[int, int, str]] = {}
_MANUAL_CACHE: dict[str, tuple[int, int, str, str, dict]] = {}
_CHAR_COUNT_CACHE: dict[str, tuple[int, int, int]] = {}
_JSON_CACHE: dict[str, tuple[int, int, object]] = {}
_LOG_HEADER_CACHE: dict[str, tuple[int, int, str]] = {}


def invalidate_caches():
    """Clear in-memory mtime caches after local mutations."""
    _MANUAL_CACHE.clear()
    _CHAR_COUNT_CACHE.clear()
    _JSON_CACHE.clear()
    _LOG_HEADER_CACHE.clear()


def asset_version(filename: str) -> str:
    """Return a short cache-busting tag for a static asset under ASSET_ROOT."""
    path = ASSET_ROOT / filename
    try:
        st = path.stat()
    except OSError:
        return '1'
    key = str(path)
    cached = _ASSET_VER_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    ver = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
    _ASSET_VER_CACHE[key] = (st.st_mtime_ns, st.st_size, ver)
    return ver


def read_json(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else fallback
    except (OSError, ValueError):
        return fallback


def read_json_cached(path: Path, fallback):
    """Read immutable/low-churn metadata JSON using (mtime_ns, size) cache."""
    try:
        st = path.stat()
    except OSError:
        return fallback
    key = str(path)
    cached = _JSON_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    data = read_json(path, fallback)
    _JSON_CACHE[key] = (st.st_mtime_ns, st.st_size, data)
    return data


def get_state():
    return read_json(STATE_FILE, {})


def save_state(value):
    storage.atomic_write_json(STATE_FILE, value)


def update_state(mutator):
    with LOCK:
        return storage.update_json(STATE_FILE, mutator, default={})


def add_action(iid, action, topic='', message=''):
    def _mutate(st):
        st.setdefault('actions', {})[iid] = {
            'action': action, 'topic': topic, 'message': message[:400],
            'at': dt.datetime.now().astimezone().isoformat(timespec='seconds'),
        }
    update_state(_mutate)


def make_env():
    env = os.environ.copy()
    src = read_json(ROOT / 'auto_sources.json', {})
    proxy = src.get('proxy_url', 'http://127.0.0.1:7899')
    if proxy:
        env['HTTP_PROXY'] = env['HTTPS_PROXY'] = proxy
    env['NO_PROXY'] = 'localhost,127.0.0.1,::1'
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    if os.name == 'nt':
        extras = [
            str(Path(env.get('APPDATA', '')) / 'npm'),
            str(Path(env.get('LOCALAPPDATA', '')) / 'Microsoft' / 'WinGet' / 'Links'),
        ]
        valid = [p for p in extras if Path(p).is_dir()]
        if valid:
            env['PATH'] = os.pathsep.join(valid) + os.pathsep + env.get('PATH', '')
    return env


def _scan_episode_outputs(iid: str) -> tuple[Path | None, dict[str, Path]]:
    if not ID.fullmatch(iid):
        return None, {}
    out_dir = ROOT / 'output'
    if not out_dir.is_dir():
        return None, {}
    full_best: tuple[int, Path] | None = None
    topics: dict[str, tuple[int, Path]] = {}
    for p in out_dir.glob(f'20??-??-??/{iid}/*/wechat.html'):
        tid = p.parent.name
        try:
            mtime = p.stat().st_mtime_ns
        except OSError:
            continue
        if tid == 'full':
            if full_best is None or mtime > full_best[0]:
                full_best = (mtime, p)
        elif TOPIC.fullmatch(tid):
            if tid not in topics or mtime > topics[tid][0]:
                topics[tid] = (mtime, p)
    return (full_best[1] if full_best else None), {k: v[1] for k, v in sorted(topics.items())}


def latest_draft(iid, tid=None):
    if not ID.fullmatch(iid):
        return None
    if tid == 'full' or TOPIC.fullmatch(tid or ''):
        paths = list((ROOT / 'output').glob(f'20??-??-??/{iid}/{tid}/wechat.html'))
    else:
        paths = list((ROOT / 'output').glob(f'20??-??-??/{iid}/t??/wechat.html'))
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def all_topic_drafts(iid) -> dict[str, Path]:
    _, topics = _scan_episode_outputs(iid)
    return topics


def latest_check(iid, tid=None):
    draft = latest_draft(iid, tid)
    if not draft:
        return None
    chk = draft.parent / 'editor_check.md'
    return chk if chk.is_file() else None


def draft_usage_info(draft_path: Path | None) -> dict:
    if not draft_path:
        return {}
    meta = read_json_cached(draft_path.parent / 'source.json', {})
    usage = meta.get('llm_usage')
    if not isinstance(usage, dict):
        return {}
    in_t = int(usage.get('input_tokens', 0) or 0)
    out_t = int(usage.get('output_tokens', 0) or 0)
    cost = usage.get('cost_usd')
    return {
        'input_tokens': in_t,
        'output_tokens': out_t,
        'cost_usd': float(cost) if isinstance(cost, (int, float)) and cost > 0 else 0.0,
        'generated_at': str(meta.get('generated_at', '')),
        'model': str(meta.get('model', '')),
    }


def draft_usage_summary(draft_path: Path | None) -> str:
    info = draft_usage_info(draft_path)
    if not info:
        return ''
    in_t = info['input_tokens']
    out_t = info['output_tokens']
    if not in_t and not out_t:
        return ''
    parts = [f'输入 {in_t:,}', f'输出 {out_t:,}']
    if info['cost_usd'] > 0:
        parts.append(f'约 ${info["cost_usd"]:.4f}')
    return 'Token：' + ' · '.join(parts)


def usage_stats() -> dict:
    """Aggregate draft counts, token usage and estimated USD cost."""
    out_dir = ROOT / 'output'
    now_month = dt.datetime.now().astimezone().strftime('%Y-%m')
    stats = {
        'total_drafts': 0, 'month_drafts': 0,
        'total_input': 0, 'total_output': 0, 'total_cost': 0.0,
        'month_input': 0, 'month_output': 0, 'month_cost': 0.0,
        'month_label': now_month,
    }
    if not out_dir.is_dir():
        return stats
    for p in out_dir.glob('20??-??-??/*/*/wechat.html'):
        tid = p.parent.name
        if tid != 'full' and not TOPIC.fullmatch(tid):
            continue
        stats['total_drafts'] += 1
        info = draft_usage_info(p)
        in_t = info.get('input_tokens', 0)
        out_t = info.get('output_tokens', 0)
        cost = info.get('cost_usd', 0.0)
        stats['total_input'] += in_t
        stats['total_output'] += out_t
        stats['total_cost'] += cost
        gen_month = ''
        gen_at = info.get('generated_at', '')
        if gen_at:
            try:
                parsed = dt.datetime.fromisoformat(gen_at.replace('Z', '+00:00'))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt.timezone.utc)
                gen_month = parsed.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime('%Y-%m')
            except ValueError:
                gen_month = gen_at[:7]
        else:
            gen_month = p.parent.parent.parent.name[:7]
        if gen_month == now_month:
            stats['month_drafts'] += 1
            stats['month_input'] += in_t
            stats['month_output'] += out_t
            stats['month_cost'] += cost
    return stats


def _episode_char_count(iid: str, meta: dict) -> int:
    if isinstance(meta.get('chars'), int):
        return meta['chars']
    raw_path = meta.get('path') or str(ROOT / 'auto_inbox' / f'{iid}.txt')
    path = Path(raw_path)
    try:
        st = path.stat()
    except OSError:
        return 0
    key = str(path)
    cached = _CHAR_COUNT_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    try:
        chars = len(path.read_text(encoding='utf-8-sig', errors='replace').strip())
    except OSError:
        return 0
    _CHAR_COUNT_CACHE[key] = (st.st_mtime_ns, st.st_size, chars)
    return chars


def save_manual_transcript(title: str, url: str, text: str) -> str:
    title, url = title.strip(), url.strip()
    text = text.replace('\r\n', '\n').replace('\r', '\n').strip()
    if not title or len(title) > 300 or any(c in title for c in '\r\n\x00'):
        raise ValueError('请填写节目标题，最多 300 字，且不要换行。')
    if url and (len(url) > 1500 or any(c.isspace() for c in url) or
                urlparse(url).scheme not in ('http', 'https') or not urlparse(url).hostname):
        raise ValueError('原始链接须为完整的 HTTP 或 HTTPS 地址，也可以留空。')
    if not text or len(text) > 400000 or '\x00' in text:
        raise ValueError('请粘贴全文，正文不能为空，且不能超过 400,000 字符。')
    raw = f'TITLE: {title}\n' + (f'SOURCE_URL: {url}\n' if url else '') + '\n' + text + '\n'
    digest = hashlib.sha256(raw.encode()).hexdigest()
    filename = f'manual_{digest[:24]}.txt'
    target = ROOT / 'inbox' / filename
    with LOCK:
        if not target.exists():
            storage.atomic_write_text(target, raw)
        invalidate_caches()
    return hashlib.sha256(('manual|' + filename + '|' + digest).encode()).hexdigest()[:16]


def manual_page(fields=None, error=''):
    fields = fields or {}
    w = sys.modules[__name__]
    body = (
        '<header class="app-header"><a class="brand" href="/">◉ <strong>InterviewDigest</strong></a>'
        '<span class="header-sub">手动录入全文</span>'
        '<div class="header-actions"><a class="btn" href="/">← 返回工作台</a></div></header>'
        '<main class="manual-page"><section class="manual-card">'
        '<h1>手动录入全文</h1>'
        '<p class="muted">粘贴节目完整文字稿，保留说话人和时间戳。保存后进入待生成选题队列，不会立即调用模型。</p>'
        + (f'<p class="failure" role="alert">{h(error)}</p>' if error else '') +
        f'<form method="post" action="/manual"><input type="hidden" name="csrf" value="{h(SECRET)}">'
        f'<label class="manual-label">节目标题<input class="manual-field" name="title" required maxlength="300" value="{h(fields.get("title", ""), quote=True)}"></label>'
        '<label class="manual-label">订阅源<select class="manual-field" name="source_key">'
        + dashboard_ui.source_options(fields.get('source_key', 'manual'), w) + '</select></label>'
        f'<label class="manual-label">原始链接（选填）<input class="manual-field" name="source_url" type="url" maxlength="1500" value="{h(fields.get("source_url", ""), quote=True)}"></label>'
        f'<label class="manual-label">全文正文<textarea class="manual-field manual-textarea" name="transcript" required maxlength="400000">{h(fields.get("transcript", ""))}</textarea></label>'
        '<p class="fine">最多 400,000 字符。请确认粘贴的是全文；保存不代表已核实内容完整性。相同标题、链接和正文重复提交只保存一份。</p>'
        '<div class="manual-actions"><button class="btn primary" type="submit">保存全文</button>'
        '<a class="btn" href="/">取消</a></div></form></section></main>'
    )
    return dashboard_ui.document('手动录入全文', body, refresh=False, w=w)


def _read_manual_cached(p: Path) -> tuple[str, str, dict] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    key = str(p)
    cached = _MANUAL_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2], cached[3], dict(cached[4])
    try:
        raw = p.read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return None
    head = raw[:2000]
    title_m = re.search(r'(?m)^TITLE:\s*(.+)$', head)
    link_m = re.search(r'(?m)^SOURCE_URL:\s*(\S+)', head)
    first_line = raw.lstrip('\ufeff').splitlines()[0].strip() if raw.strip() else ''
    inferred = first_line if first_line and len(first_line) <= 180 and not first_line.startswith(('>>', '[', 'http')) else p.stem
    content_sha = hashlib.sha256(raw.encode()).hexdigest()
    iid = hashlib.sha256(('manual|' + p.name + '|' + content_sha).encode()).hexdigest()[:16]
    mtime_iso = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).isoformat()
    meta = {
        'id': iid,
        'source': '手动导入 (inbox)',
        'title': title_m.group(1).strip() if title_m else inferred,
        'url': link_m.group(1).strip() if link_m else '',
        'published': mtime_iso,
        'status': 'transcript_ready',
        'source_type': 'manual',
        'path': str(p),
        'chars': len(raw.strip()),
        '_mtime': st.st_mtime,
        '_filename': p.name,
    }
    _MANUAL_CACHE[key] = (st.st_mtime_ns, st.st_size, iid, content_sha, meta)
    return iid, content_sha, dict(meta)


def discover_manual_entries(dedupe: bool = True, state: dict | None = None) -> list[tuple[str, dict]]:
    inbox = ROOT / 'inbox'
    if not inbox.is_dir():
        return []
    files = []
    for p in inbox.iterdir():
        if p.is_file() and not p.name.startswith('_') and p.suffix.lower() in ('.txt', '.md', '.vtt'):
            try:
                files.append((p.stat().st_mtime, p))
            except OSError:
                continue
    files.sort(key=lambda item: item[0], reverse=True)
    raw_entries: list[tuple[str, str, dict]] = []
    for _, p in files:
        parsed = _read_manual_cached(p)
        if parsed:
            raw_entries.append(parsed)
    if not dedupe:
        return [(iid, meta) for iid, _, meta in raw_entries]

    st = state if state is not None else get_state()
    actions = st.get('actions', {})
    manual_sources = st.get('manual_sources', {})
    archived = st.get('archived', {})
    rejected = st.get('rejected', {})

    grouped: dict[str, list[tuple[str, dict]]] = {}
    for iid, content_sha, meta in raw_entries:
        grouped.setdefault(content_sha, []).append((iid, meta))

    deduped: list[tuple[str, dict]] = []
    for group in grouped.values():
        if len(group) == 1:
            deduped.append(group[0])
            continue

        def _score(pair: tuple[str, dict]):
            gid, gmeta = pair
            full_p, topic_ps = _scan_episode_outputs(gid)
            has_draft = bool(full_p or topic_ps)
            has_plan = (ROOT / 'output' / '_topic_plans' / gid / 'topic_plan.json').is_file()
            has_state = (gid in actions or gid in manual_sources
                         or gid in archived or gid in rejected)
            is_manual_hash = gmeta.get('_filename', '').startswith('manual_')
            return (has_draft, has_plan, has_state, is_manual_hash, gmeta.get('_mtime', 0.0))

        ordered = sorted(group, key=_score, reverse=True)
        best_id, best_meta = ordered[0]
        dup_names = [m.get('_filename', '') for _, m in ordered[1:] if m.get('_filename')]
        if dup_names:
            best_meta['duplicate_files'] = dup_names
        deduped.append((best_id, best_meta))
    deduped.sort(key=lambda pair: pair[1].get('_mtime', 0.0), reverse=True)
    return deduped


def find_episode_source(iid: str) -> str | None:
    if not ID.fullmatch(iid):
        return None
    auto_meta = ROOT / 'auto_inbox' / f'{iid}.json'
    if auto_meta.is_file():
        meta = read_json(auto_meta, {})
        if meta.get('status') == 'transcript_ready' and (ROOT / 'auto_inbox' / f'{iid}.txt').is_file():
            return 'auto'
        return 'auto_incomplete'
    for mid, _ in discover_manual_entries(dedupe=False):
        if mid == iid:
            return 'manual'
    return None


def episodes(include_trashed=False):
    root = ROOT / 'auto_inbox'
    st = get_state()
    processed = read_json(ROOT / 'processed.json', {})
    rows = []
    raw_items: list[tuple[str, dict]] = []
    seen_ids: set[str] = set()
    for f in root.glob('*.json') if root.is_dir() else []:
        iid = f.stem
        if not ID.fullmatch(iid):
            continue
        meta = read_json_cached(f, {})
        if meta.get('status') != 'transcript_ready' or not (root / f'{iid}.txt').is_file():
            continue
        raw_items.append((iid, meta))
        seen_ids.add(iid)
    for iid, meta in discover_manual_entries(dedupe=True, state=st):
        if iid not in seen_ids:
            raw_items.append((iid, meta))
            seen_ids.add(iid)

    active_kind = ACTIVE.get('kind', '')
    active_iid = ACTIVE.get('episode_id', '')
    trashed_map = st.get('trashed', {})
    archived_map = st.get('archived', {})
    rejected_map = st.get('rejected', {})
    plan_failures_map = st.get('plan_failures', {})
    actions_map = st.get('actions', {})
    manual_sources_map = st.get('manual_sources', {})
    held_map = processed.get('auto_failures_held', {})

    for iid, meta in raw_items:
        is_trashed = iid in trashed_map
        if is_trashed and not include_trashed:
            continue
        meta = dict(meta)
        if meta.get('source_type') == 'manual':
            meta['source'] = manual_sources_map.get(iid, '手动导入 (inbox)')
        plan = read_json_cached(ROOT / 'output' / '_topic_plans' / iid / 'topic_plan.json', {})
        if not isinstance(plan, dict) or not isinstance(plan.get('topics'), list):
            plan = {}
        action = actions_map.get(iid, {})
        full_path = latest_draft(iid, 'full')
        topic_drafts = all_topic_drafts(iid)
        has_topic_draft = bool(topic_drafts) or bool(latest_draft(iid))
        generated = bool(full_path or has_topic_draft)
        is_archived = iid in archived_map

        if active_kind in ('draft', 'plan') and active_iid == iid:
            status = '生成中'
        elif is_archived:
            status = '已归档'
        elif iid in rejected_map:
            status = '已跳过'
        elif action.get('action') == 'failed':
            status = '生成失败'
        elif generated:
            status = '草稿待审核'
        elif plan:
            status = '选题已就绪'
        elif iid in plan_failures_map:
            status = '选题失败'
        else:
            status = '待生成选题'

        rows.append({
            'id': iid,
            'meta': meta,
            'plan': plan,
            'action': action,
            'generated': generated,
            'has_full': bool(full_path),
            'topic_draft_ids': list(topic_drafts.keys()),
            'status': status,
            'trashed': is_trashed,
            'archived': is_archived,
            'chars': _episode_char_count(iid, meta),
            'held': held_map.get(iid),
        })
    rows.sort(key=lambda x: (str(x['meta'].get('published', '')), x['id']), reverse=True)
    return rows


def _log_first_line(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return ''
    key = str(path)
    cached = _LOG_HEADER_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    try:
        with path.open(encoding='utf-8', errors='replace') as f:
            first = f.readline()
    except OSError:
        return ''
    _LOG_HEADER_CACHE[key] = (st.st_mtime_ns, st.st_size, first)
    return first


def task_log(iid=''):
    logs_dir = ROOT / 'logs'
    if not logs_dir.exists():
        return None
    items = []
    for p in logs_dir.glob('web_*.log'):
        try:
            items.append((p.stat().st_mtime, p))
        except OSError:
            continue
    items.sort(key=lambda x: x[0], reverse=True)
    logs = [p for _, p in items]
    if iid:
        matched = []
        needle = f'episode: {iid};'
        for path in logs:
            if needle in _log_first_line(path):
                matched.append(path)
        logs = matched
    return logs[0] if logs else None


def log_preview(n=35, iid=''):
    log = task_log(iid)
    if not log:
        return '暂无网页任务日志。'
    try:
        return '\n'.join(log.read_text(encoding='utf-8', errors='replace').splitlines()[-n:])[-6000:]
    except OSError:
        return '日志读取失败。'


def _terminate_proc(proc: subprocess.Popen):
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill.exe', '/PID', str(proc.pid), '/T', '/F'],
                           capture_output=True, timeout=5, check=False)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _image_mime(filename: str) -> str:
    low = filename.lower()
    if low.endswith(('.jpg', '.jpeg')):
        return 'image/jpeg'
    if low.endswith('.webp'):
        return 'image/webp'
    return 'image/png'


def _draft_image_manifest(draft_path: Path | None) -> dict:
    if not draft_path:
        return {}
    draft_dir = draft_path.parent
    manifest = image_gen.load_manifest(draft_dir)
    if not manifest:
        return {}
    out = dict(manifest)
    enriched: list[dict] = []
    img_dir = draft_dir / 'images'
    for slot in manifest.get('slots', []):
        if not isinstance(slot, dict):
            continue
        item = dict(slot)
        fname = str(item.get('file') or '').strip()
        fpath = (img_dir / fname) if (fname and IMG_FILE.fullmatch(fname)) else None
        if fpath and fpath.is_file():
            item['exists'] = True
            try:
                item['mtime_ns'] = fpath.stat().st_mtime_ns
            except OSError:
                item['mtime_ns'] = 1
        else:
            item['exists'] = False
            item['mtime_ns'] = 0
        enriched.append(item)
    out['slots'] = enriched
    return out


def _rewrite_preview_images(article_html: str, iid: str, tid: str, draft_dir: Path) -> str:
    img_dir = draft_dir / 'images'

    def _repl(m):
        fname = m.group(1)
        fpath = img_dir / fname
        ver = '1'
        if fpath.is_file():
            try:
                ver = str(fpath.stat().st_mtime_ns)
            except OSError:
                ver = '1'
        return f'src="/draft-image/{iid}/{tid}/{fname}?v={ver}"'

    return re.sub(r'src="images/([a-z0-9_-]+\.(?:png|jpg|jpeg|webp))"', _repl, article_html)


def _inline_draft_images_data_uri(raw_html: str, draft_dir: Path) -> str:
    img_dir = draft_dir / 'images'

    def _repl(m):
        fname = m.group(1)
        fpath = (img_dir / fname).resolve()
        try:
            if not fpath.is_relative_to(img_dir.resolve()) or not fpath.is_file():
                return m.group(0)
            b64 = base64.b64encode(fpath.read_bytes()).decode('ascii')
            return f'src="data:{_image_mime(fname)};base64,{b64}"'
        except OSError:
            return m.group(0)

    return re.sub(r'src="images/([a-z0-9_-]+\.(?:png|jpg|jpeg|webp))"', _repl, raw_html)


def process_task(kind, iid='', tid='', force=False, slot=''):
    global ACTIVE_PROC, CANCEL_REQUESTED
    (ROOT / 'logs').mkdir(exist_ok=True)
    logfile = ROOT / 'logs' / ('web_' + dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f') + f'_{kind}.log')
    extra_force = ['--force'] if force else []
    if kind == 'scan':
        cmd = [sys.executable, str(ROOT / 'daily_plan.py'), '--max-plans', '2']
    elif kind == 'refresh':
        cmd = [sys.executable, str(ROOT / 'verify_sources.py')]
    elif kind == 'retry_sources':
        if tid == '__failed__':
            cmd = [sys.executable, str(ROOT / 'verify_sources.py'), '--only-failed']
        else:
            cmd = [sys.executable, str(ROOT / 'verify_sources.py'), '--sources', tid]
    elif kind == 'plan':
        src_kind = find_episode_source(iid)
        cmd = [sys.executable, str(ROOT / 'pipeline.py')] + (['--auto-only'] if src_kind != 'manual' else []) + [
               '--episode-id', iid, '--max-items', '1', '--plan-only', *extra_force]
    elif kind == 'draft':
        src_kind = find_episode_source(iid)
        cmd = [sys.executable, str(ROOT / 'pipeline.py')] + (['--auto-only'] if src_kind != 'manual' else []) + [
               '--episode-id', iid, '--max-items', '1', *extra_force] + (
               ['--full-episode'] if tid == 'full' else ['--topic-ids', tid])
    elif kind in ('image_plan', 'image_generate'):
        draft = latest_draft(iid, tid)
        if not draft:
            return
        action_arg = 'plan' if kind == 'image_plan' else 'generate'
        cmd = [sys.executable, str(ROOT / 'image_gen.py'), '--draft-dir', str(draft.parent), '--action', action_arg, *extra_force]
        if kind == 'image_generate' and slot:
            cmd.extend(['--slot', slot])
    else:
        return
    rc = 1
    cancelled = False
    try:
        with logfile.open('w', encoding='utf-8') as f:
            f.write(f'Action: {kind}; episode: {iid}; topic: {tid}; slot: {slot}; force: {int(bool(force))}\n')
            f.flush()
            with LOCK:
                CANCEL_REQUESTED = False
            if subprocess.run is not _ORIG_SUBPROCESS_RUN:
                try:
                    rc = subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                                        env=make_env(), timeout=2400, check=False).returncode
                except subprocess.TimeoutExpired:
                    f.write('\nEXCEPTION: TimeoutExpired after 2400s\n')
                    rc = 124
            else:
                proc = subprocess.Popen(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, env=make_env())
                with LOCK:
                    ACTIVE_PROC = proc
                try:
                    rc = proc.wait(timeout=2400)
                except subprocess.TimeoutExpired:
                    _terminate_proc(proc)
                    f.write('\nEXCEPTION: TimeoutExpired after 2400s\n')
                    rc = 124
            with LOCK:
                cancelled = CANCEL_REQUESTED
            if cancelled:
                f.write('\nCANCELLED_BY_USER=1\n')
            f.write(f'\nPROCESS_EXIT={rc}\n')
    except OSError as exc:
        with logfile.open('a', encoding='utf-8') as f:
            f.write(f'EXCEPTION: {type(exc).__name__}: {exc}\n')
    finally:
        if kind == 'draft':
            draft = latest_draft(iid, tid)
            succeeded = (not cancelled) and rc == 0 and draft is not None
            if cancelled:
                add_action(iid, 'cancelled', tid, '任务已手动中止')
            else:
                add_action(iid, 'completed' if succeeded else 'failed', tid,
                           ('草稿已保存，待人工审核' if succeeded else f'生成未完成，退出码 {rc}，请看日志'))
            if succeeded:
                def _clear_plan_fail(st):
                    st.get('plan_failures', {}).pop(iid, None)
                update_state(_clear_plan_fail)
        elif kind == 'plan':
            if cancelled:
                add_action(iid, 'cancelled', '', '选题任务已手动中止')
            else:
                def _plan_done(st):
                    if rc == 0:
                        st.get('plan_failures', {}).pop(iid, None)
                    else:
                        st.setdefault('plan_failures', {})[iid] = {
                            'reason': f'Plan subprocess exited {rc}; see {logfile.name}',
                            'at': dt.datetime.now().isoformat(),
                        }
                update_state(_plan_done)
        elif kind in ('image_plan', 'image_generate'):
            if cancelled:
                add_action(iid, 'cancelled', tid, '配图任务已手动中止')
            else:
                ok = rc == 0
                label = '配图方案' if kind == 'image_plan' else '配图生成'
                add_action(iid, 'images_ready' if ok else 'images_failed', tid,
                           f'{label}已完成' if ok else f'{label}失败（退出码 {rc}），请查看日志')
        next_item = None
        with LOCK:
            ACTIVE_PROC = None
            CANCEL_REQUESTED = False
            def _last_task(st):
                st['last_task'] = {'kind': kind, 'exit_code': rc, 'cancelled': cancelled,
                                   'episode_id': iid, 'topic_id': tid, 'slot_id': slot,
                                   'at': dt.datetime.now().astimezone().isoformat(timespec='seconds')}
            storage.update_json(STATE_FILE, _last_task, default={})
            invalidate_caches()
            if TASK_QUEUE and not cancelled:
                next_item = TASK_QUEUE.pop(0)
                _activate_task(next_item['kind'], next_item['episode_id'], next_item['topic_id'], next_item.get('slot', ''))
            else:
                ACTIVE['kind'] = ''
                ACTIVE['episode_id'] = ''
                ACTIVE['topic_id'] = ''
                ACTIVE['slot_id'] = ''
                ACTIVE['started_at'] = ''
        if next_item is not None:
            worker = threading.Thread(
                target=process_task,
                args=(next_item['kind'], next_item['episode_id'], next_item['topic_id'],
                      next_item['force'], next_item.get('slot', '')),
                daemon=True,
            )
            worker.start()


def _activate_task(kind: str, iid: str, tid: str, slot: str = ''):
    ACTIVE.update(
        kind=kind,
        episode_id=iid,
        topic_id=tid,
        slot_id=slot,
        started_at=dt.datetime.now().astimezone().isoformat(timespec='seconds'),
    )
    if kind == 'draft':
        add_action(iid, 'running', tid, '已批准选题，正在生成公众号草稿')
    elif kind == 'image_plan':
        add_action(iid, 'images_running', tid, '正在规划公众号配图方案')
    elif kind == 'image_generate':
        add_action(iid, 'images_running', tid, f'正在调用 Gemini 生成公众号配图{f"（{slot}）" if slot else ""}')


def schedule(kind, iid='', tid='', *, force=False, enqueue=False, slot=''):
    with LOCK:
        if iid and iid in get_state().get('trashed', {}):
            return False, '文章已在回收站，请先恢复。'
        if ACTIVE.get('kind'):
            if enqueue:
                if len(TASK_QUEUE) >= MAX_QUEUE:
                    return False, f'任务队列已满（最多 {MAX_QUEUE} 项），请等待当前任务完成。'
                item = {'kind': kind, 'episode_id': iid, 'topic_id': tid, 'force': bool(force), 'slot': slot}
                if any(q['kind'] == kind and q['episode_id'] == iid and q['topic_id'] == tid and q.get('slot', '') == slot for q in TASK_QUEUE):
                    return True, '该任务已在队列中。'
                if (ACTIVE.get('kind') == kind and ACTIVE.get('episode_id') == iid
                        and ACTIVE.get('topic_id', '') == tid and ACTIVE.get('slot_id', '') == slot):
                    return True, '该任务正在执行中。'
                TASK_QUEUE.append(item)
                return True, '已加入任务队列，当前任务完成后自动执行。'
            return False, '另一个任务正在执行，请稍后刷新页面。'
        if iid and kind in ('draft', 'plan'):
            def _prep_state(st):
                st.get('archived', {}).pop(iid, None)
                if kind == 'draft':
                    st.get('rejected', {}).pop(iid, None)
            update_state(_prep_state)
        _activate_task(kind, iid, tid, slot)
        worker = threading.Thread(target=process_task, args=(kind, iid, tid, bool(force), slot), daemon=True)
        worker.start()
        return True, '任务已开始，刷新页面可查看进度。'


def cancel_task(queue_index: int | None = None) -> tuple[bool, str]:
    global CANCEL_REQUESTED
    with LOCK:
        if queue_index is not None:
            if 0 <= queue_index < len(TASK_QUEUE):
                removed = TASK_QUEUE.pop(queue_index)
                return True, f'已移除排队任务（{removed.get("kind")}）。'
            return False, '队列任务不存在。'
        if not ACTIVE.get('kind'):
            return False, '当前没有正在运行的任务。'
        CANCEL_REQUESTED = True
        proc = ACTIVE_PROC
    if proc is not None:
        _terminate_proc(proc)
    return True, '已发送中止信号，任务正在停止。'


def display_time(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone(dt.timedelta(hours=8)))
        return parsed.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError):
        return '尚无记录'


def classify_source_error(reason: str) -> dict:
    """Classify raw collection/network errors into structured cause + actionable advice."""
    raw = str(reason or '')
    low = raw.lower()
    if '10061' in raw or 'proxyerror' in low or 'unable to connect to proxy' in low:
        return {
            'code': 'proxy_down',
            'label': '代理未启动',
            'summary': '本地代理未启动或拒绝连接。',
            'advice': '请确认本地代理（127.0.0.1:7899）已启动后，点击「仅重试失败源」。',
        }
    if '10053' in raw or 'connectionabortederror' in low or 'connection aborted' in low:
        return {
            'code': 'proxy_abort',
            'label': '代理连接中断',
            'summary': '代理连接被本机中断（常见于代理刚启动或节点切换）。',
            'advice': '稍等几秒待代理稳定后，点击「仅重试失败源」。',
        }
    if 'login required' in low or 'cookies expired' in low or 'permissionerror' in low:
        return {
            'code': 'auth_cookie',
            'label': 'Cookie 缺失或过期',
            'summary': '网站登录已失效，需更新 Cookie 或人工补录。',
            'advice': '请检查 secrets/ 目录下的对应 Cookie 文件是否存在或过期，或改为手动录入。',
        }
    if 'ipblocked' in low or '429' in raw or 'too many requests' in low:
        return {
            'code': 'youtube_block',
            'label': 'YouTube 限流',
            'summary': 'YouTube 限制了当前代理出口 IP。',
            'advice': '切换代理节点后重试，或将该源改为手动录入。',
        }
    if '503' in raw or '502' in raw or '500' in raw or 'service unavailable' in low:
        return {
            'code': 'upstream_5xx',
            'label': '源站临时故障',
            'summary': '来源暂时不可用（503），可稍后重试。',
            'advice': '对方服务暂时异常，稍后单独重试该源即可。',
        }
    if 'ssl' in low or 'httpsconnectionpool' in low:
        return {
            'code': 'ssl_tls',
            'label': '安全连接失败',
            'summary': '安全连接失败，可稍后重试；已有全文不受影响。',
            'advice': '检查代理稳定性后单独重试该源。',
        }
    if 'timeout' in low or 'timed out' in low:
        return {
            'code': 'timeout',
            'label': '请求超时',
            'summary': '来源响应超时，可稍后重试。',
            'advice': '网络延迟偏高或源站响应慢，稍后单独重试。',
        }
    if raw in ('already queued', 'daily cap reached', 'no public full transcript link in feed') or 'too long' in low or 'too short' in low:
        mapped = {
            'already queued': ('already_queued', '已入库', '已入库，无需重复采集', ''),
            'daily cap reached': ('cap_reached', '已达上限', '已达本次采集上限，其余留待下次更新', ''),
            'no public full transcript link in feed': ('no_transcript', '无可用全文', '尚未接通全文，不能进入选题流程', '可查看源站原网页并按需手动录入全文。'),
        }.get(raw)
        if mapped:
            return {'code': mapped[0], 'label': mapped[1], 'summary': mapped[2], 'advice': mapped[3]}
        return {
            'code': 'no_transcript',
            'label': '篇幅超出/不足阈值',
            'summary': '长访谈暂未入库，待分段处理接通' if 'too long' in low else '正文篇幅未达完整文字稿阈值。',
            'advice': '如需保留该篇，可在「手动录入全文」中补录。',
        }
    return {
        'code': 'other',
        'label': '采集异常',
        'summary': '采集未完成，请展开技术详情查看原因',
        'advice': '展开下方技术详情查看具体报错并单独重试。',
    }


def source_message(reason):
    return classify_source_error(reason)['summary']


def _source_history_streaks() -> dict[str, dict]:
    """Compute consecutive failures and last success time from recent source_check_*.json files."""
    logs_dir = ROOT / 'logs'
    if not logs_dir.is_dir():
        return {}
    files = sorted(logs_dir.glob('source_check_*.json'), reverse=True)[:10]
    if not files:
        return {}
    snapshots = [read_json_cached(p, {}) for p in files]
    stats: dict[str, dict] = {}
    for idx, snap in enumerate(snapshots):
        fin = str(snap.get('finished_at', '') or '')
        for row in snap.get('source_results', []):
            if not isinstance(row, dict) or not row.get('name'):
                continue
            name = row['name']
            rec = stats.setdefault(name, {'consecutive_failures': 0, 'last_success_at': '', '_stopped': False})
            is_err = row.get('status') == 'error' or bool(row.get('error'))
            if is_err:
                if not rec['_stopped']:
                    rec['consecutive_failures'] += 1
            else:
                rec['_stopped'] = True
                if not rec['last_success_at'] and fin:
                    rec['last_success_at'] = fin
    for rec in stats.values():
        rec.pop('_stopped', None)
    return stats


def _inspect_cookie_file(rel_path: str) -> dict:
    rel = str(rel_path or '').strip()
    info = {'path': rel, 'exists': False, 'expired_count': 0, 'active_count': 0, 'age_days': None, 'status': 'missing', 'message': ''}
    if not rel:
        return info
    target = (ROOT / rel).resolve()
    if not target.is_relative_to(ROOT.resolve()) or not target.is_file():
        info['message'] = f'缺少 Cookie 文件 {rel}'
        return info
    info['exists'] = True
    try:
        st = target.stat()
        info['age_days'] = round((time.time() - st.st_mtime) / 86400.0, 1)
        jar = MozillaCookieJar(str(target))
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception:
        info['status'] = 'error'
        info['message'] = f'Cookie 文件 {rel} 读取或解析失败'
        return info
    now_ts = time.time()
    for cookie in jar:
        if cookie.is_expired(now_ts):
            info['expired_count'] += 1
        else:
            info['active_count'] += 1
    if info['active_count'] == 0 and info['expired_count'] > 0:
        info['status'] = 'expired'
        info['message'] = f'{rel} 内 Cookie 已过期（{info["expired_count"]} 条失效）'
    elif info['active_count'] == 0:
        info['status'] = 'empty'
        info['message'] = f'{rel} 内无有效 Cookie 条目'
    elif info['age_days'] is not None and info['age_days'] >= 14:
        info['status'] = 'stale'
        info['message'] = f'{rel} 已 {info["age_days"]} 天未更新（有效 {info["active_count"]} 条）'
    else:
        info['status'] = 'ok'
        info['message'] = f'{rel} 有效（{info["active_count"]} 条）'
    return info


def source_issues_summary() -> dict:
    """Build structured issue list, streaks, and preflight state for the workbench UI."""
    config = read_json(ROOT / 'auto_sources.json', {})
    report = read_json(ROOT / 'collection_report.json', {})
    results = {row.get('name', ''): row for row in report.get('source_results', []) if isinstance(row, dict)}
    streaks = _source_history_streaks()
    preflight = report.get('preflight_error') if isinstance(report.get('preflight_error'), dict) else None

    issues: list[dict] = []
    error_count = 0
    warn_count = 0
    for source in config.get('sources', []):
        name = source.get('name', '')
        if not name or not source.get('enabled', True):
            continue
        res = results.get(name, {})
        status = res.get('status', '')
        reasons = [str(row.get('reason', '')) for row in report.get('skipped', [])
                   if isinstance(row, dict) and row.get('source') == name and row.get('reason') != 'already queued']
        error = str(res.get('error', '') or '')
        cookie_rel = str(source.get('cookies_file', '') or '')
        cookie_info = _inspect_cookie_file(cookie_rel) if cookie_rel else None

        level = 'ok'
        primary_reason = ''
        if status == 'error' or error:
            level = 'error'
            primary_reason = error or '采集失败'
            error_count += 1
        elif status == 'no_public_transcript' or any('Login required' in r or 'cookies expired' in r for r in reasons):
            level = 'warn'
            primary_reason = reasons[0] if reasons else 'no public full transcript link in feed'
            warn_count += 1
        elif reasons:
            level = 'warn'
            primary_reason = reasons[0]
            warn_count += 1
        elif cookie_info and cookie_info['status'] in ('missing', 'expired', 'empty'):
            level = 'warn'
            primary_reason = 'PermissionError: Login required or cookies expired'
            warn_count += 1

        if level == 'ok':
            continue

        info = classify_source_error(primary_reason)
        st_rec = streaks.get(name, {})
        issues.append({
            'name': name,
            'short_name': dashboard_ui.source_entry({'source': name}, sys.modules[__name__])['label'],
            'level': level,
            'status': status,
            'code': info['code'],
            'label': info['label'],
            'summary': info['summary'],
            'advice': info['advice'],
            'raw_error': '\n'.join(([error] if error else []) + sorted(set(reasons))),
            'consecutive_failures': int(st_rec.get('consecutive_failures', 1 if level == 'error' else 0)),
            'last_success_at': st_rec.get('last_success_at', ''),
            'fallback_used': bool(res.get('fallback_used')),
            'cookie_status': cookie_info['status'] if cookie_info else '',
        })

    return {
        'preflight_error': preflight,
        'issues': issues,
        'error_count': error_count,
        'warn_count': warn_count,
        'checked_at': str(report.get('finished_at', '') or ''),
    }


def run_source_diagnostics() -> dict:
    """Run read-only live self-checks (proxy, cookies, source reachability, streaks). Zero AI calls."""
    config = read_json(ROOT / 'auto_sources.json', {})
    proxy_url = str(config.get('proxy_url', '') or '').strip()
    streaks = _source_history_streaks()

    # 1. Proxy TCP + lightweight HTTPS probe
    proxy_info = {'configured': bool(proxy_url), 'url': proxy_url, 'tcp_ok': True, 'http_ok': True, 'latency_ms': None, 'message': '直连模式（未配置代理）'}
    if proxy_url:
        parsed = urlparse(proxy_url if '://' in proxy_url else f'http://{proxy_url}')
        host = parsed.hostname or '127.0.0.1'
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        t0 = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=2.0):
                proxy_info['tcp_ok'] = True
        except OSError as exc:
            proxy_info['tcp_ok'] = False
            proxy_info['http_ok'] = False
            proxy_info['message'] = f'本地代理 {host}:{port} 未启动或拒绝连接（{exc}）'
        if proxy_info['tcp_ok']:
            proxies = {'http': proxy_url, 'https': proxy_url}
            probe_err = ''
            for test_url in ('https://www.google.com/generate_204', 'https://tim.blog/robots.txt'):
                try:
                    resp = requests.get(test_url, proxies=proxies, timeout=5, allow_redirects=False,
                                        headers={'User-Agent': 'InterviewDigest-Diag/1.0'})
                    resp.close()
                    proxy_info['latency_ms'] = int((time.monotonic() - t0) * 1000)
                    proxy_info['http_ok'] = resp.status_code < 500
                    proxy_info['message'] = f'代理 {host}:{port} 正常（外网响应 {resp.status_code}，{proxy_info["latency_ms"]}ms）'
                    probe_err = ''
                    break
                except Exception as exc:
                    probe_err = f'{type(exc).__name__}: {exc}'
            if probe_err:
                proxy_info['http_ok'] = False
                proxy_info['latency_ms'] = int((time.monotonic() - t0) * 1000)
                cls = classify_source_error(probe_err)
                proxy_info['message'] = f'代理端口 {host}:{port} 已监听，但外网握手失败：{cls["label"]}（{cls["summary"]}）'

    # 2. Cookies & 3. Enabled source reachability
    enabled_sources = [s for s in config.get('sources', []) if isinstance(s, dict) and s.get('enabled') and s.get('name')]
    cookies_list: list[dict] = []
    for src in enabled_sources:
        rel = str(src.get('cookies_file', '') or '').strip()
        if rel:
            cinfo = _inspect_cookie_file(rel)
            cinfo['source'] = src['name']
            cookies_list.append(cinfo)

    def _probe_source(src: dict) -> dict:
        name = src['name']
        feed_url = str(src.get('feed_url', '') or '')
        st_rec = streaks.get(name, {})
        if proxy_url and not proxy_info['tcp_ok']:
            return {
                'name': name,
                'short_name': dashboard_ui.source_entry({'source': name}, sys.modules[__name__])['label'],
                'ok': False,
                'status_code': None,
                'latency_ms': None,
                'label': '代理未启动',
                'message': '本地代理未启动，已跳过源站探测',
                'consecutive_failures': int(st_rec.get('consecutive_failures', 0)),
            }
        proxies = {'http': proxy_url, 'https': proxy_url} if proxy_url else None
        t_start = time.monotonic()
        try:
            resp = requests.get(feed_url, proxies=proxies, timeout=6, stream=True,
                                headers={'User-Agent': 'Mozilla/5.0 InterviewDigest-Diag/1.0'})
            code = resp.status_code
            resp.close()
            ms = int((time.monotonic() - t_start) * 1000)
            ok = code < 400
            label = '可达' if ok else classify_source_error(f'HTTP {code}')['label']
            return {
                'name': name,
                'short_name': dashboard_ui.source_entry({'source': name}, sys.modules[__name__])['label'],
                'ok': ok,
                'status_code': code,
                'latency_ms': ms,
                'label': label,
                'message': f'HTTP {code}（{ms}ms）' if ok else f'返回 HTTP {code}（{ms}ms）',
                'consecutive_failures': int(st_rec.get('consecutive_failures', 0)),
            }
        except Exception as exc:
            ms = int((time.monotonic() - t_start) * 1000)
            err_str = f'{type(exc).__name__}: {exc}'
            cls = classify_source_error(err_str)
            return {
                'name': name,
                'short_name': dashboard_ui.source_entry({'source': name}, sys.modules[__name__])['label'],
                'ok': False,
                'status_code': None,
                'latency_ms': ms,
                'label': cls['label'],
                'message': cls['summary'],
                'consecutive_failures': int(st_rec.get('consecutive_failures', 0)),
            }

    source_checks: list[dict] = []
    if enabled_sources:
        with ThreadPoolExecutor(max_workers=4) as pool:
            source_checks = list(pool.map(_probe_source, enabled_sources))

    ok_cnt = sum(1 for x in source_checks if x['ok'])
    total_cnt = len(source_checks)
    summary_text = f'代理{"正常" if proxy_info["http_ok"] else "异常"} · 启用源可达 {ok_cnt}/{total_cnt}'
    return {
        'checked_at': dt.datetime.now().astimezone().isoformat(timespec='seconds'),
        'proxy': proxy_info,
        'cookies': cookies_list,
        'sources': source_checks,
        'summary': summary_text,
    }


def source_health_map() -> dict[str, dict]:
    """Summarize enabled source health from collection_report.json for sidebar indicators."""
    config = read_json(ROOT / 'auto_sources.json', {})
    report = read_json(ROOT / 'collection_report.json', {})
    results = {row.get('name', ''): row for row in report.get('source_results', []) if isinstance(row, dict)}
    health: dict[str, dict] = {}
    for source in config.get('sources', []):
        name = source.get('name', '')
        if not name or not source.get('enabled', True):
            continue
        res = results.get(name, {})
        status = res.get('status', '')
        reasons = [str(row.get('reason', '')) for row in report.get('skipped', [])
                   if isinstance(row, dict) and row.get('source') == name and row.get('reason') != 'already queued']
        error = str(res.get('error', '') or '')
        if status == 'error' or error:
            health[name] = {'level': 'error', 'summary': source_message(error or '采集失败')}
        elif status == 'no_public_transcript' or any('Login required' in r or 'cookies expired' in r for r in reasons):
            first_reason = reasons[0] if reasons else '未取得通过校验的全文'
            health[name] = {'level': 'warn', 'summary': source_message(first_reason)}
        elif reasons:
            health[name] = {'level': 'warn', 'summary': source_message(reasons[0])}
        else:
            health[name] = {'level': 'ok', 'summary': ''}
    return health


def source_status_html():
    config = read_json(ROOT / 'auto_sources.json', {})
    report = read_json(ROOT / 'collection_report.json', {})
    results = {row['name']: row for row in report.get('source_results', [])}
    labels = {'ready': '已有通过校验的全文', 'no_public_transcript': '未取得通过校验的全文',
              'candidates_only': '发现候选，全文尚未验证',
              'no_recent_episodes': '窗口内无新节目', 'error': '采集失败'}
    body = ['<section class="pane"><div class="section">订阅源检查</div>',
            '<div class="small">最近检查：' + h(display_time(report.get('finished_at'))) + '（北京时间）' +
            '。订阅成功不代表已经获得完整文字稿。</div>']
    for source in config.get('sources', []):
        name = source.get('name', '')
        result = results.get(name, {})
        status = labels.get(result.get('status'), '本次报告未检查') if source.get('enabled') else '备选（暂停采集）'
        body.append('<p><strong>' + h(name) + '</strong> · ' + h(status))
        if result:
            body.append(' · 近期节目 ' + h(str(result.get('recent_entries', 0))) +
                        ' · 全文候选 ' + h(str(result.get('transcript_candidates', 0))) +
                        ' · 本次入库 ' + h(str(result.get('queued', 0))))
        reasons = sorted({str(row['reason']) for row in report.get('skipped', [])
                          if row.get('source') == name})
        error = result.get('error', '')
        notes = [source.get('transcript_note', '')]
        if error:
            notes.append(source_message(error))
        notes.extend(source_message(reason) for reason in reasons)
        body.append('</p><div class="small">' + h('；'.join(dict.fromkeys(x.rstrip('。；') for x in notes if x))) + '</div>')
        if error or reasons:
            body.append('<details class="technical"><summary>技术详情</summary><pre class="log">' +
                        h('\n'.join(([error] if error else []) + reasons)) + '</pre></details>')
    body.append('</section>')
    return ''.join(body)


def page(view='all', page_number=1, **query):
    return dashboard_ui.render(sys.modules[__name__], view, page_number, **query)


def local_return(value, fallback='/'):
    parsed = urlparse(value)
    valid_path = parsed.path == '/' or bool(re.fullmatch(r'/preview/[0-9a-f]{16}/(t\d{2}|full)', parsed.path))
    return value if (valid_path and not parsed.netloc and not parsed.scheme
                     and not value.startswith('//') and not any(c in value for c in '\r\n\\')) else fallback


def extract_article_fragment(raw_html: str) -> str:
    """Extract sanitized <article> content from a local wechat.html draft."""
    m = re.search(r'(?is)<article\b[^>]*>.*?</article>', raw_html)
    fragment = m.group(0) if m else raw_html
    if not m:
        bm = re.search(r'(?is)<body\b[^>]*>(.*?)</body>', raw_html)
        if bm:
            fragment = bm.group(1)
    fragment = re.sub(r'(?is)<script\b[^>]*>.*?</script>', '', fragment)
    fragment = re.sub(r'(?is)<iframe\b[^>]*>.*?</iframe>', '', fragment)
    fragment = re.sub(r'(?i)\son[a-z]+\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+)', '', fragment)
    return fragment


class Handler(BaseHTTPRequestHandler):
    server_version = 'InterviewDigestLocal/5.5.2'
    def log_message(self, fmt, *args):
        return

    def send(self, content: bytes, status=200, mime='text/html; charset=utf-8', *,
             restricted=False, cache_control='no-store'):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', cache_control)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        # Permit same-origin form submissions while suppressing referrers to external sites.
        self.send_header('Referrer-Policy', 'no-referrer' if restricted else 'same-origin')
        if restricted:
            self.send_header('Content-Security-Policy',
                             "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src https: data:; base-uri 'none'; form-action 'none'")
        else:
            self.send_header('Content-Security-Policy',
                             "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, payload: dict, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send(raw, status=status, mime='application/json; charset=utf-8')

    def send_error_page(self, status: int, title: str, message: str, back: str = '/'):
        accept = self.headers.get('Accept', '')
        if 'text/html' in accept:
            w = sys.modules[__name__]
            hint = '<p class="muted">若服务刚刚重启，请先返回并刷新工作台页面获取新会话令牌。</p>' if status == 403 else ''
            content = (
                '<main class="confirm-page">'
                f'<h1>{h(title)}</h1>'
                f'<p class="failure">{h(message)}</p>{hint}'
                f'<div class="confirm-actions"><a class="btn primary" href="{h(back, quote=True)}">返回工作台</a></div>'
                '</main>'
            )
            return self.send(dashboard_ui.document(title, content, refresh=False, w=w).encode('utf-8'), status=status)
        return self.send(message.encode('utf-8'), status=status, mime='text/plain; charset=utf-8')

    def check_host(self):
        return self.headers.get('Host', '') in (f'127.0.0.1:{PORT}', f'localhost:{PORT}')

    def check_post_origin(self):
        """Accept valid local forms, including browsers reporting an opaque origin."""
        site = self.headers.get('Sec-Fetch-Site', '').strip().lower()
        if site == 'cross-site':
            return False
        origin = self.headers.get('Origin', '').strip()
        allowed = ('', 'null', f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}')
        return origin in allowed

    def do_GET(self):
        if not self.check_host():
            return self.send(b'Forbidden', 403, 'text/plain')
        parsed_url = urlparse(self.path)
        pathname = parsed_url.path
        w = sys.modules[__name__]
        if pathname == '/static/dashboard.css':
            css_path = ASSET_ROOT / 'dashboard.css'
            return self.send(css_path.read_bytes(), 200, 'text/css; charset=utf-8', cache_control='public, max-age=3600')
        if pathname == '/static/dashboard.js':
            js_path = ASSET_ROOT / 'dashboard.js'
            if not js_path.is_file():
                return self.send(b'Not found', 404, 'text/plain')
            return self.send(js_path.read_bytes(), 200, 'application/javascript; charset=utf-8', cache_control='public, max-age=3600')
        if pathname == '/health':
            with LOCK:
                payload = {
                    'ok': True,
                    'busy': bool(ACTIVE.get('kind')),
                    'kind': ACTIVE.get('kind', ''),
                    'episode_id': ACTIVE.get('episode_id', ''),
                    'topic_id': ACTIVE.get('topic_id', ''),
                    'queue_len': len(TASK_QUEUE),
                    'pid': os.getpid(),
                }
            return self.send_json(payload)
        if pathname == '/api/status':
            query = parse_qs(parsed_url.query)
            iid = query.get('episode', [''])[0]
            if iid and not ID.fullmatch(iid):
                return self.send_json({'error': 'Invalid episode id'}, status=400)
            with LOCK:
                active_snap = dict(ACTIVE)
                queue_snap = list(TASK_QUEUE)
            st = get_state()
            return self.send_json({
                'busy': bool(active_snap.get('kind')),
                'kind': active_snap.get('kind', ''),
                'episode_id': active_snap.get('episode_id', ''),
                'topic_id': active_snap.get('topic_id', ''),
                'started_at': active_snap.get('started_at', ''),
                'queue': queue_snap,
                'last_task': st.get('last_task', {}),
                'log': log_preview(iid=iid),
            })
        if pathname == '/manual':
            return self.send(manual_page().encode('utf-8'))
        if pathname == '/':
            query = parse_qs(parsed_url.query)
            try:
                number = int(query.get('page', ['1'])[0])
            except ValueError:
                number = 1
            options = {k: query.get(k, [''])[0] for k in ('source', 'q', 'days', 'order', 'selected', 'tab', 'logscope')}
            return self.send(page(query.get('view', ['all'])[0], number, **options).encode('utf-8'))
        if pathname == '/logs':
            iid = parse_qs(parsed_url.query).get('episode', [''])[0]
            if iid and not ID.fullmatch(iid):
                return self.send(b'Invalid episode', 400, 'text/plain')
            log = task_log(iid)
            return self.send(log.read_bytes() if log else '暂无任务日志。'.encode('utf-8'), mime='text/plain; charset=utf-8', restricted=True)

        match = re.fullmatch(r'/original/([0-9a-f]{16})', pathname)
        if match:
            row = next((r for r in episodes(include_trashed=True) if r['id'] == match.group(1)), None)
            if not row:
                return self.send(b'Not found', 404, 'text/plain')
            path = Path(row['meta'].get('path') or ROOT / 'auto_inbox' / (row['id'] + '.txt')).resolve()
            if not path.is_relative_to(ROOT.resolve()) or not path.is_file():
                return self.send(b'Not found', 404, 'text/plain')
            return self.send(path.read_bytes(), mime='text/plain; charset=utf-8', restricted=True)

        match = re.fullmatch(r'/view/original/([0-9a-f]{16})', pathname)
        if match:
            iid = match.group(1)
            row = next((r for r in episodes(include_trashed=True) if r['id'] == iid), None)
            if not row:
                return self.send(b'Not found', 404, 'text/plain')
            path = Path(row['meta'].get('path') or ROOT / 'auto_inbox' / (row['id'] + '.txt')).resolve()
            if not path.is_relative_to(ROOT.resolve()) or not path.is_file():
                return self.send(b'Not found', 404, 'text/plain')
            raw_text = path.read_text(encoding='utf-8-sig', errors='replace')
            html_doc = dashboard_ui.render_text_reader(w, row, '原文全文', raw_text, f'/original/{iid}', kind='original')
            return self.send(html_doc.encode('utf-8'))

        match = re.fullmatch(r'/delete/([0-9a-f]{16})', pathname)
        if match:
            iid = match.group(1)
            row = next((r for r in episodes() if r['id'] == iid), None)
            if not row:
                return self.send(b'Not found', 404, 'text/plain')
            back = local_return(parse_qs(parsed_url.query).get('return_to', ['/'])[0])
            content = ('<main class="confirm-page"><h1>将文章移入回收站？</h1>'
                       f'<p><strong>{h(str(row["meta"].get("title", "")))}</strong></p>'
                       '<p class="muted">原文、选题和已生成草稿都会保留，正常列表和自动生成任务将跳过此文章。可在回收站恢复。</p>'
                       '<div class="confirm-actions">' + dashboard_ui.form(w, 'trash', '确认移入回收站', iid,
                       extra=[('confirm', 'trash')], back=back, variant='danger') +
                       f'<a class="btn" href="{h(back, quote=True)}">取消</a></div></main>')
            return self.send(dashboard_ui.document('删除确认', content, w=w).encode('utf-8'))

        match = re.fullmatch(r'/plan/([0-9a-f]{16})', pathname)
        if match:
            f = ROOT / 'output' / '_topic_plans' / match.group(1) / 'topic_plan.md'
            return self.send(f.read_bytes(), 200, 'text/plain; charset=utf-8', restricted=True) if f.is_file() else self.send(b'Not found', 404, 'text/plain')

        match = re.fullmatch(r'/view/plan/([0-9a-f]{16})', pathname)
        if match:
            iid = match.group(1)
            f = ROOT / 'output' / '_topic_plans' / iid / 'topic_plan.md'
            if not f.is_file():
                return self.send(b'Not found', 404, 'text/plain')
            row = next((r for r in episodes(include_trashed=True) if r['id'] == iid), None) or {'id': iid, 'meta': {'title': iid}}
            html_doc = dashboard_ui.render_text_reader(w, row, '完整选题规划', f.read_text(encoding='utf-8-sig', errors='replace'), f'/plan/{iid}', kind='markdown')
            return self.send(html_doc.encode('utf-8'))

        match = re.fullmatch(r'/draft/([0-9a-f]{16})/(t\d{2}|full)', pathname)
        if match:
            f = latest_draft(match.group(1), match.group(2))
            if not f:
                return self.send(b'Not found', 404, 'text/plain')
            raw_html = f.read_text(encoding='utf-8-sig', errors='replace')
            inlined_html = _inline_draft_images_data_uri(raw_html, f.parent)
            return self.send(inlined_html.encode('utf-8'), 200, restricted=True)

        match = re.fullmatch(r'/draft-image/([0-9a-f]{16})/(t\d{2}|full)/([a-z0-9_-]+\.(?:png|jpg|jpeg|webp))', pathname)
        if match:
            iid, tid, fname = match.group(1), match.group(2), match.group(3)
            draft = latest_draft(iid, tid)
            if not draft:
                return self.send(b'Not found', 404, 'text/plain')
            img_dir = (draft.parent / 'images').resolve()
            fpath = (img_dir / fname).resolve()
            if not fpath.is_relative_to(img_dir) or not fpath.is_file():
                return self.send(b'Not found', 404, 'text/plain')
            return self.send(fpath.read_bytes(), 200, mime=_image_mime(fname), cache_control='no-store')

        match = re.fullmatch(r'/draft-images-zip/([0-9a-f]{16})/(t\d{2}|full)', pathname)
        if match:
            iid, tid = match.group(1), match.group(2)
            draft = latest_draft(iid, tid)
            if not draft:
                return self.send(b'Not found', 404, 'text/plain')
            img_dir = (draft.parent / 'images').resolve()
            manifest = image_gen.load_manifest(draft.parent)
            files_to_pack: list[tuple[str, Path]] = []
            seen_files: set[Path] = set()
            for idx, slot in enumerate(manifest.get('slots', [])):
                if not isinstance(slot, dict):
                    continue
                fname = str(slot.get('file') or '').strip()
                if not fname or not IMG_FILE.fullmatch(fname):
                    continue
                fpath = (img_dir / fname).resolve()
                if fpath.is_relative_to(img_dir) and fpath.is_file() and fpath not in seen_files:
                    seen_files.add(fpath)
                    files_to_pack.append((f'{idx:02d}_{fname}', fpath))
            if not files_to_pack and img_dir.is_dir():
                for idx, p in enumerate(sorted(img_dir.iterdir())):
                    if p.is_file() and IMG_FILE.fullmatch(p.name):
                        files_to_pack.append((f'{idx:02d}_{p.name}', p))
            if not files_to_pack:
                return self.send(b'No generated images', 404, 'text/plain')
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                for arcname, fpath in files_to_pack:
                    zf.write(fpath, arcname=arcname)
            payload = buf.getvalue()
            self.send_response(200)
            self.send_header('Content-Type', 'application/zip')
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Content-Disposition', f'attachment; filename="wechat_images_{iid}_{tid}.zip"')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(payload)
            return

        match = re.fullmatch(r'/markdown/([0-9a-f]{16})/(t\d{2}|full)', pathname)
        if match:
            draft = latest_draft(match.group(1), match.group(2))
            md = draft.parent / 'wechat.md' if draft else None
            return self.send(md.read_bytes(), 200, 'text/markdown; charset=utf-8', restricted=True) if (md and md.is_file()) else self.send(b'Not found', 404, 'text/plain')

        match = re.fullmatch(r'/check/([0-9a-f]{16})/(t\d{2}|full)', pathname)
        if match:
            f = latest_check(match.group(1), match.group(2))
            return self.send(f.read_bytes(), 200, 'text/plain; charset=utf-8', restricted=True) if f else self.send(b'Not found', 404, 'text/plain')

        match = re.fullmatch(r'/view/check/([0-9a-f]{16})/(t\d{2}|full)', pathname)
        if match:
            iid, tid = match.group(1), match.group(2)
            f = latest_check(iid, tid)
            if not f:
                return self.send(b'Not found', 404, 'text/plain')
            row = next((r for r in episodes(include_trashed=True) if r['id'] == iid), None) or {'id': iid, 'meta': {'title': iid}}
            html_doc = dashboard_ui.render_text_reader(w, row, f'编辑复核清单（{tid}）', f.read_text(encoding='utf-8-sig', errors='replace'), f'/check/{iid}/{tid}', kind='markdown')
            return self.send(html_doc.encode('utf-8'))

        match = re.fullmatch(r'/preview/([0-9a-f]{16})/(t\d{2}|full)', pathname)
        if match:
            iid, tid = match.group(1), match.group(2)
            draft = latest_draft(iid, tid)
            if not draft:
                return self.send(b'Not found', 404, 'text/plain')
            row = next((r for r in episodes(include_trashed=True) if r['id'] == iid), None) or {
                'id': iid, 'meta': {'title': iid}, 'plan': {}, 'action': {}, 'generated': True, 'trashed': False, 'archived': False, 'status': '草稿待审核'
            }
            article_html = extract_article_fragment(draft.read_text(encoding='utf-8-sig', errors='replace'))
            article_html = _rewrite_preview_images(article_html, iid, tid, draft.parent)
            md_path = draft.parent / 'wechat.md'
            md_text = md_path.read_text(encoding='utf-8-sig', errors='replace') if md_path.is_file() else ''
            chk_path = draft.parent / 'editor_check.md'
            chk_text = chk_path.read_text(encoding='utf-8-sig', errors='replace') if chk_path.is_file() else ''
            orig_path = Path(row['meta'].get('path') or ROOT / 'auto_inbox' / f'{iid}.txt').resolve()
            orig_text = orig_path.read_text(encoding='utf-8-sig', errors='replace') if (orig_path.is_relative_to(ROOT.resolve()) and orig_path.is_file()) else ''
            _, headings = image_gen.extract_article_headings(md_text)
            drawer_q = parse_qs(parsed_url.query).get('drawer', ['check'])[0]
            active_drawer = drawer_q if drawer_q in ('check', 'original', 'images') else 'check'
            with LOCK:
                active_snap = dict(ACTIVE)
            img_cfg = image_gen.load_image_config()
            cover_ref_active = image_gen.resolve_cover_reference_path(img_cfg, ROOT) is not None
            html_doc = dashboard_ui.render_preview(
                w, row, tid, article_html, md_text, chk_text, orig_text,
                usage=draft_usage_summary(draft),
                image_manifest=_draft_image_manifest(draft),
                headings=headings,
                key_status=image_gen.gemini_key_status(ROOT),
                active_drawer=active_drawer,
                active_task=active_snap,
                cover_ref_active=cover_ref_active,
            )
            return self.send(html_doc.encode('utf-8'))

        return self.send(b'Not found', 404, 'text/plain')

    def do_POST(self):
        if not self.check_host():
            return self.send(b'Forbidden', 403, 'text/plain')
        if not self.check_post_origin():
            return self.send(b'Forbidden: non-local submission origin', 403, 'text/plain')
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            return self.send(b'Bad request', 400, 'text/plain')
        action = urlparse(self.path).path
        max_body = 4_000_000 if action == '/manual' else (65536 if action == '/images/update' else 8192)
        if n < 0 or n > max_body:
            return self.send(b'Invalid size', 413, 'text/plain')
        form = parse_qs(self.rfile.read(n).decode('utf-8', errors='replace'))
        one = lambda key: form.get(key, [''])[0]
        redirect = local_return(one('return_to'))
        if not secrets.compare_digest(one('csrf'), SECRET):
            return self.send_error_page(403, '会话已过期', '安全令牌校验失败（可能服务已重启），请返回工作台刷新后重试。', back=redirect)
        iid = one('episode_id')
        tid = one('topic_id')
        w = sys.modules[__name__]
        sources_list = dashboard_ui.load_sources(w)
        valid_source_keys = {s['key'] for s in sources_list} | {s[0] for s in dashboard_ui.SOURCES}

        if action == '/manual':
            try:
                source_key = one('source_key') or 'manual'
                if source_key not in valid_source_keys:
                    raise ValueError('请选择有效的订阅源。')
                iid = save_manual_transcript(one('title'), one('source_url'), one('transcript'))
            except ValueError as exc:
                fields = {k: one(k) for k in ('title', 'source_url', 'transcript', 'source_key')}
                return self.send(manual_page(fields, str(exc)).encode('utf-8'), 400)
            source_label = next((s['label'] for s in sources_list if s['key'] == source_key), '未分类手动录入')
            def _source(st):
                st.setdefault('manual_sources', {})[iid] = source_label
            update_state(_source)
            add_action(iid, 'imported', message='全文已手动保存，可选择生成选题或全文译介。')
            redirect = '/?' + urlencode({'selected': iid, 'tab': 'topics',
                                          'view': 'trash' if iid in get_state().get('trashed', {}) else 'all'})
        elif action == '/cancel':
            qidx_raw = one('queue_index').strip()
            qidx = None
            if qidx_raw:
                try:
                    qidx = int(qidx_raw)
                except ValueError:
                    return self.send_error_page(400, '参数错误', '无效的队列索引。', back=redirect)
            ok, msg = cancel_task(qidx)
            if not ok:
                return self.send_error_page(409, '无法中止任务', msg, back=redirect)
        elif action in ('/trash', '/restore', '/setsource', '/archive', '/unarchive'):
            if not ID.fullmatch(iid) or find_episode_source(iid) not in ('manual', 'auto'):
                return self.send_error_page(400, '无效的文章标识', '未找到对应的文章记录。', back=redirect)
            with LOCK:
                if ACTIVE.get('kind') and ACTIVE.get('episode_id') == iid:
                    return self.send_error_page(409, '当前文章正在处理中', '请等待该文章任务完成或中止后再执行此操作。', back=redirect)
                if action == '/trash':
                    if one('confirm') != 'trash':
                        return self.send_error_page(400, '需要确认', '请通过删除确认页面提交移入回收站请求。', back=redirect)
                    def _trash(st):
                        st.setdefault('trashed', {})[iid] = {'at': dt.datetime.now().astimezone().isoformat()}
                    update_state(_trash)
                elif action == '/restore':
                    def _restore(st):
                        st.setdefault('trashed', {}).pop(iid, None)
                    update_state(_restore)
                elif action == '/archive':
                    def _archive(st):
                        st.setdefault('archived', {})[iid] = {'at': dt.datetime.now().astimezone().isoformat()}
                    update_state(_archive)
                    add_action(iid, 'archived', message='已标记为发布/归档')
                elif action == '/unarchive':
                    def _unarchive(st):
                        st.setdefault('archived', {}).pop(iid, None)
                    update_state(_unarchive)
                    add_action(iid, 'unarchived', message='已取消归档，恢复待审核')
                else:
                    key = one('source_key')
                    if find_episode_source(iid) != 'manual' or key not in valid_source_keys:
                        return self.send_error_page(400, '无效的订阅源', '请选择有效的订阅源分类。', back=redirect)
                    source_label = next((s['label'] for s in sources_list if s['key'] == key), '未分类手动录入')
                    def _assign(st):
                        st.setdefault('manual_sources', {})[iid] = source_label
                    update_state(_assign)
        elif action in ('/scan', '/refresh'):
            kwargs = {'enqueue': True} if one('queue') == '1' else {}
            started, message = schedule('refresh' if action == '/refresh' else 'scan', **kwargs)
            if not started:
                return self.send_error_page(409, '任务冲突', message, back=redirect)
            if action == '/refresh':
                redirect = '/?view=new'
        elif action == '/retry-sources':
            mode = one('mode').strip()
            src_name = one('source_name').strip()
            cfg_sources = {
                str(s.get('name', '')) for s in read_json(ROOT / 'auto_sources.json', {}).get('sources', [])
                if isinstance(s, dict) and s.get('enabled')
            }
            if mode == 'failed':
                target_arg = '__failed__'
            elif src_name and src_name in cfg_sources:
                target_arg = src_name
            else:
                return self.send_error_page(400, '无效的订阅源', '请选择已启用的订阅源进行重试。', back=redirect)
            kwargs = {'enqueue': True} if one('queue') == '1' else {}
            started, message = schedule('retry_sources', '', target_arg, **kwargs)
            if not started:
                return self.send_error_page(409, '任务冲突', message, back=redirect)
        elif action == '/api/diagnose':
            return self.send_json(run_source_diagnostics())
        elif action in ('/full', '/approve', '/reject', '/unreject', '/retryplan', '/unhold'):
            if iid in get_state().get('trashed', {}):
                return self.send_error_page(409, '文章已在回收站', '文章已在回收站，请先恢复。', back=redirect)
            src_kind = find_episode_source(iid)
            if src_kind is None:
                return self.send_error_page(400, '无效的文章标识', '未找到对应的文章源文件。', back=redirect)
            sched_kwargs = {}
            if one('force') == '1':
                sched_kwargs['force'] = True
            if one('queue') == '1':
                sched_kwargs['enqueue'] = True

            if action == '/full':
                if src_kind == 'auto_incomplete':
                    return self.send_error_page(400, '缺少完整原文', '自动采集文章尚未获取完整文字稿，无法生成全文译介。', back=redirect)
                started, message = schedule('draft', iid, 'full', **sched_kwargs)
                if not started:
                    return self.send_error_page(409, '任务冲突', message, back=redirect)
            elif action == '/approve':
                plan = read_json(ROOT / 'output' / '_topic_plans' / iid / 'topic_plan.json', {})
                valid = {t.get('id') for t in plan.get('topics', []) if isinstance(t, dict)}
                if not TOPIC.fullmatch(tid) or tid not in valid:
                    return self.send_error_page(400, '无效的选题编号', '请选择有效的选题后再生成草稿。', back=redirect)
                started, message = schedule('draft', iid, tid, **sched_kwargs)
                if not started:
                    return self.send_error_page(409, '任务冲突', message, back=redirect)
                def _clear_rejected(st):
                    st.get('rejected', {}).pop(iid, None)
                update_state(_clear_rejected)
            elif action == '/retryplan':
                started, message = schedule('plan', iid, **sched_kwargs)
                if not started:
                    return self.send_error_page(409, '任务冲突', message, back=redirect)
                def _clear_plan_failure(st):
                    st.get('plan_failures', {}).pop(iid, None)
                update_state(_clear_plan_failure)
            elif action == '/unhold':
                def _clear_held(cur):
                    cur.setdefault('auto_failures_held', {}).pop(iid, None)
                storage.update_json(ROOT / 'processed.json', _clear_held, default={'done': {}})
                add_action(iid, 'unheld', message='已解除失败挂起，可重新生成')
            else:
                def _toggle_reject(st):
                    if action == '/reject':
                        st.setdefault('rejected', {})[iid] = dt.datetime.now().isoformat()
                    else:
                        st.get('rejected', {}).pop(iid, None)
                update_state(_toggle_reject)
                add_action(iid, 'rejected' if action == '/reject' else 'unrejected')
        elif action in ('/images/plan', '/images/generate', '/images/update'):
            if not ID.fullmatch(iid) or not (tid == 'full' or TOPIC.fullmatch(tid)):
                return self.send_error_page(400, '无效的草稿标识', '未找到对应的文章草稿。', back=redirect)
            draft = latest_draft(iid, tid)
            if not draft:
                return self.send_error_page(404, '未找到草稿', '请先生成文章草稿后再规划或生成配图。', back=redirect)
            preview_back = f'/preview/{iid}/{tid}?drawer=images'
            if action == '/images/plan':
                started, message = schedule(
                    'image_plan', iid, tid,
                    force=(one('force') == '1'),
                    enqueue=(one('queue') == '1'),
                )
                if not started:
                    return self.send_error_page(409, '任务冲突', message, back=preview_back)
                redirect = preview_back
            elif action == '/images/generate':
                slot = one('slot').strip()
                if slot and not SLOT_ID.fullmatch(slot):
                    return self.send_error_page(400, '无效的配图槽位', '指定的配图槽位格式不合法。', back=preview_back)
                key_info = image_gen.gemini_key_status(ROOT)
                if not key_info.get('configured'):
                    return self.send_error_page(400, '未配置 Gemini API Key', str(key_info.get('hint', '')), back=preview_back)
                started, message = schedule(
                    'image_generate', iid, tid,
                    force=(one('force') == '1'),
                    enqueue=(one('queue') == '1'),
                    slot=slot,
                )
                if not started:
                    return self.send_error_page(409, '任务冲突', message, back=preview_back)
                redirect = preview_back
            else:
                slot = one('slot').strip()
                if not SLOT_ID.fullmatch(slot):
                    return self.send_error_page(400, '无效的配图槽位', '指定的配图槽位格式不合法。', back=preview_back)
                manifest = image_gen.load_manifest(draft.parent)
                slots = manifest.get('slots', []) if isinstance(manifest, dict) else []
                target_slot = next((s for s in slots if isinstance(s, dict) and s.get('id') == slot), None)
                if target_slot is None:
                    return self.send_error_page(404, '未找到配图槽位', '请先规划配图方案。', back=preview_back)
                target_slot['caption'] = one('caption').strip()[:120]
                new_prompt = one('prompt').strip()[:1500]
                if new_prompt:
                    target_slot['prompt'] = new_prompt
                ratio = one('aspect_ratio').strip()
                if ratio in image_gen.ALLOWED_ASPECT_RATIOS:
                    target_slot['aspect_ratio'] = ratio
                if target_slot.get('role') == 'cover':
                    target_slot['quote_text'] = one('quote_text').strip()[:60]
                    target_slot['guest_name'] = one('guest_name').strip()[:40]
                    target_slot['guest_role'] = one('guest_role').strip()[:48]
                else:
                    target_slot['after_heading'] = one('after_heading').strip()[:200]
                target_slot['embedded'] = one('embedded') in ('1', 'on', 'true')
                image_gen.save_manifest(draft.parent, manifest)
                image_gen.rerender_draft_html(draft.parent)
                redirect = preview_back
        else:
            return self.send(b'Not found', 404, 'text/plain')
        self.send_response(303)
        self.send_header('Location', redirect)
        self.send_header('Content-Length', '0')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()


class LocalServer(ThreadingHTTPServer):
    # Windows otherwise permits two servers to bind this address concurrently.
    allow_reuse_address = False

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def bind_local_server(preferred_port: int | None = None, *, allow_fallback: bool = True) -> tuple[LocalServer, int]:
    """Bind `LocalServer` on `preferred_port` or fall back to safe local ports if blocked."""
    global PORT
    target_port = PORT if preferred_port is None else int(preferred_port)
    candidates = [target_port]
    if allow_fallback:
        candidates.extend(p for p in FALLBACK_PORTS if p != target_port)
        candidates.append(0)
    last_exc: OSError | None = None
    for idx, port in enumerate(candidates):
        try:
            srv = LocalServer(('127.0.0.1', port), Handler)
            actual_port = int(srv.server_address[1])
            PORT = actual_port
            return srv, actual_port
        except OSError as exc:
            last_exc = exc
            if idx == len(candidates) - 1:
                raise
    assert last_exc is not None
    raise last_exc


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-browser', action='store_true', help='Used for startup task')
    ap.add_argument('--port', type=int, default=None, help='Preferred local port (default: 8876 with auto-fallback)')
    args = ap.parse_args()
    allow_fallback = args.port is None
    srv, actual_port = bind_local_server(args.port, allow_fallback=allow_fallback)
    if allow_fallback and actual_port != DEFAULT_PORT:
        print(f'Notice: default port {DEFAULT_PORT} is unavailable (reserved or in use); '
              f'switched to http://127.0.0.1:{actual_port}', flush=True)
    print(f'InterviewDigest local dashboard: http://127.0.0.1:{actual_port}', flush=True)
    if not args.no_browser:
        webbrowser.open(f'http://127.0.0.1:{actual_port}')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
