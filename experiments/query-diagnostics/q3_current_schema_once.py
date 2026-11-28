"""Run Q3 exactly once per case/system, compare full outputs, collect EXPLAIN after timing."""
import argparse
from contextlib import closing
import csv
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import zipfile

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
sys.path.insert(0, str(FOLDER))
sys.path.insert(0, str(ROOT))
from run import docker, log, render_plan, save, start
from db import Database, compose, read_json
from runner import canonical, differences


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def index_inventory(db):
    if db.pg:
        return [list(r) for r in db.rows("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1")]
    return [r.data() for r in db.rows("SHOW INDEXES YIELD * RETURN * ORDER BY name")]


def assert_indexes(system, indexes):
    if system == "postgres":
        expected = read_json(ROOT / "results/q3-postgres-without-three-indexes-once/indexes-final.json")
        assert indexes == [[r["indexname"], r["indexdef"]] for r in expected]
    else:
        assert len(indexes) == 1 and indexes[0]["name"] == "account_key"
        assert indexes[0]["state"] == "ONLINE" and indexes[0]["owningConstraint"] == "account_key"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="q3-both-current-indexes-once")
    options = parser.parse_args()
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", options.output)
    host = json.loads(docker("info", "--format",
        '{"logical_cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"docker_version":"{{.ServerVersion}}"}'))
    assert host["logical_cpus"] > 0
    out = ROOT / "results" / options.output
    out.mkdir(exist_ok=False)
    os.environ.update(COMPOSE_PROJECT_NAME="aml-" + out.name, DB_CPUS="0", DB_MEMORY="4g",
                      NEO4J_HEAP="1G", NEO4J_PAGECACHE="1G", PREPARED_DIR="./prepared",
                      COMPOSE_FILE=os.pathsep.join(map(str, (ROOT / "compose.yaml", FOLDER / "compose.diagnostics.yaml"))))
    cases = [c for c in read_json(ROOT / "cases.json")["cases"] if c["query_id"] == "Q3"]
    assert len(cases) == 3
    snapshots = out / "queries"
    snapshots.mkdir()
    queries = {}
    for system, extension in (("postgres", "sql"), ("neo4j", "cypher")):
        path = ROOT / "queries" / ("Q3." + extension)
        statement = path.read_text(encoding="utf-8")
        assert not re.search(r"\bUSING\s+(INDEX|SCAN|JOIN)\b|/\*\+|\bCYPHER\s+runtime\b", statement, re.I)
        queries[system] = statement
        shutil.copyfile(path, snapshots / path.name)
    receipts = {s: read_json(ROOT / "results/q3-preplan-cpu" / f"source-import-{s}.json") for s in queries}
    save(out / "experiment.json", dict(host=host, cases=cases, memory_bytes=4 * 2**30, cpu_quota=None,
        repetitions_per_case=1, warmups=0, query_mode="Ordinary SQL/Cypher execution; no PROFILE or EXPLAIN ANALYZE",
        timeout_ms=900000, timing="Client monotonic time from submission through complete result consumption; connection and export excluded",
        verification="Full canonical result multiset, including duplicate multiplicity, from that same execution",
        plans="EXPLAIN only, after each timed execution; no additional query execution",
        queries={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in snapshots.iterdir()},
        index_state="PostgreSQL: three Q3-support indexes removed; Neo4j: account_key only"))
    runs, configurations = [], {}
    try:
        for system in ("postgres", "neo4j"):
            log("Starting", system)
            service = start(system, receipts[system])
            with closing(Database(system, 900000)) as db:
                inventory = index_inventory(db)
                assert_indexes(system, inventory)
                if db.pg:
                    version = [list(r) for r in db.rows("SELECT version()")]
                    settings = [list(r) for r in db.rows("SELECT name,setting,unit,source FROM pg_settings WHERE name IN "
                        "('shared_buffers','work_mem','max_parallel_workers','max_parallel_workers_per_gather',"
                        "'parallel_leader_participation','jit') ORDER BY name")]
                else:
                    version = [r.data() for r in db.rows("CALL dbms.components() YIELD name,versions,edition RETURN name,versions,edition")]
                    assert version[0]["edition"] == "community" and version[0]["versions"] == ["5.26.5"]
                    settings = [r.data() for r in db.rows("SHOW SETTINGS YIELD name,value,isExplicitlySet "
                        "WHERE name STARTS WITH 'server.memory.' OR name CONTAINS 'runtime' "
                        "RETURN name,value,isExplicitlySet ORDER BY name")]
                configurations[system] = dict(service=service, version=version, indexes=inventory, settings=settings)
                save(out / "configuration.json", configurations)
            for case in cases:
                cid = case["case_id"]
                params = {k: case[k] for k in ("t0", "t1")}
                if system == "postgres":
                    params = {k: datetime.fromisoformat(v) for k, v in params.items()}
                statement = queries[system]
                marker = out / "executions" / system / f"{cid}.json"
                assert not marker.exists()
                with closing(Database(system, 900000)) as db:
                    record = dict(dbms=system, case_id=cid, query_id="Q3", executions=1,
                                  parameters=params, started_at=datetime.now().astimezone().isoformat(), status="running")
                    save(marker, record)
                    log(system, cid, "RUN once")
                    started = time.perf_counter_ns()
                    try:
                        records = [tuple(r) for r in db.rows(statement, params)]
                    except BaseException as exc:
                        record.update(status="error", latency_ms=(time.perf_counter_ns() - started) / 1e6,
                                      error_type=type(exc).__name__, error_message=str(exc))
                        save(marker, record)
                        raise
                    elapsed = (time.perf_counter_ns() - started) / 1e6
                    record.update(status="ok", latency_ms=elapsed, row_count=len(records))
                    save(marker, record)
                    target = out / "results" / system / f"{cid}.jsonl"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    verified = canonical(iter(records), "Q3", target)
                    del records
                    record["result"] = verified
                    save(marker, record)
                    runs.append(dict(dbms=system, case_id=cid, query_id="Q3", phase="measure", repetition=1,
                                     latency_ms=elapsed, row_count=verified["rows"], result_sha256=verified["sha256"], status="ok"))
                    write_csv(out / "runs.csv", runs)
                    log(system, cid, "ms", round(elapsed, 3), "rows", verified["rows"])
                    # EXPLAIN is deliberately after the measured run and does not execute Q3.
                    if db.pg:
                        raw_plan = db.pg.execute("EXPLAIN (VERBOSE, SETTINGS, FORMAT JSON) " + statement, params).fetchone()[0]
                        plan = raw_plan[0]["Plan"]
                    else:
                        result = db.session.run("EXPLAIN " + statement, params)
                        plan = raw_plan = result.consume().plan
                    destination = out / "plans" / system
                    save(destination / f"{cid}-explain.json", raw_plan)
                    (destination / f"{cid}-explain.txt").write_text(render_plan(plan, system), encoding="utf-8")
            with closing(Database(system, 900000)) as db:
                after = index_inventory(db)
                assert_indexes(system, after)
                save(out / f"indexes-after-{system}.json", after)
            compose("stop", system)
        comparison = []
        for case in cases:
            cid = case["case_id"]
            pg, neo = [next(r for r in runs if r["dbms"] == s and r["case_id"] == cid) for s in ("postgres", "neo4j")]
            same = pg["row_count"] == neo["row_count"] and pg["result_sha256"] == neo["result_sha256"]
            report = dict(status="match" if same else "mismatch", postgres=dict(rows=pg["row_count"], sha256=pg["result_sha256"]),
                          neo4j=dict(rows=neo["row_count"], sha256=neo["result_sha256"]))
            if not same:
                report["differences"] = differences(out / "results/postgres" / f"{cid}.jsonl", out / "results/neo4j" / f"{cid}.jsonl")
            save(out / "verification" / f"{cid}.json", report)
            comparison.append(dict(case_id=cid, t0=case["t0"], t1=case["t1"], postgres_ms=pg["latency_ms"],
                neo4j_ms=neo["latency_ms"], neo4j_over_postgres=neo["latency_ms"] / pg["latency_ms"],
                postgres_rows=pg["row_count"], neo4j_rows=neo["row_count"], verification=report["status"], executions_per_system=1))
        write_csv(out / "comparison.csv", comparison)
        assert len(runs) == 6 and all(r["status"] == "ok" for r in runs)
        matches = all(r["verification"] == "match" for r in comparison)
        save(out / "validation.json", dict(status="passed" if matches else "mismatch", actual_query_executions=6,
            repetitions_per_case_per_system=1, warmups=0, full_result_multisets_match=matches,
            index_state_confirmed_before_and_after=True, schema_mutations_executed=False))
        save(out / "completion.json", dict(status="complete", full_result_multisets_match=matches,
            completed_at=datetime.now().astimezone().isoformat()))
    except BaseException as exc:
        save(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        compose("down")
    with zipfile.ZipFile(out / "all-results.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for p in sorted(out.rglob("*")):
            if p.is_file() and p.name != "all-results.zip":
                archive.write(p, p.relative_to(out))
    log("Completed", out.name)


if __name__ == "__main__":
    main()
