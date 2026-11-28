"""Run a separate Q3 candidate against a previously verified case on WSL."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from diagnose_q3 import active_benchmarks, display_plan
from dotenv import load_dotenv
from neo4j import GraphDatabase, Query


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', choices=['baseline', 'group_parallel', 'account_cycles', 'minimum_anchor', 'indexed_start', 'indexed_distinct'])
    parser.add_argument('--case', default='cycles-4d')
    parser.add_argument('--experiment', type=Path, default=ROOT / 'results/hi-small-cases-04')
    parser.add_argument('--profile', action='store_true')
    parser.add_argument('--explain', action='store_true')
    parser.add_argument('--timeout-ms', type=int, default=180000)
    args = parser.parse_args()
    if args.profile and args.explain:
        parser.error('Choose either --explain or --profile')
    if args.timeout_ms <= 0:
        parser.error('--timeout-ms must be positive')
    if not args.explain and active_benchmarks():
        raise RuntimeError('A benchmark is running; wait before testing candidates.')
    signature = json.loads((args.experiment / 'experiment.json').read_text())
    case = next(c for c in signature['config']['cases'] if c['case_id'] == args.case and c['query_id'] == 'Q3')
    baseline = ROOT / 'queries/Q3.cypher'
    if hashlib.sha256(baseline.read_bytes()).hexdigest() != signature['queries']['Q3.cypher']:
        raise RuntimeError('Baseline differs from the verified experiment.')
    verification = json.loads((args.experiment / 'verify' / (args.case + '.json')).read_text())
    if verification['status'] != 'match':
        raise RuntimeError('Case was not verified on both engines.')
    reference = args.experiment / 'verify/neo4j' / (args.case + '.jsonl')
    if hashlib.sha256(reference.read_bytes()).hexdigest() != verification['neo4j']['sha256']:
        raise RuntimeError('Reference JSONL hash does not match its verification report.')
    with reference.open() as stream:
        expected = Counter(tuple(json.loads(line)) for line in stream)
    path = baseline if args.candidate == 'baseline' else Path(__file__).parent / (args.candidate + '.cypher')
    query = path.read_text()
    params = {key: case[key] for key in ['t0', 't1']}
    mode = 'EXPLAIN' if args.explain else 'PROFILE' if args.profile else 'RUN'
    print(f'{mode} {args.candidate} / {args.case}', flush=True)
    load_dotenv(ROOT / '.env', override=False)
    report = dict(mode=mode, candidate=args.candidate, query=query, case=case,
                  timeout_ms=args.timeout_ms, baseline_sha256=signature['queries']['Q3.cypher'])
    started = time.perf_counter()
    try:
        uri = 'bolt://127.0.0.1:' + os.getenv('BOLT_PORT', '7687')
        with GraphDatabase.driver(uri, auth=('neo4j', os.environ['NEO4J_PASSWORD'])) as driver:
            with driver.session(database='neo4j') as session:
                session.run('RETURN 1').consume()
                started = time.perf_counter()
                prefix = '' if mode == 'RUN' else mode + '\n'
                result = session.run(Query(prefix + query, timeout=args.timeout_ms / 1000), params)
                actual = Counter(tuple(row) for row in result)
                summary = result.consume()
                report.update(elapsed_seconds=time.perf_counter() - started,
                              result_rows=None if args.explain else sum(actual.values()),
                              identical_multiset=None if args.explain else actual == expected,
                              plan=summary.profile if args.profile else summary.plan)
                if report['plan']:
                    display_plan(report['plan'], args.profile)
                if not args.explain and actual != expected:
                    raise RuntimeError('Candidate differs from verified result multiset.')
    except Exception as exc:
        report.update(error=str(exc), elapsed_seconds=time.perf_counter() - started)
        raise
    finally:
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        out = ROOT / 'results/diagnostics' / f"q3-{args.candidate}-{mode.lower()}-{stamp}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open('x') as stream:
            json.dump(report, stream, indent=2)
        print(json.dumps({k: report[k] for k in ['elapsed_seconds', 'result_rows', 'identical_multiset', 'error'] if k in report}), flush=True)
        print(f'Saved: {out}', flush=True)


if __name__ == '__main__':
    main()
