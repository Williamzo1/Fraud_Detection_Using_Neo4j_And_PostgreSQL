"""Inspect Q3 on WSL without changing benchmark inputs or results.

EXPLAIN is the default. --profile executes Q3 once and refuses to run
alongside a local runner.py benchmark process.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from neo4j import GraphDatabase, Query

ROOT = Path(__file__).resolve().parent


def active_benchmarks():
    proc = Path('/proc')
    if not proc.is_dir():
        raise RuntimeError('Run --profile inside WSL so benchmark processes can be checked.')
    active = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = (entry / 'cmdline').read_bytes().decode(errors='replace').split('\0')
        except FileNotFoundError:
            continue
        except PermissionError as exc:
            raise RuntimeError('Cannot inspect all processes; run this script as the benchmark user/root.') from exc
        if (args and Path(args[0]).name.startswith('python')
                and any(Path(arg).name == 'runner.py' for arg in args[1:])
                and 'benchmark' in args):
            active.append((entry.name, ' '.join(arg for arg in args if arg)))
    return active


def plan_nodes(plan, depth=0):
    yield depth, plan
    for child in plan.get('children', []):
        yield from plan_nodes(child, depth + 1)


def display_plan(plan, profile):
    print('\nPlan: read from the bottom (inputs) toward the top (results).')
    columns = 'Rows         DB hits      Cache misses    Time ms*' if profile else 'Estimated rows'
    print(f'{columns}    Operator')
    for depth, node in plan_nodes(plan):
        args = node.get('args', {})
        if profile:
            ns = node.get('time')
            elapsed = f'{ns / 1e6:.3f}' if isinstance(ns, (int, float)) else '-'
            values = (f"{node.get('rows', '-'):>10} {node.get('dbHits', '-'):>12} "
                      f"{node.get('pageCacheMisses', '-'):>13} {elapsed:>12}")
        else:
            estimate = args.get('EstimatedRows')
            values = f'{estimate:>14.4g}' if isinstance(estimate, (int, float)) else f"{'-':>14}"
        print(f"{values}    {'  ' * depth}{node.get('operatorType', '?')}")
        if args.get('Details'):
            print(f"    {'  ' * depth}{args['Details']}")
    if profile:
        print('\n* Operator times may include child work; do not add them together.')
        print('Large join row counts indicate many intermediate candidates; DB hits and cache misses show access work.')
        print('This is one profiled execution, not a benchmark latency measurement.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, default=ROOT / 'cases.json')
    parser.add_argument('--case', default='cycles-4d', help='Q3 case_id to inspect')
    parser.add_argument('--profile', action='store_true', help='Execute Q3 once and collect actual operator metrics')
    parser.add_argument('--timeout-ms', type=int, default=900000)
    args = parser.parse_args()
    if args.timeout_ms < 1:
        parser.error('--timeout-ms must be positive')
    config = json.loads(args.cases.read_text(encoding='utf-8'))
    matches = [case for case in config['cases'] if case['case_id'] == args.case]
    if len(matches) != 1 or matches[0]['query_id'] != 'Q3':
        parser.error('--case must select exactly one Q3 case')
    params = {key: matches[0][key] for key in ('t0', 't1')}
    lo, hi = (datetime.fromisoformat(params[key]) for key in ('t0', 't1'))
    if lo.tzinfo or hi.tzinfo or lo >= hi:
        parser.error('Q3 requires a valid time interval without a timezone')
    if args.profile:
        active = active_benchmarks()
        if active:
            processes = '\n'.join(f'PID {pid}: {command}' for pid, command in active)
            raise RuntimeError('Benchmark is still running. Wait for it to finish before PROFILE.\n' + processes)

    load_dotenv(ROOT / '.env', override=False)
    query_path = ROOT / 'queries' / 'Q3.cypher'
    query = query_path.read_text(encoding='utf-8')
    mode = 'PROFILE' if args.profile else 'EXPLAIN'
    uri = f"bolt://127.0.0.1:{os.getenv('BOLT_PORT', '7687')}"
    print(f"{mode} Q3 / {args.case}: [{params['t0']}, {params['t1']})", flush=True)
    if args.profile:
        print('Executing Q3 once; this can take minutes. No intermediate progress is available.', flush=True)
    with GraphDatabase.driver(uri, auth=('neo4j', os.environ['NEO4J_PASSWORD'])) as driver:
        with driver.session(database='neo4j') as session:
            index_result = session.run(Query(
                'SHOW INDEXES YIELD name,state,type,properties RETURN name,state,type,properties',
                timeout=15))
            indexes = [record.data() for record in index_result]
            print('Indexes:', ', '.join(f"{index['name']}={index['state']}" for index in indexes), flush=True)
            start = time.perf_counter()
            result = session.run(Query(mode + '\n' + query, timeout=args.timeout_ms / 1000), params)
            count = sum(1 for _ in result)
            summary = result.consume()
            elapsed = time.perf_counter() - start
            plan = summary.profile if args.profile else summary.plan
    if plan is None:
        raise RuntimeError('Neo4j did not return a query plan.')
    display_plan(plan, args.profile)
    print(f'\nWall time: {elapsed:.3f} s')
    print(f'Result rows: {count}' if args.profile else 'Query was not executed; no actual row counts or timings are available.')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    destination = ROOT / 'results' / 'diagnostics' / f'q3-{mode.lower()}-{stamp}.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    report = dict(mode=mode, case=matches[0], cases_path=str(args.cases.resolve()),
                  query=query, query_sha256=hashlib.sha256(query.encode()).hexdigest(),
                  timeout_ms=args.timeout_ms, elapsed_seconds=elapsed,
                  result_rows=count if args.profile else None, indexes=indexes, plan=plan)
    with destination.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(f'Saved: {destination}')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
