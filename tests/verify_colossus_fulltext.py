"""Explicit live acceptance for the two Colossus episodes; no YouTube or model calls."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector


def main():
    cfg = collector.base.load_json(collector.SETTINGS)
    source = next(s for s in cfg['sources'] if s['name'].startswith('Invest Like'))
    raw, _ = collector.retrieve_bounded(source['feed_url'], 'application/xml',
                                        max_bytes=15000000, proxy_url=cfg['proxy_url'])
    entries = collector.base.parse_rss_entries(raw)
    selected = [e for e in entries if 'EP.501' in e['title'] or 'EP.500' in e['title']]
    report = {'checked_at': dt.datetime.now().astimezone().isoformat(), 'episodes': [],
              'model_calls': 0, 'youtube_calls': 0}
    for entry in selected:
        url = collector.lex_transcript_link(entry, source)
        row = {'title': entry['title'], 'url': url}
        try:
            entry['transcript_url'] = url
            text = collector.fetch_transcript(entry, source, proxy_url=cfg['proxy_url'])
            ok, reason = collector.looks_like_transcript(text, source, entry['title'], url)
            row.update(validated=ok, characters=len(text), reason=reason,
                       sha256=hashlib.sha256(text.encode()).hexdigest())
            if ok:
                dest = collector.ROOT / 'logs' / ('colossus_full_' + url.rstrip('/').split('/')[-1] + '.txt')
                dest.write_text(text, encoding='utf-8')
                row['fulltext_file'] = str(dest)
                print(json.dumps({**row, 'opening': text[:200], 'ending': text[-200:]}, ensure_ascii=False))
            else:
                print(json.dumps(row, ensure_ascii=False))
        except Exception as exc:
            row.update(validated=False, error=type(exc).__name__, reason=str(exc)[:250])
            print(json.dumps(row, ensure_ascii=False))
        report['episodes'].append(row)
    report['passed'] = len(report['episodes']) == 2 and all(r['validated'] for r in report['episodes'])
    (collector.ROOT / 'logs/colossus_authenticated_verification.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
