"""Read-only live checks plus a backed-up refresh of the known malformed caption."""
import json
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector

root = collector.ROOT
cfg = collector.base.load_json(collector.SETTINGS)
results = []
for source_index in (0, 7):
    source = cfg['sources'][source_index]
    metas = [collector.base.load_json(p) for p in (root/'auto_inbox').glob('*.json')]
    meta = max((m for m in metas if m['source'] == source['name']), key=lambda m:m['published'])
    text = collector.fetch_transcript({'link':meta['url'], 'transcript_url':meta['transcript_source_url']},
                                     source, proxy_url=cfg['proxy_url'])
    ok, reason = collector.looks_like_transcript(text, source, meta['title'], meta['transcript_source_url'])
    results.append({'source':source['name'], 'characters':len(text), 'validated':ok, 'reason':reason})

iid = 'd9ef8bd49685210f'
backup = root/'backup_acceptance_20261123_152908'
for suffix in ('.txt', '.json'):
    target = root/'auto_inbox'/(iid+suffix)
    saved = backup/(iid+suffix)
    if not saved.exists():
        shutil.copy2(target, saved)
text = collector.fetch_youtube_transcript('CSrGNUdowsg', proxy_url=cfg['proxy_url'])
source = cfg['sources'][8]
meta = collector.base.load_json(root/'auto_inbox'/(iid+'.json'))
ok, reason = collector.looks_like_transcript(text, source, meta['title'], meta['url'])
assert ok, reason
assert not re.search(r'<\d{2}:\d{2}:\d{2}\.\d{3}>', text)
collector.atomic_write(root/'auto_inbox'/(iid+'.txt'), text+'\n')
meta['characters'] = len(text)
meta['refreshed_at'] = collector._now()
collector.storage.atomic_write_json(root/'auto_inbox'/(iid+'.json'), meta)
results.append({'source':source['name'], 'characters':len(text), 'validated':ok,
                'timestamp_tags':0, 'refreshed_episode':iid})
collector.storage.atomic_write_json(root/'logs'/'acceptance_live_source_checks.json', results)
print(json.dumps(results,ensure_ascii=False,indent=2))
