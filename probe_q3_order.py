"""Controlled Q3 diagnostic: profile a separate traversal order, leaving Q3 intact."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from dotenv import load_dotenv
from neo4j import GraphDatabase, Query

from diagnose_q3 import ROOT, active_benchmarks, display_plan


# SKIP 0 preserves all rows and introduces boundaries between the stages.
# The ordering constraints ensure three distinct accounts, hence distinct edges,
# even though these are separate MATCH clauses. Parallel transfers are preserved.
QUERY = '''MATCH (a:Account)-[x:TRANSFER]->(b:Account)
USING INDEX x:TRANSFER(ts)
WHERE x.ts >= localdatetime($t0) AND x.ts < localdatetime($t1)
  AND a.acc_key < b.acc_key
WITH a,b,x SKIP 0
MATCH (b)-[y:TRANSFER]->(c:Account)
WHERE y.ts >= localdatetime($t0) AND y.ts < localdatetime($t1)
  AND a.acc_key < c.acc_key AND b <> c
WITH a,b,c,x,y SKIP 0
MATCH (c)-[z:TRANSFER]->(a)
WHERE z.ts >= localdatetime($t0) AND z.ts < localdatetime($t1)
RETURN x.txn_id, y.txn_id, z.txn_id'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiment', type=Path, default=ROOT / 'results/hi-small-cases-04')
    parser.add_argument('--case', default='cycles-4d')
    parser.add_argument('--timeout-ms', type=int, default=300000)
    args = parser.parse_args()
    if args.timeout_ms <= 0:
        parser.error('--timeout-ms must be positive')
    active = active_benchmarks()
    if active:
        raise RuntimeError(f'Benchmark is running: {active}')
    experiment = args.experiment
    signature = json.loads((experiment / 'experiment.json').read_text())
    source = (ROOT / 'queries/Q3.cypher').read_bytes()
    if hashlib.sha256(source).hexdigest() != signature['queries']['Q3.cypher']:
        raise RuntimeError('Current Q3 differs from the verified experiment.')
    cases = json.loads((experiment / 'cases.json').read_text())['cases']
    case = next(c for c in cases if c['case_id'] == args.case and c['query_id'] == 'Q3')
    frozen = next(c for c in signature['config']['cases'] if c['case_id'] == args.case)
    if case != frozen:
        raise RuntimeError('Case differs from the verified experiment.')
    verification = json.loads((experiment / 'verify' / (args.case + '.json')).read_text())
    if verification['status'] != 'match':
        raise RuntimeError('Case was not verified on both databases.')
    expected_path = experiment / 'verify/neo4j' / (args.case + '.jsonl')
    with expected_path.open() as stream:
        expected = Counter(tuple(json.loads(line)) for line in stream)
    load_dotenv(ROOT / '.env', override=False)
    uri = 'bolt://127.0.0.1:' + os.getenv('BOLT_PORT', '7687')
    params = {k: case[k] for k in ('t0', 't1')}
    print('PROFILE staged Q3; original query is unchanged.', flush=True)
    with GraphDatabase.driver(uri, auth=('neo4j', os.environ['NEO4J_PASSWORD'])) as driver:
        with driver.session(database='neo4j') as session:
            start = time.perf_counter()
            result = session.run(Query('PROFILE ' + QUERY, timeout=args.timeout_ms / 1000), params)
            actual = Counter(tuple(row) for row in result)
            summary = result.consume()
            elapsed = time.perf_counter() - start
    same = actual == expected
    report = dict(case=case, query=QUERY, elapsed_seconds=elapsed, result_rows=sum(actual.values()),
                  reference_rows=sum(expected.values()), identical_multiset=same,
                  missing_rows=sum((expected - actual).values()), extra_rows=sum((actual - expected).values()),
                  reference_path=str(expected_path), plan=summary.profile)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    out = ROOT / 'results/diagnostics' / ('q3-staged-profile-' + stamp + '.json')
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('x') as stream:
        json.dump(report, stream, indent=2)
    display_plan(summary.profile, True)
    print(f'Wall seconds: {elapsed:.3f}; rows: {sum(actual.values())}; identical multiset: {same}')
    print(f'Saved: {out}')
    if not same:
        raise RuntimeError('Results differ from the verified reference.')


if __name__ == '__main__':
    main()
