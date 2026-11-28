"""Benchmark the ten-account Q3 against both original HI-Small stores."""
import csv
import hashlib
import os
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

folder = Path(__file__).resolve().parent
root = folder.parents[1]
sys.path.insert(0, str(root))
from db import Database, SYSTEMS, compose, read_json, reconcile, save_json, service_info
from runner import benchmark, summarize, verify


def test_fixture(db, stmt, params):
    # Two orientations and a parallel transfer on the first forward edge.
    ring = [1, 9, 2, 8, 3, 7, 4, 6, 5, 10]
    lo, hi = case['t0'], case['t1']
    edges = []

    def add_ring(nodes, prefix):
        for i, src in enumerate(nodes):
            edges.append((src, nodes[(i + 1) % len(nodes)], f'{prefix}{i}', lo))

    add_ring(ring, 'f')
    add_ring([ring[0], *reversed(ring[1:])], 'r')
    edges.extend([(1, 9, 'parallel', lo), (1, 9, 'excluded', hi), (1, 1, 'self', lo)])
    add_ring(list(range(21, 30)), 'nine')
    add_ring(list(range(31, 42)), 'eleven')
    add_ring([51, 52, 53, 54, 55], 'a')
    add_ring([51, 56, 57, 58, 59], 'b')
    expected = sorted([tuple(f'f{i}' for i in range(10)),
                       ('parallel', *(f'f{i}' for i in range(1, 10))),
                       tuple(f'r{i}' for i in range(10))])
    if db.pg:
        with db.pg.transaction(force_rollback=True):
            db.pg.execute('CREATE TEMP TABLE transfers (src_key bigint, dst_key bigint, txn_id text, ts timestamp)')
            with db.pg.cursor() as cur:
                cur.executemany('INSERT INTO transfers VALUES (%s,%s,%s,%s)', edges)
            actual = sorted(tuple(row) for row in db.rows(stmt, params))
    else:
        label, rel = 'Q3TenFixtureAccount', 'Q3_TEN_FIXTURE_TRANSFER'
        with db.session.begin_transaction() as tx:
            keys = sorted({edge[i] for edge in edges for i in (0, 1)})
            assert tx.run(f'MATCH (n:{label}) RETURN count(n)').single()[0] == 0
            tx.run(f'UNWIND $keys AS k CREATE (:{label} {{acc_key:k}})', keys=keys).consume()
            tx.run(f'UNWIND $edges AS e MATCH (s:{label} {{acc_key:e[0]}}),'
                   f'(d:{label} {{acc_key:e[1]}}) CREATE (s)-[:{rel} '
                   '{txn_id:e[2], ts:localdatetime(e[3])}]->(d)', edges=edges).consume()
            isolated = stmt.replace(':Account', ':' + label).replace(':TRANSFER', ':' + rel)
            actual = sorted(tuple(row) for row in tx.run(isolated, params))
            tx.rollback()
    assert actual == expected, actual
    save_json(out / 'verify' / f'fixture-{db.system}.json', dict(expected=expected, actual=actual))


out = root / 'results' / (sys.argv[1] if len(sys.argv) == 2 else 'q3-10accounts-1day-1cpu-4g')
out.mkdir(exist_ok=True)
if (out/'runs.csv').exists():
    raise FileExistsError(f'Benchmark measurements already exist in {out}')
source = root / 'results/q3-preplan-cpu'
os.environ.update(COMPOSE_PROJECT_NAME='aml-q3-ten', EXPERIMENT_ID=out.name, PREPARED_DIR='./prepared',
                  COMPOSE_FILE=os.pathsep.join(map(str, (root/'compose.yaml', source/'volumes.yaml',
                                                         folder/'compose.benchmark.yaml'))),
                  DB_CPUS='1', DB_MEMORY='4g', NEO4J_HEAP='1G', NEO4J_PAGECACHE='1G')
receipts = {s: read_json(source / f'source-import-{s}.json') for s in SYSTEMS}
manifest = receipts['postgres']['manifest']
assert manifest == receipts['neo4j']['manifest']
case, = read_json(root / 'cases-q3-1day.json')['cases']
cid = case['case_id'] = 'q3-1day-10accounts'
cases = {cid: case}
args = SimpleNamespace(warmup=5, repetitions=10, timeout_ms=900000, seed=42)
files = dict(postgres=folder/'Q3.sql', neo4j=folder/'Q3.cypher')
signature = dict(config=dict(cases=[case], distinct_accounts=10, **vars(args)),
                 manifest=manifest, queries={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in files.values()})
if (out/'experiment.json').exists() and read_json(out/'experiment.json') != signature:
    raise ValueError('Choose another output directory for different settings.')
save_json(out/'experiment.json', signature)
configuration = {}
try:
    for phase in ('verify', 'benchmark'):
        for system in SYSTEMS:
            print(phase, system, datetime.now().isoformat(timespec='seconds'), flush=True)
            volume = receipts[system]['service']['volume']
            if subprocess.check_output(['docker','ps','--filter',f'volume={volume}','-q']).strip():
                raise RuntimeError(f'Volume {volume} is already in use')
            compose('up','-d',system)
            deadline = time.monotonic() + 240
            while True:
                try:
                    with closing(Database(system, args.timeout_ms)) as probe:
                        list(probe.rows('SELECT 1' if probe.pg else 'RETURN 1'))
                    break
                except Exception:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(2)
            service = service_info(system)
            container = compose('ps', '-q', system, capture=True).strip()
            healthcheck = subprocess.check_output(['docker','inspect','--format',
                '{{json .Config.Healthcheck.Test}}',container], text=True).strip()
            assert healthcheck == '["NONE"]', healthcheck
            assert service['volume'] == volume and service['image'] == receipts[system]['service']['image']
            assert service['nano_cpus'] == 10**9 and service['memory_bytes'] == 4*2**30
            assert compose('ps','--services','--status','running',capture=True).split() == [system]
            params = {k: case[k] for k in ('t0', 't1')}
            if system == 'postgres':
                params = {k:datetime.fromisoformat(v) for k,v in params.items()}
            statement = files[system].read_text(encoding='utf-8')
            prepared = {cid:(statement, params)}
            with closing(Database(system, args.timeout_ms)) as db:
                if phase == 'verify':
                    counts = reconcile(db, manifest)
                    configuration[system] = dict(service=service, counts=counts, version=receipts[system]['version'],
                                                 docker_healthcheck='disabled')
                    save_json(out/'configuration.json',configuration)
                    test_fixture(db, statement, params)
                    print(system, 'fixture passed; verifying full window', flush=True)
                    verify(db, prepared, cases, out)
                    assert read_json(out/'verify'/f'{cid}.json')[system]['rows'] == 0
                else:
                    assert configuration[system]['service'] == service
                    benchmark(db, prepared, cases, out, args)
                    with (out/'runs.csv').open(newline='') as f:
                        rows = [r for r in csv.DictReader(f) if r['dbms'] == system]
                    assert [r['phase'] for r in rows] == ['warmup']*5 + ['measure']*10
                    assert all(r['status']=='ok' and int(r['row_count'])==0 for r in rows)
            compose('stop',system)
    summarize(out)
finally:
    compose('down')
