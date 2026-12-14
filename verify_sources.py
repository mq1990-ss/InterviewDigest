"""Live collection acceptance check: at most the configured cap per source, no AI."""
import argparse
import datetime as dt
import json
import socket
import sys
from urllib.parse import urlparse

import collector


def check_proxy_tcp(proxy_url: str, timeout: float = 2.0) -> tuple[bool, str]:
    """Verify configured local/remote proxy port is accepting TCP connections."""
    raw = str(proxy_url or '').strip()
    if not raw:
        return True, '直连模式（未配置代理）'
    parsed = urlparse(raw if '://' in raw else f'http://{raw}')
    host = parsed.hostname or '127.0.0.1'
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f'代理 {host}:{port} 可连通'
    except OSError as exc:
        return False, f'本地代理 {host}:{port} 未启动或无法连接（{exc}）'


def _load_previous_report() -> dict:
    if not collector.REPORT.is_file():
        return {}
    try:
        data = json.loads(collector.REPORT.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _merge_reports(prev: dict, partial: dict, retried_names: set[str], enabled_names: list[str]) -> dict:
    prev_results = {
        r.get('name'): r for r in prev.get('source_results', [])
        if isinstance(r, dict) and r.get('name')
    }
    for r in partial.get('source_results', []):
        if isinstance(r, dict) and r.get('name'):
            prev_results[r['name']] = r

    ordered_results = [prev_results[n] for n in enabled_names if n in prev_results]
    for n, r in prev_results.items():
        if n in retried_names and n not in enabled_names:
            ordered_results.append(r)

    kept_skipped = [
        row for row in prev.get('skipped', [])
        if isinstance(row, dict) and row.get('source') not in retried_names
    ]
    kept_skipped.extend(partial.get('skipped', []))

    def _belongs_to_retried(err_text: str) -> bool:
        return any(err_text.startswith(n + ':') or err_text.startswith(n + ' (') for n in retried_names)

    kept_errors = [e for e in prev.get('errors', []) if not _belongs_to_retried(str(e))]
    kept_errors.extend(partial.get('errors', []))

    return {
        'started_at': partial['started_at'],
        'finished_at': partial['finished_at'],
        'dry_run': False,
        'mode': partial.get('mode', 'targeted_retry'),
        'queued': list(partial.get('queued', [])),
        'skipped': kept_skipped,
        'errors': kept_errors,
        'sources_checked': [r.get('name') for r in ordered_results if r.get('name')],
        'source_results': ordered_results,
        'queued_count': len(partial.get('queued', [])),
        'error_count': len(kept_errors),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description='Refresh and verify enabled transcript sources (no AI).')
    ap.add_argument('--only-failed', action='store_true', help='Retry only enabled sources that failed in the latest report')
    ap.add_argument('--sources', type=str, default='', help='Comma-separated exact source names to retry')
    ap.add_argument('--skip-preflight', action='store_true', help='Skip proxy TCP reachability check')
    args = ap.parse_args(argv)

    config = collector.base.load_json(collector.SETTINGS)
    enabled_sources = [s for s in config.get('sources', []) if s.get('enabled')]
    enabled_names = [s['name'] for s in enabled_sources if s.get('name')]

    if not args.skip_preflight:
        ok, msg = check_proxy_tcp(config.get('proxy_url', ''))
        if not ok:
            prev = _load_previous_report()
            prev['preflight_error'] = {'message': msg, 'at': collector._now()}
            collector.atomic_write(collector.REPORT, json.dumps(prev, ensure_ascii=False, indent=2) + '\n')
            print(f'PREFLIGHT_ERROR: {msg}; model calls: 0')
            return 2

    prev = _load_previous_report()
    targeted = bool(args.only_failed or args.sources.strip())
    if args.sources.strip():
        wanted = {x.strip() for x in args.sources.split(',') if x.strip()}
        targets = [s for s in enabled_sources if s.get('name') in wanted]
        if not targets:
            print('No matching enabled sources to retry.')
            return 1
    elif args.only_failed:
        failed_names = {
            r.get('name') for r in prev.get('source_results', [])
            if isinstance(r, dict) and (r.get('status') == 'error' or r.get('error'))
        }
        targets = [s for s in enabled_sources if s.get('name') in failed_names]
        if not targets:
            if prev.pop('preflight_error', None) is not None:
                collector.atomic_write(collector.REPORT, json.dumps(prev, ensure_ascii=False, indent=2) + '\n')
            print('No failed sources to retry.')
            return 0
    else:
        targets = enabled_sources

    combined = {
        'started_at': collector._now(),
        'dry_run': False,
        'mode': 'targeted_retry' if targeted else 'per_source_acceptance',
        'queued': [],
        'skipped': [],
        'errors': [],
        'sources_checked': [],
        'source_results': [],
    }
    for source in targets:
        report = collector.run(source_filter=source['name'])
        for key in ('queued', 'skipped', 'errors', 'sources_checked', 'source_results'):
            combined[key].extend(report[key])
    combined.update(
        finished_at=collector._now(),
        queued_count=len(combined['queued']),
        error_count=len(combined['errors']),
    )

    final_report = _merge_reports(prev, combined, {s['name'] for s in targets}, enabled_names) if targeted else combined
    collector.atomic_write(collector.REPORT, json.dumps(final_report, ensure_ascii=False, indent=2) + '\n')
    logs_dir = collector.ROOT / 'logs'
    logs_dir.mkdir(parents=True, exist_ok=True)
    evidence = logs_dir / ('source_check_' + dt.datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')
    collector.atomic_write(evidence, json.dumps(final_report, ensure_ascii=False, indent=2) + '\n')
    for item in final_report['source_results']:
        print(f"{item['name']}: {item['status']}; recent={item['recent_entries']}; "
              f"candidates={item['transcript_candidates']}; queued={item['queued']}")
    print(f'Evidence: {evidence}; model calls: 0')
    return int(bool(final_report['errors']))


if __name__ == '__main__':
    sys.exit(main())
