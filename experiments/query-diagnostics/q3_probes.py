"""One-shot Q3 causal probes, with no optimizer hints or production query edits."""
from contextlib import closing
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys
import time

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
sys.path.insert(0, str(FOLDER))
sys.path.insert(0, str(ROOT))
from run import audit, docker, log, render_plan, save, start
from db import Database, compose, read_json
from neo4j import Query

logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)
OUT = ROOT / "results/q3-cause-analysis"
OBS = OUT / "controlled"


def sample_os(system):
    cid = compose("ps", "-q", system, capture=True).strip()
    sample = {}
    for name in ("cpu.stat", "memory.current", "memory.peak", "memory.events", "io.stat"):
        try:
            sample[name] = docker("exec", cid, "cat", "/sys/fs/cgroup/" + name)
        except Exception as exc:
            sample[name] = dict(unavailable=str(exc))
    return sample


def sample_gc(db):
    try:
        return [r.data() for r in db.rows(
            "CALL dbms.queryJmx($pattern) YIELD name,attributes RETURN name,attributes",
            dict(pattern="java.lang:type=GarbageCollector,name=*"))]
    except Exception as exc:
        return dict(unavailable=str(exc))


def profile_neo(db, name, stmt, params):
    before_gc = sample_gc(db)
    before_os = sample_os("neo4j")
    command = "PROFILE " + stmt
    def execute():
        result = db.session.run(Query(command, timeout=900), params)
        rows = [list(r) for r in result]
        summary = result.consume()
        return dict(plan=summary.profile, rows=rows, result_available_after_ms=summary.result_available_after,
                    result_consumed_after_ms=summary.result_consumed_after)
    raw = audit(OBS, "neo4j", name, command, execute, params)
    raw.update(os_before=before_os, os_after=sample_os("neo4j"), gc_before=before_gc, gc_after=sample_gc(db))
    assert raw["rows"] == [], raw["rows"]
    save(OBS / "neo4j" / f"{name}.json", raw)
    (OBS / "neo4j" / f"{name}.txt").write_text(render_plan(raw["plan"], "neo4j"), encoding="utf-8")
    log("Neo4j", name, "available/consumed ms", raw["result_available_after_ms"], raw["result_consumed_after_ms"])


def profile_pg(db, name, stmt, params):
    command = "EXPLAIN (ANALYZE, BUFFERS, WAL, SETTINGS, VERBOSE, SUMMARY, FORMAT JSON) " + stmt
    raw = audit(OBS, "postgres", name, command, lambda: db.pg.execute(command, params).fetchone()[0], params)
    assert raw[0]["Plan"]["Actual Rows"] == 0
    save(OBS / "postgres" / f"{name}.json", raw)
    (OBS / "postgres" / f"{name}.txt").write_text(render_plan(raw[0]["Plan"], "postgres"), encoding="utf-8")
    log("PostgreSQL", name, "execution ms", raw[0]["Execution Time"])


def main():
    OBS.mkdir(exist_ok=False)
    receipt_folder = ROOT / "results/q3-preplan-cpu"
    receipts = {s: read_json(receipt_folder / f"source-import-{s}.json") for s in ("postgres", "neo4j")}
    original_pg = receipts["postgres"]["service"]["volume"]
    copy_pg = "aml-q3-cause-analysis_pg_data"
    assert not docker("ps", "--filter", f"volume={original_pg}", "-q")
    if copy_pg in docker("volume", "ls", "--format", "{{.Name}}").splitlines():
        raise FileExistsError(copy_pg)
    docker("volume", "create", copy_pg)
    log("Cloning PostgreSQL for index-only diagnostic changes")
    docker("run", "--rm", "--network", "none", "--entrypoint", "bash",
           "--mount", f"type=volume,source={original_pg},target=/source,readonly",
           "--mount", f"type=volume,source={copy_pg},target=/destination", "postgres:16.8",
           "-c", "set -e; test -z \"$(ls -A /destination)\"; cp -a /source/. /destination/")
    override = OBS / "volumes.yaml"
    override.write_text(f"volumes:\n  pg_data:\n    external: true\n    name: {copy_pg}\n", encoding="utf-8")
    os.environ.update(COMPOSE_PROJECT_NAME="aml-q3-cause-analysis", DB_CPUS="0", DB_MEMORY="4g",
                      NEO4J_HEAP="1G", NEO4J_PAGECACHE="1G", PREPARED_DIR="./prepared",
                      COMPOSE_FILE=os.pathsep.join(map(str, (ROOT / "compose.yaml", FOLDER / "compose.diagnostics.yaml", override))))
    params = dict(t0="2022-09-01T00:00:00", t1="2022-09-02T00:00:00")
    cypher = (ROOT / "queries/Q3.cypher").read_text(encoding="utf-8")
    sql = (ROOT / "queries/Q3.sql").read_text(encoding="utf-8")
    try:
        service = start("neo4j", receipts["neo4j"])
        save(OBS / "neo4j-service.json", service)
        with closing(Database("neo4j", 900000)) as db:
            for hours in (6, 12, 24):
                high = f"2022-09-01T{hours:02}:00:00" if hours != 24 else params["t1"]
                stmt = cypher.replace("localdatetime($t0)", "localdatetime('" + params["t0"] + "')")
                stmt = stmt.replace("localdatetime($t1)", "localdatetime('" + high + "')")
                command = "EXPLAIN " + stmt
                name = f"literal-{hours}h-explain"
                def execute():
                    result = db.session.run(command)
                    return result.consume().plan
                plan = audit(OBS, "neo4j", name, command, execute)
                save(OBS / "neo4j" / f"{name}.json", plan)
            profile_neo(db, "baseline-with-resource-counters", cypher, params)
            distinct = cypher.replace("AND b <> c", "AND a <> b AND a <> c AND b <> c")
            assert distinct != cypher and "USING " not in distinct
            profile_neo(db, "explicit-distinct-no-hints", distinct, params)
        compose("stop", "neo4j")
        receipts["postgres"]["service"]["volume"] = copy_pg
        service = start("postgres", receipts["postgres"])
        save(OBS / "postgres-service.json", service)
        pg_params = {k: datetime.fromisoformat(v) for k, v in params.items()}
        with closing(Database("postgres", 900000)) as db:
            db.pg.execute("SET track_io_timing = on")
            before = [list(r) for r in db.rows("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1")]
            profile_pg(db, "baseline-clone", sql, pg_params)
            db.pg.execute("BEGIN")
            try:
                db.pg.execute("DROP INDEX public.transfers_cycle_start")
                db.pg.execute("DROP INDEX public.transfers_cycle_close")
                profile_pg(db, "without-two-q3-specific-indexes", sql, pg_params)
            finally:
                db.pg.execute("ROLLBACK")
            after = [list(r) for r in db.rows("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1")]
            assert before == after
            save(OBS / "postgres-index-control.json", dict(before=before, after=after,
                dropped_only_in_clone_transaction=["transfers_cycle_start", "transfers_cycle_close"],
                transaction="rolled back", original_volume_untouched=original_pg, clone_volume=copy_pg))
        compose("stop", "postgres")
        save(OBS / "completion.json", dict(status="complete", neo4j_explains=3, neo4j_profiles=2,
             postgres_explain_analyze=2, repetitions_per_variant=1, optimizer_hints=False,
             caveat="Sequential single-run diagnostics, not a controlled repeated timing benchmark; compare structural work first"))
    except BaseException as exc:
        save(OBS / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        compose("down")


if __name__ == "__main__":
    main()
