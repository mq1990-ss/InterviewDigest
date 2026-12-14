"""Run Edge acceptance with a temporary inbox and no model calls."""
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web_dashboard as web

with tempfile.TemporaryDirectory() as td, patch.object(web, 'ROOT', Path(td)), \
        patch.object(web, 'STATE_FILE', Path(td) / 'dashboard_state.json'), \
        patch.object(web, 'schedule', side_effect=AssertionError('No model calls permitted')):
    server = web.LocalServer(('127.0.0.1', 0), web.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with patch.object(web, 'PORT', server.server_port):
            result = subprocess.run(['node', 'tests/manual_browser_acceptance.cjs',
                                     f'http://127.0.0.1:{server.server_port}/'], timeout=60)
            if result.returncode:
                raise SystemExit(result.returncode)
            assert len(web.discover_manual_entries()) == 1
            print('PASS: exactly one manual episode; production inbox untouched.')
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
