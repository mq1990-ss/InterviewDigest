"""Daily fetcher for published, *complete* interview transcripts (no model calls).

Sources are explicitly configured in auto_sources.json. Supports:
- Public RSS / HTML / SRT / VTT / PodcastAI transcripts
- Authenticated official transcript pages via local Netscape cookies.txt (user's own account)
- Official YouTube channel/playlist Atom RSS + public caption fetching (no audio/video download)
- Automatic fallback between primary and fallback acquisition modes per source.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html as html_lib
from http.cookiejar import MozillaCookieJar
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import requests

import pipeline as base
import storage

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / "auto_sources.json"
STAGED = ROOT / "auto_inbox"
REPORT = ROOT / "collection_report.json"
STATE = ROOT / "collection_state.json"
UA = base.USER_AGENT

YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def canonical_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("Only HTTP(S) URLs are accepted")
    query = urlencode([(k, v) for k, v in parse_qsl(parsed.query) if not k.lower().startswith(('utm_', 'fbclid', 'gclid'))])
    path = parsed.path.rstrip('/') or '/'
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, '', query, ''))


def allowed_host(url: str, allowed: list[str]) -> bool:
    host = (urlparse(url).hostname or '').lower().strip('.')
    return any(host == x.lower().strip('.') or host.endswith('.' + x.lower().strip('.')) for x in allowed)


def atomic_write(path: Path, value: str):
    storage.atomic_write_text(path, value)


def load_cookie_jar(cookies_file: str) -> MozillaCookieJar | None:
    """Safely load a local Netscape cookies.txt inside ROOT; return None if absent."""
    rel = str(cookies_file or '').strip()
    if not rel:
        return None
    target = (ROOT / rel).resolve()
    if not target.is_relative_to(ROOT.resolve()):
        raise ValueError(f"cookies_file must reside inside project root: {rel}")
    if not target.is_file():
        return None
    jar = MozillaCookieJar(str(target))
    jar.load(ignore_discard=True, ignore_expires=True)
    return jar


def has_login_wall(html: str, source: dict) -> bool:
    selectors = source.get('login_wall_selectors') or []
    if selectors:
        soup = BeautifulSoup(html, 'html.parser')
        if any(node.get_text(' ', strip=True)
               for selector in selectors for node in soup.select(selector)):
            return True
    markers = source.get('login_wall_markers') or []
    if not markers:
        return False
    lowered = html.lower()
    return any(str(m).lower() in lowered for m in markers)


def clean_page_html(html: str, source: dict) -> str:
    if has_login_wall(html, source):
        raise PermissionError('Login required or cookies expired for official transcript page')
    soup = BeautifulSoup(html, 'html.parser')
    for el in soup.select('script,style,noscript,nav,header,footer,aside,form,iframe,button,svg,.comments,.sharedaddy,.related-posts,.post-meta,.social-share'):
        el.decompose()
    selectors = source.get('content_selectors', ['article .entry-content', 'article .post-content', '.entry-content', 'article', 'main'])
    options = []
    for selector in selectors:
        node = soup.select_one(selector)
        if node:
            text = node.get_text('\n', strip=True)
            if text and len(text) > 500:
                options.append((len(text), text))
    if not options:
        raise ValueError('No readable article body found in page; transcript not staged')
    # Prefer the narrowest sufficiently long content area, not the entire site.
    long = sorted((x for x in options if x[0] >= int(source.get('min_chars', 7000))), key=lambda x: x[0])
    raw = (long[0] if long else max(options))[1]
    raw = re.sub(r'(?m)^[ \t]+', '', raw)
    raw = re.sub(r'\n{3,}', '\n\n', raw)
    return raw.strip()


def looks_like_transcript(text: str, source: dict, title: str, url: str) -> tuple[bool, str]:
    min_chars = int(source.get('min_chars', 7000))
    if len(text) < min_chars:
        return False, f'too short ({len(text)} chars; threshold {min_chars})'
    max_chars = int(source.get('max_chars', 400000))
    if len(text) > max_chars:
        return False, f'too long ({len(text)} chars > {max_chars}); manual long-source review needed'
    if len(re.findall(r'\b[a-zA-Z]{3,}\b', text)) < int(source.get('min_english_words', 1000)):
        return False, 'not enough English words for a complete transcript'
    markers = source.get('speaker_markers', [])
    if markers and not any(re.search(marker, text, flags=re.I) for marker in markers):
        return False, 'speaker-turn evidence missing; may be episode notes, not transcript'
    evidence = ' '.join((title, url)).lower()
    accepted = [x.lower() for x in source.get('title_any', [])]
    if accepted and not any(x in evidence for x in accepted):
        return False, 'title/link does not identify transcript'
    return True, 'validated as full-text transcript candidate (not independently fact checked)'


def retrieve_bounded(
    url: str,
    accept: str,
    *,
    max_bytes: int,
    proxy_url: str = '',
    cookies: MozillaCookieJar | None = None,
) -> tuple[bytes, str]:
    """Bounded streamed HTTP fetch with exponential backoff, SSL-EOF retry, and optional cookies."""
    proxies = {'http': proxy_url, 'https': proxy_url} if proxy_url else None
    last_error = None
    attempts = 3
    for attempt in range(attempts):
        headers = {'User-Agent': UA, 'Accept': accept}
        if attempt > 0:
            # Closing keep-alive sockets mitigates transient proxy SSLEOFError drops.
            headers['Connection'] = 'close'
        try:
            with requests.Session() as session:
                if cookies is not None:
                    session.cookies.update(cookies)
                with session.get(
                    url,
                    headers=headers,
                    proxies=proxies,
                    timeout=(12, 35),
                    stream=True,
                    allow_redirects=True,
                ) as response:
                    response.raise_for_status()
                    length = response.headers.get('content-length', '')
                    if length.isdigit() and int(length) > max_bytes:
                        raise ValueError(f'Source larger than {max_bytes} bytes: {url}')
                    data = bytearray()
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if chunk:
                            data.extend(chunk)
                            if len(data) > max_bytes:
                                raise ValueError(f'Source larger than {max_bytes} bytes: {url}')
                    return bytes(data), response.headers.get('content-type', '')
        except ValueError:
            raise
        except requests.RequestException as exc:
            last_error = exc
            if attempt < attempts - 1:
                time.sleep(0.8 * (2 ** attempt))
    raise RuntimeError(f'HTTP fetch failed after {attempts} attempts ({type(last_error).__name__}): {last_error}')


def _matches_transcript_url(href: str, source: dict) -> bool:
    if not href.startswith(('https://', 'http://')):
        return False
    if not allowed_host(href, source['allowed_hosts']):
        return False
    path = urlparse(href).path.lower()
    patterns = source.get('transcript_url_patterns') or []
    if patterns:
        return any(re.search(pat, href, flags=re.I) for pat in patterns)
    return 'transcript' in path


def lex_transcript_link(entry: dict, source: dict) -> str:
    """Find official transcript or episode URL from podcast RSS item metadata."""
    direct = (entry.get('transcript_url') or '').strip()
    if direct and urlparse(direct).scheme in ('https', 'http') and allowed_host(direct, source['allowed_hosts']):
        return direct
    for markup in (entry.get('summary_html') or '', entry.get('body_html') or ''):
        if not markup:
            continue
        decoded = html_lib.unescape(markup)
        soup = BeautifulSoup(decoded, 'html.parser')
        for anchor in soup.find_all('a', href=True):
            href = anchor['href'].strip()
            if _matches_transcript_url(href, source):
                return href
        for match in re.findall(r'https?://[^\s<>"\']+', decoded):
            href = match.rstrip('.,;)\\')
            if _matches_transcript_url(href, source):
                return href
    return ''


def parse_podcastai_page(raw: bytes, source: dict) -> list[dict]:
    """Read publicly embedded episode metadata from the publisher's page."""
    node = BeautifulSoup(raw, 'html.parser').find('script', id='__NUXT_DATA__')
    if node is None:
        raise ValueError('Publisher page no longer contains episode metadata')
    values = json.loads(node.string)
    entries = []
    for value in values:
        if not isinstance(value, dict) or not all(k in value for k in ('handle', 'title', 'publishedAt', 'transcriptURL')):
            continue
        fields = {k: values[value[k]] for k in ('handle', 'title', 'publishedAt', 'transcriptURL')}
        if not re.fullmatch(r'[A-Za-z0-9_-]+', fields['handle']):
            raise ValueError('Invalid publisher episode handle')
        entries.append({'title': fields['title'], 'key': fields['handle'],
                        'link': source['feed_url'].rstrip('/') + '/episodes/' + fields['handle'],
                        'published': base.parse_publication_date(fields['publishedAt']),
                        'transcript_url': fields['transcriptURL'], 'body_html': '', 'summary_html': ''})
    if not entries:
        raise ValueError('Publisher page contains no dated episodes')
    return entries


def resolve_youtube_feed_url(url: str, *, proxy_url: str = '') -> str:
    """Resolve a YouTube channel/handle URL into its official Atom feed URL."""
    parsed = urlparse(url.strip())
    if not allowed_host(url, list(YOUTUBE_HOSTS)):
        raise ValueError(f'Unapproved YouTube host: {url}')
    if '/feeds/videos.xml' in parsed.path:
        return url.strip()
    m = re.search(r'/channel/(UC[A-Za-z0-9_-]{20,})', parsed.path)
    if m:
        return f'https://www.youtube.com/feeds/videos.xml?channel_id={m.group(1)}'
    qs = dict(parse_qsl(parsed.query))
    if qs.get('list'):
        return f'https://www.youtube.com/feeds/videos.xml?playlist_id={qs["list"]}'
    raw, _ = retrieve_bounded(url, 'text/html, */*', max_bytes=4_000_000, proxy_url=proxy_url)
    html = raw.decode('utf-8', errors='replace')
    rss_match = re.search(r'https://www\.youtube\.com/feeds/videos\.xml\?(?:channel_id|playlist_id)=[A-Za-z0-9_-]+', html)
    if rss_match:
        return rss_match.group(0)
    cid_match = re.search(r'"(?:externalId|channelId|browseId)"\s*:\s*"(UC[A-Za-z0-9_-]{20,})"', html)
    if cid_match:
        return f'https://www.youtube.com/feeds/videos.xml?channel_id={cid_match.group(1)}'
    raise ValueError(f'Could not resolve YouTube channel RSS from: {url}')


def parse_youtube_atom(xml: bytes) -> list[dict]:
    """Parse official YouTube Atom feed entries with video IDs."""
    root = ET.fromstring(xml)
    entries = []
    for entry in root.findall('.//{*}entry'):
        title = base.child_text(entry, 'title') or 'Untitled'
        vid = base.child_text(entry, 'videoId')
        link = ''
        for child in entry:
            if child.tag.split('}')[-1] == 'link' and child.get('href'):
                link = child.get('href', '')
                break
        if not link and vid:
            link = f'https://www.youtube.com/watch?v={vid}'
        if not vid and link:
            qs = dict(parse_qsl(urlparse(link).query))
            vid = qs.get('v', '')
        published = base.child_text(entry, 'published') or base.child_text(entry, 'updated')
        if not vid:
            continue
        entries.append({
            'title': title,
            'key': vid,
            'video_id': vid,
            'link': link,
            'published': base.parse_publication_date(published),
            'transcript_url': '',
            'body_html': '',
            'summary_html': '',
        })
    return entries


def _fetch_youtube_via_api(video_id: str, *, proxy_url: str = '', languages=('en', 'en-US', 'en-GB')) -> str:
    from youtube_transcript_api import YouTubeTranscriptApi
    proxies = {'http': proxy_url, 'https': proxy_url} if proxy_url else None
    snippets = None
    # Support both youtube-transcript-api >= 1.0 (instance API) and 0.6.x (class API).
    if hasattr(YouTubeTranscriptApi, 'list_transcripts'):
        transcript_list = YouTubeTranscriptApi.list_transcripts(video_id, proxies=proxies)
        try:
            tr = transcript_list.find_manually_created_transcript(list(languages))
        except Exception:
            tr = transcript_list.find_generated_transcript(list(languages))
        snippets = tr.fetch()
    else:
        proxy_cfg = None
        if proxy_url:
            try:
                from youtube_transcript_api.proxies import GenericProxyConfig
                proxy_cfg = GenericProxyConfig(http_url=proxy_url, https_url=proxy_url)
            except Exception:
                proxy_cfg = None
        api = YouTubeTranscriptApi(proxy_config=proxy_cfg) if proxy_cfg else YouTubeTranscriptApi()
        transcript_list = api.list(video_id)
        try:
            tr = transcript_list.find_manually_created_transcript(list(languages))
        except Exception:
            tr = transcript_list.find_generated_transcript(list(languages))
        snippets = tr.fetch()
    lines = []
    for seg in snippets:
        val = seg.get('text', '') if isinstance(seg, dict) else getattr(seg, 'text', '')
        val = re.sub(r'\s+', ' ', str(val)).strip()
        if val:
            lines.append(val)
    text = '\n'.join(lines).strip()
    if not text:
        raise ValueError(f'Empty YouTube caption track for {video_id}')
    return text


def _fetch_youtube_via_ytdlp(video_id: str, *, proxy_url: str = '') -> str:
    exe = shutil.which('yt-dlp') or shutil.which('yt-dlp.exe')
    if not exe:
        raise FileNotFoundError('yt-dlp not found in PATH')
    url = f'https://www.youtube.com/watch?v={video_id}'
    with tempfile.TemporaryDirectory(prefix='yt_sub_') as td:
        cmd = [
            exe, '--skip-download', '--write-sub', '--write-auto-sub',
            '--sub-langs', 'en,en-US,en-GB,en.*', '--sub-format', 'vtt',
            '--no-playlist', '-o', str(Path(td) / '%(id)s.%(ext)s'),
        ]
        if proxy_url:
            cmd.extend(['--proxy', proxy_url])
        cmd.append(url)
        cp = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90)
        vtts = sorted(Path(td).glob('*.vtt'))
        if not vtts:
            raise RuntimeError(f'yt-dlp returned no English captions (rc={cp.returncode}): {(cp.stderr or cp.stdout)[-300:]}')
        cleaned = base.clean_vtt(vtts[0].read_text(encoding='utf-8-sig', errors='replace'))
        if not cleaned.strip():
            raise ValueError(f'Empty VTT captions from yt-dlp for {video_id}')
        return cleaned.strip()


def fetch_youtube_transcript(video_id: str, *, proxy_url: str = '') -> str:
    """Fetch public YouTube English captions without downloading audio or video."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{6,20}', str(video_id or '')):
        raise ValueError(f'Invalid YouTube video ID: {video_id}')
    errors = []
    try:
        return _fetch_youtube_via_api(video_id, proxy_url=proxy_url)
    except Exception as exc:
        errors.append(f'youtube_transcript_api: {type(exc).__name__}: {exc}')
    try:
        return _fetch_youtube_via_ytdlp(video_id, proxy_url=proxy_url)
    except Exception as exc:
        errors.append(f'yt-dlp: {type(exc).__name__}: {exc}')
    raise RuntimeError('YouTube caption fetch failed (install youtube-transcript-api or yt-dlp): ' + ' | '.join(errors))


def clean_srt(text: str) -> str:
    """Keep every subtitle cue, including repeated speech; discard only cue metadata."""
    cues = []
    for block in re.split(r'\n\s*\n', text.replace('\r\n', '\n').strip()):
        lines = block.splitlines()
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        if not lines or not re.fullmatch(r'\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}.*', lines[0].strip()):
            raise ValueError('Malformed SRT cue; refusing partial transcript')
        body = '\n'.join(lines[1:]).strip()
        if not body:
            raise ValueError('Empty SRT cue')
        cues.append(body)
    return '\n'.join(cues)


def clean_podcastai_transcript(text: str) -> str:
    data = json.loads(text)
    channels = data['results']['channels']
    if len(channels) != 1:
        raise ValueError('Unexpected transcript channel count')
    alternative = channels[0]['alternatives'][0]
    transcript = alternative['transcript']
    if not isinstance(transcript, str) or not transcript.strip():
        raise ValueError('Publisher transcript is empty')
    return transcript.strip()


def fetch_transcript(entry: dict, source: dict, *, proxy_url: str = '') -> str:
    if source.get('feed_format') == 'youtube' or entry.get('video_id'):
        return fetch_youtube_transcript(entry['video_id'], proxy_url=proxy_url)
    url = entry.get('transcript_url') or entry['link']
    if not allowed_host(url, source['allowed_hosts']):
        raise ValueError(f'Unapproved transcript host: {url}')
    cookies = load_cookie_jar(source.get('cookies_file', ''))
    raw, content_type = retrieve_bounded(
        url,
        'text/html, text/plain, text/vtt, */*',
        max_bytes=int(source.get('max_http_bytes', 8_000_000)),
        proxy_url=proxy_url,
        cookies=cookies,
    )
    text = raw.decode('utf-8-sig', errors='replace')
    if source.get('feed_format') == 'podcastai':
        return clean_podcastai_transcript(text)
    if ('subrip' in content_type.lower() or urlparse(url).path.lower().endswith('.srt')
            or dict(parse_qsl(urlparse(url).query)).get('format', '').lower() == 'subrip'):
        return clean_srt(text)
    if 'vtt' in content_type.lower() or url.lower().endswith('.vtt'):
        return base.clean_vtt(text)
    if 'text/plain' in content_type.lower() or url.lower().endswith('.txt'):
        return text.strip()
    if 'html' not in content_type.lower() and not text.lstrip().lower().startswith(('<!doctype html', '<html')):
        raise ValueError(f'Unsupported transcript content-type: {content_type or "unknown"}')
    return clean_page_html(text, source)


def _matching(entry: dict, source: dict, cutoff: dt.datetime) -> bool:
    date = entry.get('published')
    if not isinstance(date, dt.datetime):
        return False
    if date < cutoff or date > dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1):
        return False
    if source.get('feed_format') == 'youtube':
        return bool(entry.get('video_id') and entry.get('link'))
    title = entry['title'].lower()
    filters = source.get('title_any', [])
    if source.get('require_transcript_url'):
        if not entry.get('transcript_url'):
            return False
    elif filters and not any(w.lower() in title for w in filters):
        return False
    url = entry.get('link')
    return bool(url and allowed_host(url, source['allowed_hosts']))


def _build_fallback_source(source: dict) -> dict | None:
    fb_url = str(source.get('fallback_feed_url', '')).strip()
    if not fb_url:
        return None
    fb_fmt = str(source.get('fallback_feed_format', 'youtube')).strip()
    fb = {
        **source,
        'feed_url': fb_url,
        'feed_format': fb_fmt,
        'require_transcript_url': False,
        'speaker_markers': source.get('fallback_speaker_markers', []),
        'title_any': source.get('fallback_title_any', []),
        'cookies_file': '',
        'login_wall_markers': [],
        'allowed_hosts': list(dict.fromkeys(list(source.get('allowed_hosts', [])) + list(YOUTUBE_HOSTS))),
    }
    return fb


def _collect_from_source(
    source: dict,
    *,
    name: str,
    cutoff: dt.datetime,
    proxy_url: str,
    dry_run: bool,
    new_limit: int,
    created: int,
    seen: dict,
    report: dict,
    detail: dict,
    acquisition_mode: str,
) -> tuple[int, bool]:
    """Run one collection pass for `source`; returns (new_created_total, had_auth_or_empty_failure)."""
    feed_url = source['feed_url']
    fmt = source.get('feed_format', '')
    if fmt == 'youtube':
        feed_url = resolve_youtube_feed_url(feed_url, proxy_url=proxy_url)
    elif not allowed_host(feed_url, source['allowed_hosts']):
        raise ValueError(f'Feed host not approved: {feed_url}')
    cookies = load_cookie_jar(source.get('cookies_file', '')) if fmt != 'youtube' else None
    content, _ = retrieve_bounded(
        feed_url,
        'application/rss+xml, application/atom+xml, application/xml, */*',
        max_bytes=int(source.get('max_feed_bytes', 12_000_000)),
        proxy_url=proxy_url,
        cookies=cookies,
    )
    if fmt == 'podcastai':
        entries = parse_podcastai_page(content, source)
    elif fmt == 'youtube':
        entries = parse_youtube_atom(content)
    else:
        entries = base.parse_rss_entries(content)
    detail['feed_entries'] = len(entries)
    entries = [e for e in entries if isinstance(e.get('published'), dt.datetime)
               and cutoff <= e['published'] <= dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)]
    detail['recent_entries'] = len(entries)
    if source.get('require_transcript_url') and fmt != 'youtube':
        for e in entries:
            e['transcript_url'] = lex_transcript_link(e, source)
            if not e['transcript_url']:
                report['skipped'].append({'source': name, 'title': e['title'],
                                          'reason': 'no public full transcript link in feed',
                                          'note': source.get('transcript_note', '')})
    entries = sorted([e for e in entries if _matching(e, source, cutoff)], key=lambda e: e['published'], reverse=True)
    detail['transcript_candidates'] = len(entries)
    detail['status'] = 'ready' if entries else ('no_public_transcript' if detail['recent_entries'] else 'no_recent_episodes')
    base.log(f'COLLECT {name} [{acquisition_mode}]: {len(entries)} transcript candidate(s) in window')
    auth_blocked = False
    rejected_text = False
    validated_text = False
    for entry in entries:
        url = canonical_url(entry['link'])
        digest = hashlib.sha256((name + '|' + url).encode('utf-8')).hexdigest()[:16]
        if (STAGED / (digest + '.json')).exists():
            validated_text = validated_text or (STAGED / (digest + '.txt')).is_file()
            report['skipped'].append({'source': name, 'title': entry['title'], 'reason': 'already queued'})
            continue
        if created >= new_limit:
            report['skipped'].append({'source': name, 'title': entry['title'], 'reason': 'daily cap reached'})
            continue
        if dry_run:
            report['queued'].append({'source': name, 'title': entry['title'], 'url': url, 'would_queue': True, 'mode': acquisition_mode})
            created += 1
            detail['queued'] += 1
            continue
        try:
            full_text = fetch_transcript(entry, source, proxy_url=proxy_url)
            ok, reason = looks_like_transcript(full_text, source, entry['title'], entry.get('transcript_url') or url)
            if not ok:
                rejected_text = True
                report['skipped'].append({'source': name, 'title': entry['title'], 'reason': reason})
                seen[digest] = {'last_checked': _now(), 'status': 'deferred', 'reason': reason}
                continue
            meta = {
                'id': digest, 'source': name, 'title': entry['title'], 'url': url,
                'published': entry['published'].isoformat(), 'status': 'transcript_ready',
                'collected_at': _now(), 'characters': len(full_text),
                'transcript_source_url': entry.get('transcript_url') or url,
                'acquisition_mode': acquisition_mode,
            }
            atomic_write(STAGED / (digest + '.txt'), full_text + '\n')
            atomic_write(STAGED / (digest + '.json'), json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
            seen[digest] = {'last_checked': _now(), 'status': 'queued', 'url': url, 'mode': acquisition_mode}
            report['queued'].append({'source': name, 'title': entry['title'], 'id': digest, 'chars': len(full_text), 'url': url, 'mode': acquisition_mode})
            created += 1
            detail['queued'] += 1
            validated_text = True
            base.log(f'QUEUED {name} [{acquisition_mode}]: {entry["title"]} ({len(full_text)} chars)')
        except PermissionError as exc:
            auth_blocked = True
            reason = f'{type(exc).__name__}: {exc}'
            report['skipped'].append({'source': name, 'title': entry['title'], 'reason': reason[:300]})
            seen[digest] = {'last_checked': _now(), 'status': 'deferred', 'reason': reason[:300]}
            base.log(f'AUTH_BLOCKED {name}: {entry["title"]}: {reason}')
        except Exception as exc:
            reason = f'{type(exc).__name__}: {exc}'
            report['skipped'].append({'source': name, 'title': entry['title'], 'reason': reason[:300]})
            report['errors'].append(f'{name}: {entry["title"]}: {reason[:300]}')
            detail['status'] = 'error'
            seen[digest] = {'last_checked': _now(), 'status': 'deferred', 'reason': reason[:300]}
            base.log(f'DEFERRED {name}: {entry["title"]}: {reason}')
    if detail['status'] != 'error':
        if validated_text:
            detail['status'] = 'ready'
        elif rejected_text or auth_blocked:
            detail['status'] = 'no_public_transcript'
        elif entries:
            detail['status'] = 'candidates_only'
    should_fallback = (
        auth_blocked
        or (rejected_text and detail['queued'] == 0)
        or (detail['status'] == 'no_public_transcript' and detail['queued'] == 0)
        or (detail['status'] == 'error' and detail['queued'] == 0)
    )
    return created, should_fallback


def run(*, dry_run: bool = False, source_filter: str = '') -> dict:
    cfg = base.load_json(SETTINGS)
    proxy_url = str(cfg.get('proxy_url', '')).strip()
    runtime_cfg = base.load_json(base.CONFIG)
    runtime_limit = int(runtime_cfg.get('max_direct_chars', 400000))
    if not isinstance(cfg.get('sources'), list):
        raise ValueError('auto_sources.json is missing the sources array')
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(cfg.get('lookback_days', 14)))
    state = base.load_json(STATE, {'seen': {}})
    seen = state.setdefault('seen', {})
    new_limit = max(0, min(10, int(cfg.get('max_new_per_run', 1))))
    created = 0
    report = {'started_at': _now(), 'dry_run': dry_run, 'queued': [], 'skipped': [], 'errors': [], 'sources_checked': [], 'source_results': []}
    for source_config in cfg['sources']:
        source = {**source_config, 'max_chars': min(int(source_config.get('max_chars', runtime_limit)), runtime_limit)}
        name = str(source.get('name', ''))
        if not source.get('enabled', False) or (source_filter and name != source_filter):
            continue
        report['sources_checked'].append(name)
        detail = {'name': name, 'feed_entries': 0, 'recent_entries': 0, 'transcript_candidates': 0,
                  'queued': 0, 'status': 'checking', 'note': source.get('transcript_note', ''), 'fallback_used': False}
        report['source_results'].append(detail)
        fallback = _build_fallback_source(source)
        primary_mode = source.get('feed_format') or ('cookie_web' if source.get('cookies_file') else 'rss')
        should_fallback = False
        try:
            created, should_fallback = _collect_from_source(
                source, name=name, cutoff=cutoff, proxy_url=proxy_url, dry_run=dry_run,
                new_limit=new_limit, created=created, seen=seen, report=report, detail=detail,
                acquisition_mode=primary_mode,
            )
        except Exception as exc:
            msg = f'{name}: {type(exc).__name__}: {exc}'
            if fallback is None:
                report['errors'].append(msg)
                detail['status'] = 'error'
                detail['error'] = msg
                base.log('WARN COLLECT ' + msg)
            else:
                should_fallback = True
                base.log(f'FALLBACK {name}: primary failed ({msg}); switching to fallback')
        if should_fallback and fallback is not None:
            fb_mode = 'fallback_' + (fallback.get('feed_format') or 'rss')
            detail['fallback_used'] = True
            # Clear transient primary error if fallback succeeds cleanly.
            err_before = len(report['errors'])
            try:
                created, _ = _collect_from_source(
                    fallback, name=name, cutoff=cutoff, proxy_url=proxy_url, dry_run=dry_run,
                    new_limit=new_limit, created=created, seen=seen, report=report, detail=detail,
                    acquisition_mode=fb_mode,
                )
                if detail['status'] == 'ready' and len(report['errors']) == err_before:
                    detail.pop('error', None)
            except Exception as fb_exc:
                msg = f'{name} (fallback): {type(fb_exc).__name__}: {fb_exc}'
                report['errors'].append(msg)
                detail['status'] = 'error'
                detail['error'] = msg
                base.log('WARN COLLECT ' + msg)
    report['finished_at'] = _now()
    report['queued_count'] = len(report['queued'])
    report['error_count'] = len(report['errors'])
    if not dry_run:
        STAGED.mkdir(exist_ok=True)
        def _merge_seen(cur):
            cur.setdefault('seen', {}).update(seen)
        storage.update_json(STATE, _merge_seen, default={'seen': {}})
        atomic_write(REPORT, json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    base.log(f'COLLECT COMPLETE: {len(report["queued"])} new; {len(report["skipped"])} skipped; {len(report["errors"])} source errors; model calls 0')
    return report


def main():
    parser = argparse.ArgumentParser(description='Download complete transcript text only; never calls AI or posts.')
    parser.add_argument('--dry-run', action='store_true', help='Preview feed entries without downloading full pages or changing files')
    parser.add_argument('--source', default='', help='Only run the named configured source')
    args = parser.parse_args()
    report = run(dry_run=args.dry_run, source_filter=args.source)
    return 0 if not report['errors'] else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        base.log(f'COLLECT FATAL: {type(exc).__name__}: {exc}')
        sys.exit(1)
