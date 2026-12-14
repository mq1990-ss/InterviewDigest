"""Read public publisher feeds to locate an official transcript route."""
from pathlib import Path
import json
import sys
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector

cfg = collector.base.load_json(collector.SETTINGS)
for label, url in [('podcast', 'https://feeds.megaphone.fm/LI3617121267'),
                   ('website', 'https://www.bigtechnology.com/feed')]:
    try:
        raw, ct = collector.retrieve_bounded(url, 'application/rss+xml',
                                            max_bytes=15000000, proxy_url=cfg['proxy_url'])
        (collector.ROOT / 'logs' / ('bigtech_' + label + '_feed.xml')).write_bytes(raw)
        tree = ET.fromstring(raw)
        print(label, ct, 'items', len(tree.findall('.//item')), flush=True)
        for item in tree.findall('.//item')[:5]:
            print(json.dumps({'title': item.findtext('title'), 'link': item.findtext('link'),
                              'transcript_fields': [{'tag': n.tag, 'attrs': n.attrib} for n in item.iter() if 'transcript' in n.tag.lower()],
                              'links': [a['href'] for a in BeautifulSoup(item.findtext('description') or '', 'html.parser').select('a[href]')][:8]}, ensure_ascii=False), flush=True)
    except Exception as exc:
        print(label, type(exc).__name__, str(exc)[:300], flush=True)
