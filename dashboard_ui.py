"""Server-rendered reader layout; state changes remain in web_dashboard."""
import datetime as dt
import hashlib
from html import escape as h
from pathlib import Path
import re
from urllib.parse import urlencode

TRASH_ICON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/></svg>'
SOURCES = [
    ('tim', 'Tim Ferriss', 'TF', 'Tim Ferriss'),
    ('lex', 'Lex Fridman', 'LF', 'Lex Fridman'),
    ('iltb', 'Invest Like the Best', 'IB', 'Invest Like the Best'),
    ('mib', 'Masters in Business', 'MB', 'Masters in Business'),
    ('odd', 'Odd Lots', 'OL', 'Odd Lots'),
    ('meb', 'The Meb Faber Show', 'MF', 'Meb Faber'),
    ('big', 'Big Technology', 'BT', 'Big Technology'),
    ('guy', 'How I Built This', 'GR', 'Guy Raz'),
    ('tip', 'TIP', 'TIP', "Investor's Podcast"),
    ('manual', '未分类手动录入', '＋', '手动导入'),
]
SOURCE_UI_META = {
    'tim': ('primary', '#596270'),
    'lex': ('primary', '#596270'),
    'iltb': ('primary', '#596270'),
    'mib': ('primary', '#596270'),
    'odd': ('primary', '#634c9a'),
    'meb': ('primary', '#3a7d9e'),
    'big': ('secondary', '#353e49'),
    'tip': ('secondary', '#ad9159'),
    'guy': ('manual', '#596270'),
    'manual': ('manual', '#596270'),
}
VIEWS = {
    'all': '全部',
    'pending': '待选题',
    'topics': '待确认选题',
    'review': '草稿待审',
    'archived': '已归档',
    'failed': '生成失败',
    'running': '生成中',
    'skipped': '已跳过',
}


def _short_label(name: str) -> str:
    cleaned = re.sub(r'\s*-\s*Official Transcripts.*$', '', name, flags=re.I)
    cleaned = re.sub(r'\s*-\s*Patrick O\'Shaughnessy$', '', cleaned, flags=re.I)
    return cleaned.strip() or name


def _auto_initials(label: str) -> str:
    words = [w for w in re.findall(r'[A-Za-z0-9]+', label) if w.lower() not in ('the', 'and', 'of', 'in', 'with')]
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    if words:
        return words[0][:2].upper()
    return label[:2]


def load_sources(w=None) -> list[dict]:
    """Merge built-in UI source metadata with auto_sources.json dynamically."""
    cfg = w.read_json(w.ROOT / 'auto_sources.json', {}) if w is not None else {}
    configured = cfg.get('sources', []) if isinstance(cfg, dict) else []
    builtin_entries = []
    for key, label, initials, match in SOURCES:
        group, color = SOURCE_UI_META.get(key, ('primary', '#596270'))
        builtin_entries.append({
            'key': key,
            'label': label,
            'initials': initials,
            'match': match,
            'group': group,
            'color': color,
            'manual_only': key in ('guy', 'manual'),
            'raw_names': [],
        })
    if not configured:
        return builtin_entries

    matched_keys: set[str] = set()
    extras: list[dict] = []
    for src in configured:
        if not isinstance(src, dict) or not src.get('name'):
            continue
        name = str(src['name'])
        enabled = bool(src.get('enabled', True))
        found = next((e for e in builtin_entries if e['match'] in name or name == e['label']), None)
        if found:
            matched_keys.add(found['key'])
            found['raw_names'].append(name)
            if src.get('ui_label'):
                found['label'] = str(src['ui_label'])
            if src.get('ui_initials'):
                found['initials'] = str(src['ui_initials'])
            if src.get('ui_color'):
                found['color'] = str(src['ui_color'])
            if src.get('ui_group') in ('primary', 'secondary', 'manual'):
                found['group'] = src['ui_group']
            elif not enabled:
                found['group'] = 'manual'
            found['manual_only'] = not enabled
        else:
            key = str(src.get('ui_key') or ('src_' + hashlib.md5(name.encode()).hexdigest()[:6]))
            label = str(src.get('ui_label') or _short_label(name))
            initials = str(src.get('ui_initials') or _auto_initials(label))
            group = str(src.get('ui_group') or ('manual' if not enabled else 'primary'))
            color = str(src.get('ui_color') or '#476582')
            extras.append({
                'key': key,
                'label': label,
                'initials': initials,
                'match': name,
                'group': group if group in ('primary', 'secondary', 'manual') else 'primary',
                'color': color,
                'manual_only': not enabled,
                'raw_names': [name],
            })

    merged = [e for e in builtin_entries if e['key'] != 'manual']
    merged.extend(extras)
    merged.append(next(e for e in builtin_entries if e['key'] == 'manual'))
    return merged


def source_entry(meta, w=None) -> dict:
    name = str(meta.get('source', ''))
    entries = load_sources(w)
    return next((e for e in entries if e['match'] in name or name == e['label'] or name in e.get('raw_names', [])),
                entries[-1])


def source_key(meta, w=None):
    return source_entry(meta, w)['key']


def source_options(selected='', w=None):
    entries = load_sources(w)
    return ''.join(f'<option value="{h(e["key"], quote=True)}"{" selected" if e["key"] == selected else ""}>{h(e["label"])}</option>'
                   for e in entries)


def status_key(row):
    return {
        '草稿待审核': 'review',
        '已归档': 'archived',
        '已跳过': 'skipped',
        '生成中': 'running',
        '选题已就绪': 'topics',
        '选题失败': 'failed',
        '生成失败': 'failed',
    }.get(row.get('status', ''), 'pending')


def row_time(w, row):
    value = row['meta'].get('published', '')
    try:
        date = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if date.tzinfo is None:
            date = date.replace(tzinfo=dt.timezone.utc)
        return date.astimezone(dt.timezone(dt.timedelta(hours=8)))
    except (ValueError, TypeError):
        path = Path(row['meta'].get('path') or w.ROOT / 'auto_inbox' / (row['id'] + '.txt'))
        return dt.datetime.fromtimestamp(path.stat().st_mtime if path.is_file() else 0,
                                         tz=dt.timezone(dt.timedelta(hours=8)))


def format_chars(chars: int) -> str:
    if not chars:
        return ''
    if chars >= 10000:
        return f'{chars / 10000:.1f}万字'
    if chars >= 1000:
        return f'{chars / 1000:.1f}千字'
    return f'{chars}字'


def url(params, **changes):
    values = dict(params, **changes)
    return '/?' + urlencode({k: v for k, v in values.items() if v != ''})


def form(w, action, label, iid='', *, extra=(), back='/', variant='',
         submit_type=False, disabled=None, confirm=''):
    fields = [('csrf', w.SECRET), ('episode_id', iid), ('return_to', back), *extra]
    is_disabled = bool(w.ACTIVE.get('kind')) if disabled is None else bool(disabled)
    type_attr = ' type="submit"' if submit_type else ''
    confirm_attr = f' data-confirm="{h(confirm, quote=True)}"' if confirm else ''
    return (f'<form class="inline-form" method="post" action="/{action}"{confirm_attr}>' +
            ''.join(f'<input type="hidden" name="{h(k)}" value="{h(str(v), quote=True)}">' for k, v in fields) +
            f'<button class="btn {variant}"{type_attr}{" disabled" if is_disabled else ""}>{h(label)}</button></form>')


def document(title, body, refresh=False, w=None, body_class=''):
    css_v = w.asset_version('dashboard.css') if w is not None and hasattr(w, 'asset_version') else '1'
    js_v = w.asset_version('dashboard.js') if w is not None and hasattr(w, 'asset_version') else '1'
    cls_attr = f' class="{h(body_class, quote=True)}"' if body_class else ''
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">' +
            ('<noscript><meta http-equiv="refresh" content="15"></noscript>' if refresh else '') +
            f'<title>{h(title)} · InterviewDigest</title>'
            f'<link rel="stylesheet" href="/static/dashboard.css?v={css_v}">'
            f'<script defer src="/static/dashboard.js?v={js_v}"></script>'
            f'</head><body{cls_attr}>{body}</body></html>')


def _inline_md(escaped_text: str, interactive_anchors: bool = False) -> str:
    out = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', escaped_text)
    out = re.sub(r'`([^`]+)`', r'<code>\1</code>', out)
    if interactive_anchors:
        def _anchor_btn(m):
            phrase = m.group(1)
            if len(re.findall(r'[A-Za-z]{2,}', phrase)) >= 2 or len(phrase) >= 12:
                return f'<button type="button" class="anchor-jump" data-phrase="{phrase}" title="在原文中定位此片段">“{phrase}”</button>'
            return m.group(0)
        out = re.sub(r'“([^”]{4,140})”', _anchor_btn, out)
        out = re.sub(r'&quot;([^&]{4,140})&quot;', _anchor_btn, out)
    return out


def render_markdown_html(md_text: str, *, interactive_anchors: bool = False, checkable: bool = False) -> str:
    lines = md_text.replace('\r\n', '\n').replace('\r', '\n').splitlines()
    out: list[str] = []
    i = 0
    chk_idx = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith('### '):
            out.append(f'<h4>{_inline_md(h(stripped[4:].strip()), interactive_anchors)}</h4>')
            i += 1
            continue
        if stripped.startswith('## '):
            out.append(f'<h3>{_inline_md(h(stripped[3:].strip()), interactive_anchors)}</h3>')
            i += 1
            continue
        if stripped.startswith('# '):
            out.append(f'<h2>{_inline_md(h(stripped[2:].strip()), interactive_anchors)}</h2>')
            i += 1
            continue
        if stripped.startswith('|') and i + 1 < len(lines) and re.match(r'^\|[\s:|-]+\|?\s*$', lines[i + 1].strip()):
            headers = [c.strip() for c in stripped.strip('|').split('|')]
            out.append('<div class="md-table-wrap"><table class="md-table"><thead><tr>')
            for idx_col, col in enumerate(headers):
                out.append(f'<th>{_inline_md(h(col))}</th>')
            if checkable:
                out.append('<th class="chk-col">核对</th>')
            out.append('</tr></thead><tbody>')
            i += 2
            while i < len(lines) and lines[i].strip().startswith('|'):
                cells = [c.strip() for c in lines[i].strip().strip('|').split('|')]
                out.append('<tr>')
                for col_i in range(len(headers)):
                    val = cells[col_i] if col_i < len(cells) else ''
                    out.append(f'<td>{_inline_md(h(val), interactive_anchors)}</td>')
                if checkable:
                    chk_idx += 1
                    out.append(f'<td class="chk-col"><input type="checkbox" class="check-item" data-chk-id="row-{chk_idx}" aria-label="标记第 {chk_idx} 项已核对"></td>')
                out.append('</tr>')
                i += 1
            out.append('</tbody></table></div>')
            continue
        if stripped.startswith(('- ', '* ')):
            out.append('<ul class="md-list">')
            while i < len(lines) and lines[i].strip().startswith(('- ', '* ')):
                item = lines[i].strip()[2:].strip()
                item_html = _inline_md(h(item), interactive_anchors)
                if checkable:
                    chk_idx += 1
                    out.append(f'<li class="chk-li"><label><input type="checkbox" class="check-item" data-chk-id="li-{chk_idx}"><span>{item_html}</span></label></li>')
                else:
                    out.append(f'<li>{item_html}</li>')
                i += 1
            out.append('</ul>')
            continue
        if stripped.startswith('> '):
            out.append(f'<blockquote>{_inline_md(h(stripped[2:].strip()), interactive_anchors)}</blockquote>')
            i += 1
            continue
        para_lines = [stripped]
        i += 1
        while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith(('#', '|', '- ', '* ', '> ')):
            para_lines.append(lines[i].strip())
            i += 1
        out.append(f'<p>{_inline_md(h(" ".join(para_lines)), interactive_anchors)}</p>')
    return '\n'.join(out)


_ASPECT_CHOICES = ('21:9', '16:9', '4:3', '3:2', '1:1', '3:4', '9:16')


def _render_images_panel(w, iid: str, tid: str, image_manifest: dict, headings: list[str],
                         key_status: dict, preview_busy: bool, *, cover_ref_active: bool = False) -> str:
    slots = [s for s in image_manifest.get('slots', []) if isinstance(s, dict)]
    ready_count = sum(1 for s in slots if s.get('status') == 'ready' and s.get('exists'))
    key_ok = bool(key_status.get('configured'))
    model_name = str(image_manifest.get('model') or 'gemini-3.1-flash-image-preview')
    global_busy = bool(w.ACTIVE.get('kind'))
    back_url = f'/preview/{iid}/{tid}?drawer=images'

    parts: list[str] = ['<div class="img-status-bar">']
    parts.append(f'<div class="img-status-row"><span class="fine">生图模型：<code>{h(model_name)}</code></span>')
    if key_ok:
        src_note = str(key_status.get('source') or '')
        parts.append(f'<span class="diag-badge ok" title="{h(src_note, quote=True)}">Gemini Key 已配置</span>')
    else:
        parts.append('<span class="diag-badge warn">未配置 Gemini Key</span>')
    parts.append('</div>')
    cover_mode_txt = '横版访谈金句卡（已挂载参考图）' if cover_ref_active else '默认社论插画'
    parts.append(f'<p class="fine">封面基准：{cover_mode_txt}</p>')
    if not key_ok:
        parts.append(f'<p class="fine">{h(str(key_status.get("hint", "请先配置 Gemini API Key")))}</p>')
    parts.append('</div>')

    if preview_busy:
        kind_label = '规划配图方案' if w.ACTIVE.get('kind') == 'image_plan' else '生成 Gemini 配图'
        parts.append(
            '<div class="img-running-box" id="preview-task-box">'
            f'<div class="img-running-head"><strong id="preview-task-state">正在{kind_label}…</strong>'
            '<span class="fine" id="preview-task-elapsed"></span></div>'
            '<pre class="log img-task-log" id="preview-task-log"></pre>'
            + form(w, 'cancel', '中止任务', back=back_url, variant='danger', submit_type=True, disabled=False) +
            '</div>'
        )

    parts.append('<div class="img-toolbar">')
    plan_label = '重新规划方案' if slots else '规划配图方案'
    plan_extra = [('topic_id', tid), ('force', '1')] if slots else [('topic_id', tid)]
    plan_confirm = '重新规划会重置当前配图描述，确认继续？' if slots else ''
    parts.append(form(w, 'images/plan', plan_label, iid, extra=plan_extra, back=back_url,
                      submit_type=True, disabled=global_busy, confirm=plan_confirm))

    gen_disabled = global_busy or (not key_ok)
    parts.append(form(w, 'images/generate', '一键生成全部配图', iid, extra=[('topic_id', tid)],
                      back=back_url, variant='primary', submit_type=True, disabled=gen_disabled))
    if ready_count > 0:
        parts.append(f'<a class="btn" href="/draft-images-zip/{iid}/{tid}">打包下载 ({ready_count})</a>')
    parts.append('</div>')

    if not slots:
        parts.append(
            '<p class="muted img-empty-hint">'
            '点击「规划配图方案」由模型根据文章结构生成封面与文内图方案，也可直接点击「一键生成全部配图」。'
            '</p>'
        )
        return ''.join(parts)

    parts.append('<div class="img-slot-list">')
    for slot in slots:
        sid = str(slot.get('id') or '')
        role = str(slot.get('role') or 'inline')
        label = str(slot.get('label') or sid)
        ratio = str(slot.get('aspect_ratio') or ('21:9' if role == 'cover' else '16:9'))
        status = str(slot.get('status') or 'planned')
        fname = str(slot.get('file') or '')
        exists = bool(slot.get('exists')) and bool(fname)
        mtime = int(slot.get('mtime_ns') or 1)
        caption = str(slot.get('caption') or '')
        prompt = str(slot.get('prompt') or '')
        after_heading = str(slot.get('after_heading') or '')
        quote_text = str(slot.get('quote_text') or '')
        guest_name = str(slot.get('guest_name') or '')
        guest_role = str(slot.get('guest_role') or '')
        embedded = bool(slot.get('embedded'))
        err_msg = str(slot.get('error') or '')

        badge_cls, badge_txt = (
            ('ok', '已生成') if (status == 'ready' and exists)
            else ('err', '生成失败') if status == 'failed'
            else ('warn', '待生成')
        )
        parts.append('<div class="img-card">')
        parts.append(
            '<div class="img-slot-head">'
            f'<strong>{h(label)}</strong>'
            f'<span class="topic-tag">{h(ratio)}</span>'
            f'<span class="topic-tag">{("自动嵌入" if embedded else "仅封面/备选")}</span>'
            f'<span class="diag-badge {badge_cls}">{badge_txt}</span>'
            '</div>'
        )
        if role == 'cover' and quote_text:
            speaker_meta = ' · '.join(p for p in (guest_name, guest_role) if p)
            parts.append(f'<p class="fine img-caption-line">封面金句：{h(quote_text)}{(" — " + h(speaker_meta)) if speaker_meta else ""}</p>')
        if caption:
            parts.append(f'<p class="fine img-caption-line">图注：{h(caption)}</p>')
        if role != 'cover' and after_heading:
            parts.append(f'<p class="fine img-pos-line">位置：《{h(after_heading)}》首段后</p>')

        if exists:
            img_url = f'/draft-image/{iid}/{tid}/{fname}?v={mtime}'
            parts.append(
                f'<a class="img-thumb-link" href="{h(img_url, quote=True)}" target="_blank" title="新标签页查看大图">'
                f'<img class="img-thumb" src="{h(img_url, quote=True)}" alt="{h(caption or label, quote=True)}"></a>'
            )

        parts.append('<div class="img-card-actions">')
        gen_btn_txt = '重新生成' if exists else '生成此图'
        parts.append(form(
            w, 'images/generate', gen_btn_txt, iid,
            extra=[('topic_id', tid), ('slot', sid), ('force', '1')],
            back=back_url, variant='' if exists else 'primary',
            submit_type=True, disabled=gen_disabled,
        ))
        if exists:
            parts.append(f'<a class="btn" href="/draft-image/{iid}/{tid}/{fname}" download="{iid}_{tid}_{fname}">下载图片</a>')
        parts.append('</div>')

        if err_msg:
            parts.append(f'<p class="failure">{h(err_msg)}</p>')

        parts.append(
            f'<details class="img-edit-details"{"" if exists else " open"}>'
            '<summary>调整提示词、图注与排版位置</summary>'
            '<form class="img-edit-form" method="post" action="/images/update">'
            f'<input type="hidden" name="csrf" value="{h(w.SECRET, quote=True)}">'
            f'<input type="hidden" name="episode_id" value="{h(iid, quote=True)}">'
            f'<input type="hidden" name="topic_id" value="{h(tid, quote=True)}">'
            f'<input type="hidden" name="slot" value="{h(sid, quote=True)}">'
            f'<input type="hidden" name="return_to" value="{h(back_url, quote=True)}">'
            f'<label class="fine">图注<input type="text" name="caption" maxlength="120" value="{h(caption, quote=True)}"></label>'
            '<label class="fine">宽高比<select name="aspect_ratio">'
        )
        ratio_choices = list(_ASPECT_CHOICES)
        if ratio not in ratio_choices:
            ratio_choices.insert(0, ratio)
        for r_opt in ratio_choices:
            parts.append(f'<option value="{h(r_opt, quote=True)}"{" selected" if r_opt == ratio else ""}>{h(r_opt)}</option>')
        parts.append('</select></label>')

        if role == 'cover':
            parts.append(
                f'<label class="fine">封面大字金句（建议10-20字）<input type="text" name="quote_text" maxlength="60" value="{h(quote_text, quote=True)}"></label>'
                f'<label class="fine">受访者姓名<input type="text" name="guest_name" maxlength="40" value="{h(guest_name, quote=True)}"></label>'
                f'<label class="fine">受访者身份/头衔<input type="text" name="guest_role" maxlength="48" value="{h(guest_role, quote=True)}"></label>'
            )
        else:
            parts.append('<label class="fine">插入小节<select name="after_heading">')
            heading_choices = list(headings)
            if after_heading and after_heading not in heading_choices:
                heading_choices.insert(0, after_heading)
            if not heading_choices:
                parts.append('<option value="">正文末尾</option>')
            for hd in heading_choices:
                parts.append(f'<option value="{h(hd, quote=True)}"{" selected" if hd == after_heading else ""}>{h(hd)}</option>')
            parts.append('</select></label>')

        parts.append(
            f'<label class="fine">英文生图提示词<textarea name="prompt" rows="3">{h(prompt)}</textarea></label>'
            f'<label class="img-embed-chk"><input type="checkbox" name="embedded" value="1"{" checked" if embedded else ""}>'
            '<span>嵌入公众号排版预览（勾选后同步写入正文 HTML）</span></label>'
            '<button type="submit" class="btn">保存设置并刷新排版</button>'
            '</form></details></div>'
        )
    parts.append('</div>')
    return ''.join(parts)


def render_preview(w, row: dict, tid: str, article_html: str, md_text: str, chk_text: str, orig_text: str, *,
                   usage: str = '', image_manifest: dict | None = None, headings: list[str] | None = None,
                   key_status: dict | None = None, active_drawer: str = 'check', active_task: dict | None = None,
                   cover_ref_active: bool = False) -> str:
    iid = row['id']
    meta = row.get('meta', {})
    title = str(meta.get('title', '公众号草稿预览'))
    src_info = source_entry(meta, w)
    archived = bool(row.get('archived'))
    chk_html = render_markdown_html(chk_text, interactive_anchors=True, checkable=True) if chk_text else '<p class="muted">暂无编辑复核清单。</p>'
    orig_paras = [p for p in orig_text.replace('\r\n', '\n').split('\n') if p.strip()]
    orig_html = ''.join(f'<p class="orig-line">{h(p)}</p>' for p in orig_paras) if orig_paras else '<p class="muted">未找到原文文件。</p>'
    archive_btn = (form(w, 'unarchive', '取消归档', iid, back=f'/preview/{iid}/{tid}', disabled=False)
                   if archived else form(w, 'archive', '标记已发布 / 归档', iid, back=f'/preview/{iid}/{tid}', disabled=False))

    manifest = image_manifest if isinstance(image_manifest, dict) else {}
    slots = [s for s in manifest.get('slots', []) if isinstance(s, dict)]
    ready_imgs = sum(1 for s in slots if s.get('status') == 'ready' and s.get('exists'))
    img_btn_label = f'配图 ({ready_imgs}/{len(slots)})' if slots else '配图生成'

    task_info = active_task if isinstance(active_task, dict) else {}
    preview_busy = (
        task_info.get('kind') in ('image_plan', 'image_generate')
        and task_info.get('episode_id') == iid
        and task_info.get('topic_id') == tid
    )
    active_tab = active_drawer if active_drawer in ('check', 'original', 'images') else 'check'
    if preview_busy:
        active_tab = 'images'
    images_html = _render_images_panel(
        w, iid, tid, manifest, list(headings or []),
        key_status if isinstance(key_status, dict) else {'configured': False, 'hint': '请配置 Gemini API Key'},
        preview_busy,
        cover_ref_active=cover_ref_active,
    )

    body = (
        '<header class="preview-bar">'
        '<div class="preview-bar-left">'
        '<a class="btn" href="/?selected=' + h(iid, quote=True) + '">← 工作台</a>'
        '<div class="preview-meta">'
        f'<strong>{h(title)}</strong>'
        f'<span class="fine">{h(src_info["label"])} · {"全文译介" if tid == "full" else tid}{" · " + h(usage) if usage else ""}</span>'
        '</div></div>'
        '<div class="preview-bar-actions">'
        '<button type="button" class="btn primary" id="copy-rich-btn">复制公众号富文本</button>'
        '<button type="button" class="btn" id="copy-md-btn">复制 Markdown</button>'
        f'<a class="btn" href="/markdown/{iid}/{tid}" download="wechat_{iid}_{tid}.md">下载 MD</a>'
        f'<a class="btn" href="/draft/{iid}/{tid}" target="_blank">纯净稿件</a>'
        f'<button type="button" class="btn" id="open-images-drawer-btn">{h(img_btn_label)}</button>'
        '<button type="button" class="btn" id="toggle-drawer-btn" aria-expanded="true">对照复核 / 原文</button>'
        + archive_btn +
        '</div></header>'
        '<main class="preview-shell" data-draft-key="' + h(f'{iid}:{tid}', quote=True) + '"'
        f' data-episode-id="{h(iid, quote=True)}" data-busy="{"1" if preview_busy else "0"}"'
        f' data-started-at="{h(str(task_info.get("started_at", "")), quote=True)}">'
        '<section class="preview-article-pane" aria-label="公众号文章排版">'
        '<div class="preview-paper"><div id="preview-article">' + article_html + '</div></div>'
        '</section>'
        f'<aside class="preview-drawer" id="preview-drawer" data-default-tab="{h(active_tab, quote=True)}" aria-label="编辑复核与配图">'
        '<div class="drawer-tabs" role="tablist">'
        f'<button type="button" class="drawer-tab{" active" if active_tab == "check" else ""}" data-drawer-tab="check">编辑复核清单</button>'
        f'<button type="button" class="drawer-tab{" active" if active_tab == "original" else ""}" data-drawer-tab="original">英文原文对照</button>'
        f'<button type="button" class="drawer-tab{" active" if active_tab == "images" else ""}" data-drawer-tab="images">公众号配图</button>'
        '</div>'
        f'<div class="drawer-panel{" active" if active_tab == "check" else ""}" data-drawer-panel="check">'
        '<p class="fine">点击英文引号短语可自动定位到原文对应段落；勾选框保存在本地浏览器。</p>'
        f'<div class="md-body">{chk_html}</div>'
        '</div>'
        f'<div class="drawer-panel{" active" if active_tab == "original" else ""}" data-drawer-panel="original">'
        '<div class="orig-search-bar">'
        '<input type="search" id="orig-search-input" placeholder="搜索英文关键词或定位词…">'
        '<button type="button" class="btn" id="orig-prev-btn" title="上一个匹配">↑</button>'
        '<button type="button" class="btn" id="orig-next-btn" title="下一个匹配">↓</button>'
        '<span class="fine" id="orig-match-count"></span>'
        '</div>'
        f'<div class="orig-body" id="orig-body">{orig_html}</div>'
        '</div>'
        f'<div class="drawer-panel{" active" if active_tab == "images" else ""}" data-drawer-panel="images">'
        f'{images_html}'
        '</div></aside></main>'
        f'<textarea id="raw-markdown-source" hidden>{h(md_text)}</textarea>'
        '<div id="toast-banner" class="toast" role="status" aria-live="polite"></div>'
    )
    return document(f'审稿预览 · {title}', body, refresh=False, w=w, body_class='preview-mode')


def render_text_reader(w, row: dict, heading: str, text: str, raw_url: str, *, kind: str = 'original') -> str:
    iid = row['id']
    title = str(row.get('meta', {}).get('title', iid))
    if kind == 'markdown':
        body_html = f'<div class="md-body">{render_markdown_html(text)}</div>'
        search_bar = ''
    else:
        paras = [p for p in text.replace('\r\n', '\n').split('\n') if p.strip()]
        body_html = '<div class="orig-body" id="orig-body">' + ''.join(f'<p class="orig-line">{h(p)}</p>' for p in paras) + '</div>'
        search_bar = (
            '<div class="orig-search-bar">'
            '<input type="search" id="orig-search-input" placeholder="在原文中搜索关键词…">'
            '<button type="button" class="btn" id="orig-prev-btn">↑</button>'
            '<button type="button" class="btn" id="orig-next-btn">↓</button>'
            '<span class="fine" id="orig-match-count"></span>'
            '</div>'
        )
    content = (
        '<header class="app-header"><a class="brand" href="/">◉ <strong>InterviewDigest</strong></a>'
        f'<span class="header-sub">{h(heading)}</span>'
        '<div class="header-actions">'
        f'<a class="btn" href="{h(raw_url, quote=True)}" target="_blank">打开纯文本 ↗</a>'
        f'<a class="btn primary" href="/?selected={h(iid, quote=True)}">返回工作台</a>'
        '</div></header>'
        '<main class="reader-doc"><article class="reader-doc-card">'
        f'<h1>{h(title)}</h1>'
        f'<p class="muted">{h(heading)} · 共 {len(text):,} 字符</p>'
        f'{search_bar}{body_html}'
        '</article></main>'
    )
    return document(f'{heading} · {title}', content, refresh=False, w=w)


def detail(w, row, params):
    back = url(params)
    if row is None:
        return '<section class="article-detail"><div class="empty"><h2>选择一篇文章</h2><p>查看全文、选题和任务记录。</p></div></section>'
    iid, meta = row['id'], row['meta']
    key = status_key(row)
    src_info = source_entry(meta, w)
    active_iid = w.ACTIVE.get('episode_id', '')
    global_busy = bool(w.ACTIVE.get('kind'))
    this_busy = global_busy and active_iid == iid
    delete_url = '/delete/' + iid + '?' + urlencode({'return_to': back})
    chars_text = format_chars(row.get('chars', 0))
    meta_parts = [src_info['label'], '手动录入' if meta.get('source_type') == 'manual' else '订阅采集']
    if chars_text:
        meta_parts.append(chars_text)

    parts = ['<section class="article-detail"><div class="detail-toolbar"><strong>文章详情</strong>',
             (form(w, 'restore', '恢复文章', iid, back=back, disabled=this_busy) if row.get('trashed') else
              f'<a class="btn danger" href="{h(delete_url, quote=True)}">删除文章</a>'),
             f'<a class="icon-btn" aria-label="收起文章详情" href="{h(url(params, selected="none"), quote=True)}">×</a></div>',
             '<div class="detail-scroll">', f'<h2 class="detail-title">{h(str(meta.get("title", "未命名访谈")))}</h2>',
             f'<p class="muted">{h(" · ".join(meta_parts))}</p>',
             f'<span class="badge {key}">{"已移入回收站" if row.get("trashed") else VIEWS[key]}</span>']
    if row.get('trashed'):
        parts.append('<p class="muted">原文、选题与草稿均保留。恢复后可继续制作。</p>')
    elif row.get('archived'):
        parts.append('<p class="fine">已标记发布/归档，定时自动选题将跳过本文。</p>')
    else:
        parts.append('<p class="fine">删除后移入回收站，可恢复。</p>')
    if meta.get('duplicate_files'):
        parts.append(f'<p class="fine">已自动合并 {len(meta["duplicate_files"])} 份完全相同的重复手动文件。</p>')

    tab = params.get('tab', 'full')
    parts.append('<nav class="detail-tabs" aria-label="文章内容">')
    for t, label in [('full', '全文译介'), ('topics', '选题方向')]:
        parts.append(f'<a class="{"active" if tab == t else ""}" href="{h(url(params, tab=t), quote=True)}">{label}</a>')
    parts.append('</nav>')
    if row.get('status') in ('生成失败', '选题失败'):
        parts.append('<p class="failure">最近一次生成失败，原文已保留。请查看下方当前文章日志后重试。</p>')

    if tab != 'topics':
        parts.append('<div class="output-panel"><h3>全文译介</h3>')
        draft = w.latest_draft(iid, 'full')
        if draft:
            state_desc = '已发布 / 归档' if row.get('archived') else '已生成 · 待人工审核'
            parts.append(f'<p class="muted">{state_desc}</p>'
                         f'<a class="btn primary wide" target="_blank" href="/preview/{iid}/full">审稿与复制预览</a>'
                         '<div class="preview-sub-links">'
                         f'<a class="text-link" target="_blank" href="/draft/{iid}/full">打开文章预览</a>')
            if w.latest_check(iid, 'full'):
                parts.append(f'<a class="text-link" target="_blank" href="/view/check/{iid}/full">排版复核清单</a>')
                parts.append(f'<a class="text-link" target="_blank" href="/check/{iid}/full">查看复核清单</a>')
            parts.append('</div>')
            usage = w.draft_usage_summary(draft)
            if usage:
                parts.append(f'<p class="fine">{h(usage)}</p>')
            if not row.get('trashed'):
                parts.append('<div class="regen-row">' +
                             form(w, 'full', '重新生成全文译介', iid, extra=[('force', '1')], back=back,
                                  submit_type=True, confirm='重新生成全文译介会覆盖当前草稿并消耗模型额度，确认继续？'))
                if global_busy and not this_busy:
                    parts.append(form(w, 'full', '加入队列重跑', iid, extra=[('force', '1'), ('queue', '1')], back=back, disabled=False))
                parts.append('</div>')
        else:
            parts.append('<p class="muted">覆盖整场访谈主要内容，生成会消耗模型额度。</p>')
            if not row.get('trashed'):
                parts.append(form(w, 'full', '生成全文译介', iid, back=back, variant='primary', submit_type=True))
                if global_busy and not this_busy:
                    parts.append(form(w, 'full', '加入任务队列', iid, extra=[('queue', '1')], back=back, disabled=False))
        parts.append('</div>')
        topic_drafts = w.all_topic_drafts(iid)
        if topic_drafts:
            parts.append('<h3>已生成的选题稿</h3>')
        plan_topics = {t.get('id'): t for t in row.get('plan', {}).get('topics', []) if isinstance(t, dict)}
        for tid, tdraft in topic_drafts.items():
            t_title = str(plan_topics.get(tid, {}).get('title', '') or '')
            t_usage = w.draft_usage_summary(tdraft)
            parts.append('<div class="topic-draft-item">'
                         f'<p><strong>{h(tid)}</strong>{(" · " + h(t_title)) if t_title else ""}</p>'
                         f'<p class="fine"><a href="/preview/{iid}/{tid}" target="_blank">审稿预览</a> · '
                         f'<a href="/draft/{iid}/{tid}" target="_blank">预览 {tid} 公众号草稿</a> · '
                         f'<a href="/check/{iid}/{tid}" target="_blank">复核清单</a></p>'
                         + (f'<p class="fine">{h(t_usage)}</p>' if t_usage else '') +
                         '</div>')
    else:
        plan = row.get('plan', {})
        topics = [t for t in plan.get('topics', []) if isinstance(t, dict) and w.TOPIC.fullmatch(str(t.get('id', '')))]
        topic_drafts = w.all_topic_drafts(iid)
        if topics:
            parts.append(f'<form method="post" action="/approve"><input type="hidden" name="csrf" value="{h(w.SECRET)}">'
                         f'<input type="hidden" name="episode_id" value="{iid}"><input type="hidden" name="return_to" value="{h(back, quote=True)}">')
            recommended = plan.get('recommended_ids', [])
            chosen = next((t['id'] for t in topics if t['id'] in recommended), topics[0]['id'])
            for t in topics:
                tid_val = t['id']
                badges = []
                if tid_val in recommended:
                    badges.append('<span class="topic-tag rec">★ 推荐</span>')
                if isinstance(t.get('editorial_score'), (int, float)):
                    badges.append(f'<span class="topic-tag">{t["editorial_score"]:.1f}分</span>')
                if t.get('anchor_validation'):
                    badges.append(f'<span class="topic-tag">锚点 {h(str(t["anchor_validation"]))}</span>')
                if tid_val in topic_drafts:
                    badges.append('<span class="topic-tag done">已出稿</span>')
                badge_html = ('<span class="topic-tags">' + ''.join(badges) + '</span>') if badges else ''
                parts.append(f'<label class="topic"><input type="radio" name="topic_id" value="{tid_val}"{" checked" if tid_val == chosen else ""}>'
                             f'<span><strong>{h(tid_val)} · {h(str(t.get("title", "未命名选题")))}</strong>'
                             f'{badge_html}<small>{h(str(t.get("central_question", "")))}</small></span></label>')
            if not row.get('trashed'):
                parts.append(f'<button type="submit" class="btn primary"{" disabled" if global_busy else ""}>批准选题并生成草稿</button>')
            parts.append('</form><p class="preview-sub-links">'
                         f'<a href="/view/plan/{iid}" target="_blank">阅读完整选题规划</a> · '
                         f'<a href="/plan/{iid}" target="_blank">查看完整选题规划</a></p>')
            if not row.get('trashed'):
                parts.append('<div class="regen-row">' +
                             form(w, 'retryplan', '重新生成选题方案', iid, extra=[('force', '1')], back=back,
                                  submit_type=True, confirm='重新生成选题方案会覆盖旧选题并消耗模型额度，确认继续？') +
                             '</div>')
        else:
            parts.append('<p class="muted">原文已入库，生成选题后可选择方向。</p>')
            if not row.get('trashed'):
                parts.append(form(w, 'retryplan', '手动重试选题' if row.get('status') == '选题失败' else '生成选题方案',
                                  iid, back=back, variant='primary', submit_type=True))
                if global_busy and not this_busy:
                    parts.append(form(w, 'retryplan', '加入选题队列', iid, extra=[('queue', '1')], back=back, disabled=False))
        for tid in topic_drafts:
            parts.append(f'<p><a href="/preview/{iid}/{tid}" target="_blank">审稿 {tid}</a> · '
                         f'<a href="/draft/{iid}/{tid}" target="_blank">预览 {tid} 公众号草稿</a></p>')

    if not row.get('trashed'):
        parts.append('<div class="triage-actions">')
        if row.get('generated'):
            if row.get('archived'):
                parts.append(form(w, 'unarchive', '取消归档', iid, back=back, disabled=this_busy))
            else:
                parts.append(form(w, 'archive', '标记已发布 / 归档', iid, back=back, disabled=this_busy))
        if row.get('status') == '已跳过':
            parts.append(form(w, 'unreject', '恢复待选', iid, back=back, disabled=this_busy))
        else:
            parts.append(form(w, 'reject', '暂不制作', iid, back=back, disabled=this_busy))
        parts.append('</div>')
        if row.get('held'):
            parts.append(f'<p class="failure">自动流程已挂起：{h(str(row["held"].get("error", ""))[:240])}</p>' +
                         form(w, 'unhold', '解除失败挂起', iid, back=back, disabled=this_busy))
    if row.get('action', {}).get('message'):
        parts.append(f'<p class="fine">最近操作：{h(row["action"]["message"])}</p>')
    parts.append(f'<div class="source-links"><a target="_blank" href="/view/original/{iid}">阅读原文</a>'
                 f'<a target="_blank" href="/original/{iid}">查看原文 ↗</a>')
    source_url = str(meta.get('url', ''))
    if source_url.startswith(('http://', 'https://')):
        parts.append(f'<a href="{h(source_url, quote=True)}" target="_blank" rel="noopener noreferrer">原始链接 ↗</a>')
    parts.append('</div>')
    if meta.get('source_type') == 'manual' and not row.get('trashed'):
        parts.append(f'<details class="source-assignment"><summary>调整订阅源归类</summary><form method="post" action="/setsource">'
                     f'<input type="hidden" name="csrf" value="{h(w.SECRET)}"><input type="hidden" name="episode_id" value="{iid}">'
                     f'<input type="hidden" name="return_to" value="{h(back, quote=True)}"><select aria-label="订阅源" name="source_key">'
                     + source_options(src_info['key'], w) + f'</select><button class="btn"{" disabled" if this_busy else ""}>保存归类</button></form></details>')
    parts.append('</div></section>')
    return ''.join(parts)


def render(w, view='all', page_number=1, **query):
    params = {k: str(query.get(k, ''))[:300] for k in ('source', 'q', 'days', 'order', 'selected', 'tab', 'logscope')}
    params.update(view=view if view in VIEWS or view in ('trash', 'new') else 'all', page=page_number)
    view = params['view']
    params['days'] = params['days'] if params['days'] in ('7', '30', '90') else ''
    params['order'] = 'oldest' if params['order'] == 'oldest' else 'newest'
    params['tab'] = 'topics' if params['tab'] == 'topics' else 'full'
    params['logscope'] = 'current' if params['logscope'] == 'current' else 'all'

    sources_list = load_sources(w)
    source_keys = {e['key'] for e in sources_list}
    if params['source'] not in source_keys:
        params['source'] = ''

    all_rows = w.episodes(include_trashed=True)
    live = [r for r in all_rows if not r.get('trashed')]
    reports = sorted((w.ROOT / 'logs').glob('source_check_*.json'))
    report = w.read_json(reports[-1], {}) if reports else {}
    new_ids = {item.get('id') for item in report.get('queued', []) if not item.get('would_queue')}
    scope = [r for r in all_rows if bool(r.get('trashed')) == (view == 'trash')]
    if params['source']:
        scope = [r for r in scope if source_key(r['meta'], w) == params['source']]
    if params['q']:
        needle = params['q'].casefold()
        scope = [r for r in scope if needle in (str(r['meta'].get('title', '')) + str(r['meta'].get('source', '')) +
                  ' '.join(str(t.get('title', '')) for t in r.get('plan', {}).get('topics', []) if isinstance(t, dict))).casefold()]
    if params['days']:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(params['days']))
        scope = [r for r in scope if row_time(w, r) >= cutoff]
    filtered = [r for r in scope if (r['id'] in new_ids if view == 'new' else view in ('all', 'trash') or status_key(r) == view)]
    filtered.sort(key=lambda r: (row_time(w, r), r['id']), reverse=params['order'] != 'oldest')
    pages = max(1, (len(filtered) + 19) // 20)
    params['page'] = max(1, min(page_number, pages))
    rows = filtered[(params['page'] - 1) * 20:params['page'] * 20]
    selected = next((r for r in filtered if r['id'] == params['selected']), None)
    if selected is None and params['selected'] != 'none' and rows:
        selected = rows[0]
    params['selected'] = selected['id'] if selected else 'none'
    name = next((e['label'] for e in sources_list if e['key'] == params['source']), '全部订阅')
    back = url(params)

    health_map = w.source_health_map() if hasattr(w, 'source_health_map') else {}
    anomaly_count = sum(1 for v in health_map.values() if v.get('level') in ('error', 'warn'))
    stats = w.usage_stats() if hasattr(w, 'usage_stats') else {}

    reader_cls = 'reader no-detail' if selected is None else 'reader'
    body = [
        '<header class="app-header"><a class="brand" href="/">◉ <strong>InterviewDigest</strong></a>'
        '<span class="header-sub">访谈阅读工作台</span><div class="header-actions">',
        '<button type="button" class="btn icon-help" id="shortcut-help-btn" title="快捷键说明 (?)">?</button>',
        '<a class="btn" href="/manual">＋ 手动录入全文</a>',
        form(w, 'refresh', '更新订阅', back=back, variant='primary', submit_type=True),
        f'</div></header><main class="{reader_cls}">'
        '<aside class="feed-sidebar" aria-label="订阅源导航">'
        '<div class="sidebar-heading">订阅源 <small title="待处理 = 全部未进回收站减去草稿待审、已归档和已跳过">待处理</small></div>'
    ]
    count = lambda rs: sum(status_key(r) not in ('review', 'archived', 'skipped') for r in rs)
    all_active = not params['source'] and view not in ('trash', 'new')
    body.append(f'<a class="feed {"active" if all_active else ""}" href="{h(url(params, source="", view="all", page=1, selected=""), quote=True)}"><span class="feed-icon">▦</span><span>全部订阅</span><span class="count">{count(live)}</span></a>')
    body.append(f'<a class="feed {"active" if view == "new" else ""}" href="{h(url(params, view="new", source="", q="", days="", page=1, selected=""), quote=True)}"><span class="feed-icon">＋</span><span>本次新入库</span><span class="count">{sum(r["id"] in new_ids for r in live)}</span></a>')

    primary_sources = [e for e in sources_list if e['group'] == 'primary']
    secondary_sources = [e for e in sources_list if e['group'] == 'secondary']
    manual_sources = [e for e in sources_list if e['group'] == 'manual']

    def _render_source_link(entry: dict) -> str:
        key = entry['key']
        label = entry['label']
        if key == 'guy':
            label = 'Guy Raz · 仅手动录入'
        elif entry['manual_only'] and key != 'manual':
            label = f'{label} · 仅手动录入' if '仅手动录入' not in label else label
        matched_health = next((health_map[rn] for rn in entry.get('raw_names', []) if rn in health_map), None)
        if matched_health is None and health_map:
            matched_health = next((v for k, v in health_map.items() if entry['match'] in k), None)
        dot_html = ''
        if matched_health and matched_health.get('level') in ('error', 'warn'):
            lvl = matched_health['level']
            dot_html = f'<span class="health-dot {lvl}" aria-hidden="true" title="{h(matched_health["summary"], quote=True)}"></span>'
        cnt = count([r for r in live if source_key(r['meta'], w) == key])
        active_cls = 'active' if params['source'] == key and view != 'trash' else ''
        style_attr = f' style="background:{h(entry["color"], quote=True)}"' if entry.get('color') and key not in SOURCE_UI_META else ''
        return (f'<a class="feed {active_cls}" href="{h(url(params, source=key, view="all" if view == "trash" else view, page=1, selected=""), quote=True)}">'
                f'<span class="feed-icon {h(key, quote=True)}"{style_attr}>{h(entry["initials"])}</span>'
                f'<span class="feed-name">{h(label)}{dot_html}</span>'
                f'<span class="count">{cnt}</span></a>')

    for entry in primary_sources:
        body.append(_render_source_link(entry))
    if secondary_sources:
        body.append('<div class="sidebar-heading secondary">其他来源</div>')
        for entry in secondary_sources:
            body.append(_render_source_link(entry))
    if manual_sources:
        body.append('<div class="sidebar-heading secondary">手动录入</div>')
        for entry in manual_sources:
            body.append(_render_source_link(entry))

    body.append(f'<a class="feed trash-link {"active" if view == "trash" else ""}" href="{h(url(params, view="trash", source="", selected="", page=1), quote=True)}"><span class="feed-icon">♲</span><span>回收站</span><span class="count">{len(all_rows)-len(live)}</span></a>')

    health_summary = f'订阅源检查 · {anomaly_count} 项异常' if anomaly_count else '订阅源检查'
    body.append(
        f'<details class="subscription-health"><summary>{health_summary}</summary>'
        f'<div class="health-diag-bar"><button type="button" class="btn diagnose-trigger" '
        f'data-csrf="{h(w.SECRET, quote=True)}" data-target="diagnose-sidebar-result">一键自查订阅源</button></div>'
        '<div id="diagnose-sidebar-result" class="diagnose-result" hidden></div>'
        + w.source_status_html() + '</details>'
    )
    if stats.get('total_drafts', 0) > 0:
        cost_part = f' · 约 ${stats["month_cost"]:.3f}' if stats.get('month_cost', 0) > 0 else ''
        body.append(
            '<div class="usage-card">'
            f'<div><strong>本月产出</strong> {stats.get("month_drafts", 0)} 篇{h(cost_part)}</div>'
            f'<div class="fine">累计 {stats["total_drafts"]} 篇 · 输入 {stats["total_input"]:,} · 输出 {stats["total_output"]:,}</div>'
            '</div>'
        )
    body.append('</aside>')

    heading = '回收站' if view == 'trash' else '本次新入库' if view == 'new' else name
    body.append(f'<section class="article-column"><div class="list-header"><h1>{h(heading)}</h1><p class="fine">按节目日期排序 · 手动文章按录入时间 · 北京时间</p>')
    selected_source_entry = next((e for e in sources_list if e['key'] == params['source']), None)
    if params['source'] == 'guy':
        body.append('<p class="fine">Guy Raz / How I Built This：仅手动录入，更新订阅不会主动抓取。已有文章保留。</p>')
    elif selected_source_entry and selected_source_entry.get('manual_only') and params['source'] != 'manual':
        body.append(f'<p class="fine">{h(selected_source_entry["label"])}：仅手动录入，更新订阅不会主动抓取。已有文章保留。</p>')
    if view == 'new':
        notice = '更新正在进行，当前展示上一次已完成更新的结果。' if w.ACTIVE.get('kind') == 'refresh' else '最近一次更新订阅成功新增的文章；不含重复或抓取失败的条目。'
        body.append(f'<p class="fine">{notice} 完成时间：{h(w.display_time(report.get("finished_at"))) if report else "尚无更新记录"}</p>')
    issues_info = w.source_issues_summary() if hasattr(w, 'source_issues_summary') else {'issues': [], 'error_count': 0, 'warn_count': 0, 'preflight_error': None}
    issues = issues_info.get('issues', [])
    preflight_err = issues_info.get('preflight_error')
    if view != 'trash' and (preflight_err or issues):
        err_n = int(issues_info.get('error_count', 0))
        warn_n = int(issues_info.get('warn_count', 0))
        open_default = bool(preflight_err)
        summary_parts = []
        if preflight_err:
            summary_parts.append(f'采集预检拦截：{preflight_err.get("message", "代理不可达")}')
        if err_n:
            summary_parts.append(f'{err_n} 项订阅源报错')
        if warn_n:
            summary_parts.append(f'{warn_n} 项告警')
        body.append('<div class="issue-banner" role="region" aria-label="订阅源异常提示">'
                    f'<div class="issue-banner-text"><strong>订阅源异常</strong> · {h(" · ".join(summary_parts))}</div>'
                    '<div class="issue-banner-actions">')
        if issues:
            body.append(f'<button type="button" class="btn" id="toggle-issues-btn" aria-expanded="{"true" if open_default else "false"}">'
                        f'{"收起问题清单" if open_default else "展开问题清单"}</button>')
        if err_n > 0 or preflight_err:
            body.append(form(w, 'retry-sources', '仅重试失败源', extra=[('mode', 'failed')], back=back, variant='primary', submit_type=True))
        body.append(f'<button type="button" class="btn diagnose-trigger" id="run-diagnose-btn" data-csrf="{h(w.SECRET, quote=True)}" data-target="diagnose-result">一键自查</button>'
                    '</div></div>')
        body.append(f'<div id="source-issues-panel" class="issue-panel"{"" if open_default else " hidden"}>')
        for iss in issues:
            streak_txt = ''
            if iss.get('consecutive_failures', 0) > 0:
                last_ok = w.display_time(iss['last_success_at']) if iss.get('last_success_at') else '暂无记录'
                streak_txt = f'连续失败 {iss["consecutive_failures"]} 次 · 上次成功 {last_ok}'
            body.append(
                '<div class="issue-row"><div class="issue-row-main">'
                '<div class="issue-row-head">'
                f'<span class="issue-cat {h(iss["level"], quote=True)}">{h(iss["label"])}</span>'
                f'<strong>{h(iss["short_name"])}</strong>'
                + (f'<span class="fine">{h(streak_txt)}</span>' if streak_txt else '') +
                '</div>'
                f'<div class="issue-msg">{h(iss["summary"])} {h(iss["advice"])}</div>'
                + (f'<details class="technical"><summary>原始报错</summary><pre class="log">{h(iss["raw_error"])}</pre></details>' if iss.get('raw_error') else '') +
                '</div><div class="issue-row-actions">'
                + form(w, 'retry-sources', '单独重试', extra=[('source_name', iss['name'])], back=back, submit_type=True) +
                '</div></div>'
            )
        body.append('<div id="diagnose-result" class="diagnose-result" hidden></div></div>')
    body.append('<form class="search-bar" method="get" action="/" id="filter-form">')
    for key in ('source', 'view'):
        body.append(f'<input type="hidden" name="{key}" value="{h(params[key], quote=True)}">')
    body.append(f'<input type="search" id="search-input" name="q" aria-label="搜索标题、来源或选题" placeholder="搜索标题、来源或选题 ( / )" value="{h(params["q"], quote=True)}"><select name="days" aria-label="日期范围" class="auto-submit">')
    for val, label in [('', '全部时间'), ('7', '最近 7 天'), ('30', '最近 30 天'), ('90', '最近 90 天')]:
        body.append(f'<option value="{val}"{" selected" if params["days"] == val else ""}>{label}</option>')
    body.append('</select><select name="order" aria-label="时间排序" class="auto-submit">')
    for val, label in [('newest', '最新优先'), ('oldest', '最早优先')]:
        body.append(f'<option value="{val}"{" selected" if params["order"] == val else ""}>{label}</option>')
    body.append('</select><button class="btn">筛选</button>')
    if params['q'] or params['days'] or params['source'] or view not in ('all',):
        body.append(f'<a class="btn clear-filter" href="{h(url(params, q="", days="", source="", view="all", page=1, selected=""), quote=True)}" title="清除全部筛选">重置</a>')
    body.append('</form><nav class="status-filters" aria-label="文章状态">')
    if view == 'trash':
        body.append('<span class="fine">删除仅隐藏文章，原文与草稿保留，可随时恢复。</span>')
    else:
        for key, label in [('new', '本次新入库'), *VIEWS.items()]:
            num = sum(r['id'] in new_ids for r in scope) if key == 'new' else len(scope) if key == 'all' else sum(status_key(r) == key for r in scope)
            body.append(f'<a class="filter {"active" if key == view else ""}" href="{h(url(params, view=key, page=1, selected=""), quote=True)}">{label}<span>{num}</span></a>')
    body.append('</nav></div>')

    list_key = f'{params["source"]}|{view}|{params["q"]}|{params["days"]}|{params["order"]}|{params["page"]}'
    body.append(f'<div class="article-list" data-list-key="{h(list_key, quote=True)}">')
    last_date = ''
    for row in rows:
        iid, meta = row['id'], row['meta']
        date = row_time(w, row)
        day = date.strftime('%Y 年 %m 月 %d 日')
        if day != last_date:
            body.append(f'<h2 class="date-divider">{day}</h2>')
            last_date = day
        state = status_key(row)
        select = url(params, selected=iid)
        src_label = source_entry(meta, w)['label']
        chars_chip = format_chars(row.get('chars', 0))
        draft_pills = []
        if row.get('has_full'):
            draft_pills.append('<span class="draft-pill">全文</span>')
        if row.get('topic_draft_ids'):
            draft_pills.append(f'<span class="draft-pill">专题×{len(row["topic_draft_ids"])}</span>')
        body.append(f'<article class="episode article-row {"selected" if iid == params["selected"] else ""}" data-episode-id="{iid}"><a class="row-main" href="{h(select, quote=True)}">'
                    f'<h3>{h(str(meta.get("title", "未命名访谈")))}</h3><div class="row-meta">{h(src_label)} · '
                    f'{"录入 " if meta.get("source_type") == "manual" else ""}{date:%H:%M}'
                    + (f' · {chars_chip}' if chars_chip else '')
                    + ''.join(draft_pills))
        for topic in row.get('plan', {}).get('topics', [])[:2]:
            if isinstance(topic, dict):
                body.append(f'<span class="topic-chip" title="{h(str(topic.get("title", "")), quote=True)}">{h(str(topic.get("title", "")))}</span>')
        body.append('</div></a>')
        target = url(params, selected=iid, tab='topics' if state in ('topics', 'pending') else 'full',
                     logscope='current' if state == 'failed' else params['logscope'])
        body.append(f'<a class="badge {state}" href="{h(target, quote=True)}">{"已删除" if row.get("trashed") else VIEWS[state]}</a>')
        if row.get('trashed'):
            body.append(form(w, 'restore', '恢复', iid, back=back, disabled=False))
        else:
            delete = '/delete/' + iid + '?' + urlencode({'return_to': back})
            body.append(f'<a class="delete-icon" aria-label="删除文章：{h(str(meta.get("title", "")), quote=True)}" href="{h(delete, quote=True)}">{TRASH_ICON}</a>')
        body.append(f'<a class="row-chevron" aria-label="查看详情" href="{h(select, quote=True)}">›</a></article>')
    if not rows:
        body.append('<div class="empty"><h2>暂无符合条件的文章</h2><p>切换来源或状态，或手动录入全文。</p><a class="btn" href="/">清除筛选</a></div>')
    body.append(f'</div><nav class="pagination" aria-label="分页"><span>共 {len(filtered)} 篇 · 第 {params["page"]}/{pages} 页</span>')
    for step, label in [(-1, '上一页'), (1, '下一页')]:
        if 1 <= params['page'] + step <= pages:
            body.append(f'<a class="btn" href="{h(url(params, page=params["page"]+step, selected=""), quote=True)}">{label}</a>')
    body.append('</nav></section><aside class="detail-column" aria-label="文章详情与任务日志">' + detail(w, selected, params))

    log_iid = selected['id'] if params['logscope'] == 'current' and selected else ''
    active_kind = w.ACTIVE.get('kind', '')
    active = bool(active_kind)
    task_kind_labels = {'plan': '选题规划', 'draft': '文章生成', 'refresh': '更新订阅', 'retry_sources': '重试订阅源', 'scan': '采集与规划'}
    state_label = f'运行中 · {task_kind_labels.get(active_kind, active_kind)}' if active else '空闲'
    full_log = '/logs' + ('?' + urlencode({'episode': log_iid}) if log_iid else '')
    queue_items = list(getattr(w, 'TASK_QUEUE', []))

    body.append(
        f'<section class="task-sidebar" aria-label="任务状态与日志" data-busy="{1 if active else 0}" '
        f'data-episode-id="{h(log_iid, quote=True)}" data-logscope="{h(params["logscope"], quote=True)}" '
        f'data-started-at="{h(w.ACTIVE.get("started_at", ""), quote=True)}">'
        '<div class="log-heading"><h2>任务状态与日志</h2>'
        f'<span class="task-state{" running" if active else ""}" id="task-state-label">任务状态：{state_label}</span></div>'
        f'<div class="log-controls"><a class="{"active" if not log_iid else ""}" href="{h(url(params, logscope="all"), quote=True)}">全部任务</a>'
    )
    if selected:
        body.append(f'<a class="{"active" if log_iid else ""}" href="{h(url(params, logscope="current"), quote=True)}">当前文章</a>')
    body.append(f'<a class="expand-log" href="{h(full_log, quote=True)}" target="_blank">展开完整日志 ↗</a></div>')
    if active:
        body.append('<div class="active-task-bar">' +
                    form(w, 'cancel', '中止当前任务', back=back, variant='danger', disabled=False,
                         confirm='确认中止正在运行的后台任务？未完成的草稿不会被保存。') +
                    '<span class="fine" id="task-elapsed"></span></div>')
    if queue_items:
        body.append(f'<div class="queue-box"><strong>等待队列（{len(queue_items)}）</strong><ul>')
        for idx_q, qitem in enumerate(queue_items):
            q_label = task_kind_labels.get(qitem.get('kind', ''), qitem.get('kind', ''))
            q_target = qitem.get('episode_id', '')[:8]
            q_topic = qitem.get('topic_id', '')
            body.append(f'<li><span>{h(q_label)} {h(q_target)} {h(q_topic)}</span>' +
                        form(w, 'cancel', '移除', extra=[('queue_index', str(idx_q))], back=back, disabled=False) +
                        '</li>')
        body.append('</ul></div>')
    body.append(f'<pre class="log" id="task-log-pre">{h(w.log_preview(iid=log_iid))}</pre>')
    last = w.get_state().get('last_task', {})
    if last:
        suffix = '已中止' if last.get('cancelled') else ('完成' if last.get('exit_code') == 0 else '失败')
        last_text = task_kind_labels.get(last.get('kind'), '任务') + suffix
    else:
        last_text = '暂无任务'
    body.append(f'<div class="log-footer">最近任务：{last_text} · {h(w.display_time(last.get("at")))}</div>' +
                '<details class="advanced"><summary>更多任务</summary>' +
                form(w, 'scan', '采集并生成选题', back=back, submit_type=True) +
                '<p class="fine">会消耗模型额度；草稿仍须人工批准。</p></details></section></aside></main>'
                '<dialog id="shortcut-dialog" class="shortcut-dialog" aria-labelledby="shortcut-title">'
                '<div class="shortcut-head"><strong id="shortcut-title">键盘快捷键</strong>'
                '<button type="button" class="icon-btn" id="close-shortcut-btn" aria-label="关闭">×</button></div>'
                '<ul class="shortcut-list">'
                '<li><kbd>j</kbd> / <kbd>↓</kbd><span>下一篇文章</span></li>'
                '<li><kbd>k</kbd> / <kbd>↑</kbd><span>上一篇文章</span></li>'
                '<li><kbd>/</kbd><span>聚焦搜索框</span></li>'
                '<li><kbd>Esc</kbd><span>退出搜索 / 关闭弹窗</span></li>'
                '<li><kbd>?</kbd><span>显示或隐藏此帮助</span></li>'
                '</ul></dialog>')
    return document('阅读工作台', ''.join(body), refresh=active, w=w)
