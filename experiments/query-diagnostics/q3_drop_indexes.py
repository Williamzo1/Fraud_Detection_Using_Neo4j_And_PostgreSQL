"""Persistently remove the three requested PostgreSQL indexes and execute Q3 once per case."""
import argparse
from contextlib import closing
import csv
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import zipfile

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
sys.path.insert(0, str(FOLDER))
sys.path.insert(0, str(ROOT))
from run import audit, docker, log, render_plan, save
from run import start as start_service
from db import Database, compose, identifier, read_json
from psycopg.sql import Literal
import re

TARGETS = ("transfers_cycle_start", "transfers_src_ts", "transfers_cycle_close")
INDEX_SQL = "SELECT schemaname,tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY indexname"
CONSTRAINT_SQL = ("SELECT conname,contype,convalidated,pg_get_constraintdef(oid) AS definition FROM pg_constraint "
                  "WHERE conrelid IN ('public.accounts'::regclass,'public.transfers'::regclass) ORDER BY conname")


def records(db, statement):
    with db.pg.cursor() as cur:
        cur.execute(statement)
        names = [c.name for c in cur.description]
        return [dict(zip(names, r)) for r in cur]


def descendants(node):
    yield node
    for child in node.get("Plans", []):
        yield from descendants(child)


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="q3-postgres-without-three-indexes-once")
    args = parser.parse_args()
    host = json.loads(docker("info", "--format",
        '{"logical_cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"docker_version":"{{.ServerVersion}}"}'))
    assert host["logical_cpus"] > 0 and host["memory_bytes"] > 0, "Docker engine is not ready"
    out = ROOT / "results" / identifier(args.output)
    out.mkdir(exist_ok=False)
    os.environ.update(COMPOSE_PROJECT_NAME="aml-" + out.name, EXPERIMENT_ID=out.name,
                      DB_CPUS="0", DB_MEMORY="4g", PREPARED_DIR="./prepared",
                      NEO4J_HEAP="1G", NEO4J_PAGECACHE="1G",
                      COMPOSE_FILE=os.pathsep.join(map(str, (ROOT / "compose.yaml", FOLDER / "compose.diagnostics.yaml"))))
    source = ROOT / "results/q123-community-analyze-profile-once-02"
    cases = [c for c in read_json(ROOT / "cases.json")["cases"] if c["query_id"] == "Q3"]
    statement = (ROOT / "queries/Q3.sql").read_text(encoding="utf-8")
    signature = hashlib.sha256((ROOT / "queries/Q3.sql").read_bytes()).hexdigest()
    assert signature == read_json(source / "experiment.json")["queries"]["Q3.sql"]
    save(out / "experiment.json", dict(host=host, cases=cases, query_sha256=signature,
        action="Permanently DROP the three requested indexes on original database aml",
        target_indexes=TARGETS, resource_limits=dict(memory_bytes=4 * 2**30, cpu_quota=None),
        warmup=0, instrumented_executions_per_case=1, explain_only_per_case=1, timeout_ms=900000,
        previous_result_source=str(source.relative_to(ROOT)), neo4j_results="Historical reference; not rerun",
        timing_note="Single instrumented runs; before/after wall-time ratios are not repeated benchmark estimates"))
    shutil.copyfile(ROOT / "queries/Q3.sql", out / "Q3.sql")
    shutil.copyfile(FOLDER / "compose.diagnostics.yaml", out / "compose.diagnostics.yaml")
    receipt = read_json(ROOT / "results/q3-preplan-cpu/source-import-postgres.json")
    try:
        service = start_service("postgres", receipt)
        save(out / "service.json", service)
        with closing(Database("postgres", 900000)) as db:
            database = records(db, "SELECT current_database() AS database,current_user AS db_user,version() AS version")
            assert database[0]["database"] == "aml"
            save(out / "database.json", database)
            before = records(db, INDEX_SQL)
            constraints_before = records(db, CONSTRAINT_SQL)
            save(out / "indexes-before.json", before)
            save(out / "constraints-before.json", constraints_before)
            existing = [name for name in TARGETS if name in {r["indexname"] for r in before}]
            restore = [r["indexdef"] + ";" for r in before if r["indexname"] in TARGETS]
            (out / "recreate-removed-indexes.sql").write_text("\n".join(restore) + "\n", encoding="utf-8")
            if existing:
                drop = "DROP INDEX " + ", ".join("public." + name for name in existing)
                def drop_committed():
                    with db.pg.transaction():
                        db.pg.execute("SET LOCAL lock_timeout = '5s'")
                        db.pg.execute(drop)
                audit(out, "postgres", "drop-indexes-committed", drop, drop_committed)
                log("Committed DROP INDEX", ", ".join(existing))
            after = records(db, INDEX_SQL)
            constraints_after = records(db, CONSTRAINT_SQL)
            assert not ({r["indexname"] for r in after} & set(TARGETS))
            assert {r["indexname"] for r in after} == {r["indexname"] for r in before} - set(TARGETS)
            assert constraints_before == constraints_after
            save(out / "indexes-after.json", after)
            save(out / "constraints-after.json", constraints_after)
            save(out / "schema-change.json", dict(status="committed", database="aml", volume=service["volume"],
                dropped=existing, already_absent=[n for n in TARGETS if n not in existing],
                remaining_indexes=[r["indexname"] for r in after], constraints_unchanged=True,
                restored_after_run=False))
            notices = []
            db.pg.add_notice_handler(lambda n: notices.append(dict(severity=n.severity, message=n.message_primary)))
            audit(out, "postgres", "analyze-transfers", "ANALYZE VERBOSE public.transfers",
                  lambda: db.pg.execute("ANALYZE VERBOSE public.transfers"))
            save(out / "analyze-notices.json", notices)
            db.pg.execute("SET track_io_timing = on")
            save(out / "settings.json", records(db, "SELECT name,setting,unit,source FROM pg_settings ORDER BY name"))
            plans = out / "plans/postgres"
            plans.mkdir(parents=True)
            summaries, operators = [], []
            for case in cases:
                cid = case["case_id"]
                params = {k: datetime.fromisoformat(case[k]) for k in ("t0", "t1")}
                for mode, prefix in (("explain", "EXPLAIN (VERBOSE, SETTINGS, FORMAT JSON) "),
                    ("profile", "EXPLAIN (ANALYZE, BUFFERS, WAL, SETTINGS, VERBOSE, SUMMARY, TIMING, FORMAT JSON) ")):
                    command = prefix + statement
                    log(cid, mode, "once")
                    raw = audit(out, "postgres", f"{cid}-{mode}", command,
                                lambda s=command: db.pg.execute(s, params).fetchone()[0], params)
                    save(plans / f"{cid}-{mode}.json", raw)
                    (plans / f"{cid}-{mode}.txt").write_text(render_plan(raw[0]["Plan"], "postgres"), encoding="utf-8")
                    runnable = re.sub(r"%\((\w+)\)s", lambda m: Literal(params[m[1]]).as_string(), command)
                    (out / "commands/postgres" / f"{cid}-{mode}.sql").write_text(runnable.rstrip() + ";\n", encoding="utf-8")
                    if mode == "explain":
                        continue
                    plan = raw[0]["Plan"]
                    nodes = list(descendants(plan))
                    for node in nodes:
                        operators.append(dict(case_id=cid, operator=node["Node Type"], index=node.get("Index Name"),
                            estimated_rows=node.get("Plan Rows"), actual_rows=node.get("Actual Rows"),
                            actual_loops=node.get("Actual Loops"), actual_total_time_ms=node.get("Actual Total Time"),
                            rows_removed_by_filter=node.get("Rows Removed by Filter"),
                            rows_removed_by_join_filter=node.get("Rows Removed by Join Filter"),
                            shared_hit_blocks=node.get("Shared Hit Blocks"), shared_read_blocks=node.get("Shared Read Blocks"),
                            temp_read_blocks=node.get("Temp Read Blocks"), temp_written_blocks=node.get("Temp Written Blocks"),
                            sort_method=node.get("Sort Method"), sort_space_kib=node.get("Sort Space Used"),
                            hash_batches=node.get("Hash Batches"), peak_memory_kib=node.get("Peak Memory Usage")))
                    assert not any(n.get("Index Name") in TARGETS for n in nodes)
                    old_pg = read_json(source / "plans/postgres" / f"{cid}-profile.json")[0]
                    old_neo = read_json(source / "plans/neo4j" / f"{cid}-summary.json")
                    rows = plan["Actual Rows"] * plan["Actual Loops"]
                    assert rows == old_neo["result_rows"] == old_pg["Plan"]["Actual Rows"] == 0
                    summary = dict(case_id=cid, t0=case["t0"], t1=case["t1"], result_rows=rows,
                        execution_ms=raw[0]["Execution Time"], planning_ms=raw[0]["Planning Time"],
                        shared_hit_blocks=plan.get("Shared Hit Blocks"), shared_read_blocks=plan.get("Shared Read Blocks"),
                        temp_read_blocks=plan.get("Temp Read Blocks"), temp_written_blocks=plan.get("Temp Written Blocks"),
                        io_read_time_ms=plan.get("I/O Read Time"),
                        workers_launched=max((n.get("Workers Launched", 0) for n in nodes), default=0),
                        indexes_used=";".join(sorted({n["Index Name"] for n in nodes if "Index Name" in n})),
                        postgres_previous_with_indexes_execution_ms=old_pg["Execution Time"],
                        neo4j_previous_available_ms=old_neo["result_available_after_ms"],
                        neo4j_previous_consumed_ms=old_neo["result_consumed_after_ms"],
                        historical_row_count_match=True, instrumented_executions=1)
                    summaries.append(summary)
                    log(cid, "execution ms", summary["execution_ms"], "rows", rows)
                    write_csv(out / "comparison.csv", summaries)
                    write_csv(out / "operators.csv", operators)
            final_indexes = records(db, INDEX_SQL)
            assert final_indexes == after
            save(out / "indexes-final.json", final_indexes)
        save(out / "completion.json", dict(status="complete", cases=len(cases), dropped_indexes=existing,
            index_deletion="Persistent on original database; no rollback or automatic recreation",
            repetitions_per_case=1, warmup=0, queries_unchanged=True,
            historical_row_counts_match=True, completed_at=datetime.now().astimezone().isoformat()))
        save(out / "validation.json", dict(status="passed", target_indexes_absent=True,
            constraints_unchanged=True, sql_sha256_unchanged=signature,
            expected_cases=3, successful_instrumented_executions=len(summaries),
            all_instrumented_executions_once=True, no_optimizer_hints=True))
    except BaseException as exc:
        save(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        compose("down")
    archive = out / "all-results.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            if p.is_file() and p != archive:
                z.write(p, p.relative_to(out))
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
    log("Completed", out.name)


if __name__ == "__main__":
    main()
