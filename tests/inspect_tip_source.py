"""Read-only public TIP feed/page diagnosis; no credentials, model or YouTube requests."""
import datetime as dt
import json
from pathlib import Path
import sys
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector

cfg = collector.base.load_json(collector.SETTINGS)
source = next(s for s in cfg['sources'] if s['name'].startswith('The Investor'))
raw, _ = collector.retrieve_bounded(source['feed_url'], 'application/xml',
                                    max_bytes=10000000, proxy_url=cfg['proxy_url'])
entries = collector.base.parse_rss_entries(raw)
cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=cfg['lookback_days'])
for entry in entries:
    if not entry.get('published') or entry['published'] < cutoff:
        continue
    print(json.dumps({'title': entry['title'], 'url': entry['link']}, ensure_ascii=False), flush=True)
    raw, _ = collector.retrieve_bounded(entry['link'], 'text/html', max_bytes=8000000, proxy_url=cfg['proxy_url'])
    slug = collector.urlparse(entry['link']).path.strip('/').split('/')[-1]
    (collector.ROOT / 'logs' / ('tip_public_' + slug + '.html')).write_bytes(raw)
    soup = BeautifulSoup(raw, 'html.parser')
    for node in soup.select('[class*="transcript"], [id*="transcript"]'):
        print(json.dumps({'tag': node.name, 'class': node.get('class'), 'id': node.get('id'),
                          'chars': len(node.get_text(' ', strip=True)),
                          'opening': node.get_text(' ', strip=True)[:180]}, ensure_ascii=False), flush=True)
    for node in soup.find_all(['script', 'style']):
        if 'restrict_transcript' in node.get_text():
            print('restrict_marker_in', node.name, flush=True)
