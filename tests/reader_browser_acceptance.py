"""Isolated browser acceptance for the reader and recycle bin."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web_dashboard as web

with tempfile.TemporaryDirectory() as td, patch.object(web, 'ROOT', Path(td)), \
        patch.object(web, 'STATE_FILE', Path(td)/'dashboard_state.json'), \
        patch.object(web, 'schedule', side_effect=AssertionError('No model calls permitted')):
    root=Path(td)
    (root/'auto_inbox').mkdir()
    names=[('Odd Lots','A Town Full of Vibecoders'),('Tim Ferriss','Timeless Principles for Fast-Changing Times'),
           ('Lex Fridman','GTA 6, Crime, Jewel Heists & Money'),('Invest Like the Best','Raising the Floor for Every American Child'),
           ('Masters in Business','Investing in Financial Security'),('The Meb Faber Show','Investment Conversations')]
    for i,(source,title) in enumerate(names,1):
        iid=f'{i:016x}'
        (root/'auto_inbox'/f'{iid}.json').write_text(json.dumps({'id':iid,'source':source,'title':title,
            'published':f'2026-11-{26-i:02d}T08:00:00Z','status':'transcript_ready'}),encoding='utf-8')
        (root/'auto_inbox'/f'{iid}.txt').write_text('Browser fixture transcript.\n'*1000,encoding='utf-8')
    plan=root/'output'/'_topic_plans'/f'{1:016x}'
    plan.mkdir(parents=True)
    (plan/'topic_plan.json').write_text(json.dumps({'topics':[{'id':'t01','title':'从应用开发看 AI 的变化','central_question':'哪些变化值得关注？'}]}),encoding='utf-8')
    (plan/'topic_plan.md').write_text('Fixture plan',encoding='utf-8')
    (root/'logs').mkdir()
    (root/'logs'/'web_fixture.log').write_text(f'Action: plan; episode: {1:016x}; topic: \nBROWSER_FIXTURE_LOG\nPROCESS_EXIT=0\n',encoding='utf-8')
    server=web.LocalServer(('127.0.0.1',0),web.Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with patch.object(web,'PORT',server.server_port):
            cp=subprocess.run(['node','tests/reader_browser_acceptance.cjs',f'http://127.0.0.1:{server.server_port}/'],timeout=120)
            if cp.returncode:
                raise SystemExit(cp.returncode)
            assert not web.get_state().get('trashed')
            assert len(web.episodes())==6
            print('PASS: filter, detail, log, confirmed delete, restore, persistence, desktop and mobile; no model calls.')
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
