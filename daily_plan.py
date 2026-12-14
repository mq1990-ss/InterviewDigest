"""InterviewDigest V5.4: fetch complete transcripts and prepare editorial plans.

Crucial: does NOT create WeChat drafts and NEVER publishes. Approval is in
web_dashboard.py. Works headlessly under the same Windows account whose OpenCode
credentials were previously connected interactively.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import storage

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / 'dashboard_state.json'
LOGS = ROOT / 'logs'


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else default
    except (ValueError, OSError):
        return default


def make_env() -> dict:
    env = os.environ.copy()
    src = read_json(ROOT / 'auto_sources.json', {})
    proxy = src.get('proxy_url', 'http://127.0.0.1:7899')
    if proxy:
        env['HTTP_PROXY'] = env['HTTPS_PROXY'] = proxy
    env['NO_PROXY'] = 'localhost,127.0.0.1,::1'
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    # Scheduled Windows tasks may have a smaller PATH than an interactive Warp.
    if os.name == 'nt':
        extras = [str(Path(os.environ.get('APPDATA', '')) / 'npm'),
                  str(Path(os.environ.get('LOCALAPPDATA', '')) / 'Microsoft' / 'WinGet' / 'Links')]
        env['PATH'] = os.pathsep.join(p for p in extras if Path(p).is_dir()) + os.pathsep + env.get('PATH','')
    return env


def run_step(args: list[str], log, *, timeout=1000) -> int:
    print(f"RUN: {args[1]} {' '.join(args[2:])}", file=log, flush=True)
    try:
        proc = subprocess.run(args, cwd=ROOT, env=make_env(), stdout=log,
                              stderr=subprocess.STDOUT, timeout=timeout, check=False)
        print(f'EXIT: {proc.returncode}', file=log, flush=True)
        return proc.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f'ERROR: {type(exc).__name__}: {exc}', file=log, flush=True)
        return 1


def find_pending() -> list[dict]:
    processed = read_json(ROOT / 'processed.json', {})
    done = set(processed.get('done', {}))
    held = set(processed.get('auto_failures_held', {}))
    workflow = read_json(STATE_PATH, {})
    rejected = set(workflow.get('rejected', {}))
    failed = set(workflow.get('plan_failures', {}))
    trashed = set(workflow.get('trashed', {}))
    archived = set(workflow.get('archived', {}))
    found = []
    for meta_file in (ROOT / 'auto_inbox').glob('*.json'):
        meta = read_json(meta_file, {})
        iid = meta_file.stem
        if not (meta.get('status') == 'transcript_ready' and (ROOT / 'auto_inbox' / (iid + '.txt')).is_file()):
            continue
        if iid in done or iid in held or iid in rejected or iid in failed or iid in trashed or iid in archived:
            continue
        found.append({'id': iid, 'title': str(meta.get('title', iid)),
                      'published': str(meta.get('published', '')), 'meta': meta})
    return sorted(found, key=lambda x: (x['published'], x['id']), reverse=True)


def record_plan_failure(iid: str, error: str):
    # Plan failures should not generate a model call every following morning.
    def _record(st):
        st.setdefault('plan_failures', {})[iid] = {'reason': error[:400], 'at': dt.datetime.now().isoformat()}
    storage.update_json(STATE_PATH, _record, default={})


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true', help='Local queue preview; no network or AI calls')
    ap.add_argument('--collect-only', action='store_true')
    ap.add_argument('--max-plans', type=int, default=2, help='Maximum NEW paid/limited model plans per run')
    args = ap.parse_args(argv)
    if args.max_plans < 0 or args.max_plans > 10:
        ap.error('--max-plans must be between 0 and 10')
    if args.dry_run:
        for x in find_pending():
            print(f"PENDING: {x['id']} | {x['title']}")
        return 0

    LOGS.mkdir(parents=True, exist_ok=True)
    logfile = LOGS / ('web_daily_' + dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.log')
    with logfile.open('w', encoding='utf-8') as log:
        print('InterviewDigest V5.4 daily collector and plan-only', file=log, flush=True)
        result = run_step([sys.executable, str(ROOT / 'collector.py')], log, timeout=600)
        if result:
            print('COLLECT WARNING: check log; existing inbox items may still be usable.', file=log, flush=True)
        if args.collect_only:
            print('COLLECT ONLY. No model call.', file=log, flush=True)
            return result
        cfg = read_json(ROOT / 'config.json', {})
        if not cfg.get('topic_first_enabled'):
            print('ERROR: topic_first_enabled must be true.', file=log, flush=True)
            return 1
        processed_count = 0
        failed = bool(result)
        for episode in find_pending():
            iid = episode['id']
            existing = read_json(ROOT / 'output' / '_topic_plans' / iid / 'topic_plan.json', {})
            source_file = ROOT / 'auto_inbox' / f'{iid}.txt'
            source_sha = hashlib.sha256(source_file.read_text(encoding='utf-8-sig', errors='replace').encode('utf-8')).hexdigest()
            if (existing.get('_model') == cfg.get('model') and existing.get('topics')
                    and existing.get('_source_sha256') == source_sha
                    and existing.get('_schema_version') == '5.2'):
                print(f'SKIP existing plan {iid}: {episode["title"]}', file=log, flush=True)
                continue
            if processed_count >= args.max_plans:
                print('Daily AI plan limit reached; remainder deferred.', file=log, flush=True)
                break
            processed_count += 1
            rc = run_step([sys.executable, str(ROOT / 'pipeline.py'), '--auto-only',
                           '--episode-id', iid, '--max-items', '1', '--plan-only'], log)
            if rc:
                failed = True
                record_plan_failure(iid, f'Plan subprocess exited {rc}; see {logfile.name}')
        print('Done: approved topics are NOT drafted automatically. No posting.', file=log, flush=True)
    print(f'Daily check finished. Log: {logfile}')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
