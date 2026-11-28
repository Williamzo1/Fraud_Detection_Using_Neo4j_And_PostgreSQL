"""Collect each EXPLAIN and instrumented execution once; no warmups or repetitions."""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
sys.path.insert(0, str(ROOT))
from db import Database, compose, identifier, read_json, reconcile, service_info
from runner import canonical, compile_cases, load_cases
from neo4j import Query


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    part.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    part.replace(path)


def log(*values):
    print(datetime.now().astimezone().isoformat(timespec="seconds"), *values, flush=True)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, encoding="utf-8").strip()


def audit(out, system, name, statement, action, params=None):
    path = out / "commands" / system / f"{name}.json"
    if path.exists():
        raise FileExistsError(f"Command already attempted: {path}")
    record = dict(dbms=system, name=name, statement=statement, parameters=params,
                  attempts=1, started_at=datetime.now().astimezone().isoformat(), status="running")
    save(path, record)
    started = time.perf_counter_ns()
    try:
        value = action()
    except BaseException as exc:
        record.update(status="error", error_type=type(exc).__name__, error_message=str(exc))
        raise
    else:
        record["status"] = "ok"
        return value
    finally:
        record.update(wall_ms=(time.perf_counter_ns() - started) / 1e6,
                      completed_at=datetime.now().astimezone().isoformat())
        save(path, record)


def start(system, receipt):
    volume = receipt["service"]["volume"]
    if docker("ps", "--filter", f"volume={volume}", "-q"):
        raise RuntimeError(f"Source volume is already in use: {volume}")
    compose("up", "-d", system)
    deadline = time.monotonic() + 240
    while True:
        try:
            with closing(Database(system, 5000)) as probe:
                list(probe.rows("SELECT 1" if probe.pg else "RETURN 1"))
            break
        except Exception:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
    cid = compose("ps", "-q", system, capture=True).strip()
    inspected = json.loads(docker("inspect", cid))[0]
    limits = inspected["HostConfig"]
    assert limits["Memory"] == limits["MemorySwap"] == 4 * 2**30
    assert all(limits[k] == 0 for k in ("NanoCpus", "CpuQuota", "CpuPeriod", "CpuShares"))
    assert not limits["CpusetCpus"]
    assert inspected["Config"]["Healthcheck"]["Test"] == ["NONE"]
    assert compose("ps", "--services", "--status", "running", capture=True).split() == [system]
    service = service_info(system)
    assert service["image"] == receipt["service"]["image"] and service["volume"] == volume
    return dict(**service, image_tag=inspected["Config"]["Image"], memory_swap_bytes=limits["MemorySwap"],
                cpu_quota=limits["CpuQuota"], cpu_period=limits["CpuPeriod"], cpu_shares=limits["CpuShares"],
                cpuset_cpus=limits["CpusetCpus"], healthcheck="disabled")


def export_rows(db, out, name, statement, params=None):
    def execute():
        if db.pg:
            with db.pg.cursor() as cur:
                cur.execute(statement, params)
                names = [c.name for c in cur.description]
                return [dict(zip(names, r)) for r in cur]
        return [r.data() for r in db.rows(statement, params)]
    result = audit(out, db.system, name, statement, execute, params)
    save(out / "metadata" / db.system / f"{name}.json", result)
    return result


def statistics(db, out, manifest, receipt, service):
    counts = audit(out, db.system, "counts", "Count accounts and transfers grouped by is_laundering",
                   lambda: reconcile(db, manifest))
    save(out / "metadata" / db.system / "counts.json", counts)
    if db.pg:
        export_rows(db, out, "version", "SELECT version() AS version")
        idx = export_rows(db, out, "indexes", "SELECT schemaname,tablename,indexname,indexdef "
                          "FROM pg_indexes WHERE schemaname='public' ORDER BY indexname")
        assert [[r["indexname"], r["indexdef"]] for r in idx] == receipt["indexes"]
        notices = []
        db.pg.add_notice_handler(lambda notice: notices.append(dict(severity=notice.severity,
            message=notice.message_primary, detail=notice.message_detail)))
        maintenance = []
        for table in ("accounts", "transfers"):
            stmt = f"ANALYZE VERBOSE public.{table}"
            audit(out, db.system, "analyze-" + table, stmt, lambda s=stmt: db.pg.execute(s))
            maintenance.append(stmt + ";")
        save(out / "metadata" / db.system / "analyze-notices.json", notices)
        audit(out, db.system, "enable-io-timing", "SET track_io_timing = on",
              lambda: db.pg.execute("SET track_io_timing = on"))
        export_rows(db, out, "settings", "SELECT name,setting,unit,source FROM pg_settings ORDER BY name")
        export_rows(db, out, "table-statistics", "SELECT schemaname,relname,n_live_tup,n_dead_tup,"
                    "last_analyze,last_autoanalyze,analyze_count,seq_scan,idx_scan "
                    "FROM pg_stat_user_tables ORDER BY relname")
        export_rows(db, out, "column-statistics", "SELECT * FROM pg_stats WHERE schemaname='public' "
                    "ORDER BY tablename,attname")
        export_rows(db, out, "storage", "SELECT c.relname,c.reltuples,c.relpages,"
                    "pg_relation_size(c.oid) AS relation_bytes,pg_total_relation_size(c.oid) AS total_bytes "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='public' AND c.relkind IN ('r','i') ORDER BY c.relname")
        (out / "commands" / db.system / "maintenance.sql").write_text("\n".join(maintenance), encoding="utf-8")
    else:
        version = export_rows(db, out, "version", "CALL dbms.components() YIELD name,versions,edition "
                              "RETURN name,versions,edition")
        assert version[0]["edition"] == "community" and version[0]["versions"] == ["5.26.5"]
        idx = export_rows(db, out, "indexes", "SHOW INDEXES YIELD * RETURN * ORDER BY name")
        assert [[r["name"], r["state"], r["properties"]] for r in idx] == receipt["indexes"]
        export_rows(db, out, "constraints", "SHOW CONSTRAINTS YIELD * RETURN * ORDER BY name")
        export_rows(db, out, "procedures", "SHOW PROCEDURES YIELD name,signature,description "
                    "WHERE name IN ['db.prepareForReplanning','db.stats.retrieve','db.info','dbms.listPools'] "
                    "RETURN name,signature,description ORDER BY name")
        audit(out, db.system, "await-indexes", "CALL db.awaitIndexes(600)",
              lambda: list(db.rows("CALL db.awaitIndexes(600)")))
        audit(out, db.system, "refresh-statistics", "CALL db.prepareForReplanning(600)",
              lambda: list(db.rows("CALL db.prepareForReplanning(600)")))
        export_rows(db, out, "graph-counts", "CALL db.stats.retrieve('GRAPH COUNTS')")
        export_rows(db, out, "settings", "SHOW SETTINGS YIELD name,value,defaultValue,isExplicitlySet "
                    "RETURN name,value,defaultValue,isExplicitlySet ORDER BY name")
        export_rows(db, out, "database-info", "CALL db.info()")
        (out / "commands" / db.system / "maintenance.cypher").write_text(
            "CALL db.awaitIndexes(600);\nCALL db.prepareForReplanning(600);\n", encoding="utf-8")
    save(out / "metadata" / db.system / "service.json", service)


def tree(plan, system, depth=0, path="0"):
    yield depth, path, plan
    for i, child in enumerate(plan.get("Plans" if system == "postgres" else "children", [])):
        yield from tree(child, system, depth + 1, f"{path}.{i}")


def render_plan(plan, system):
    if system == "neo4j" and plan.get("args", {}).get("string-representation"):
        return plan["args"]["string-representation"]
    lines = ["Rendered from the saved JSON from the SAME invocation; no extra execution.", ""]
    for depth, _, node in tree(plan, system):
        if system == "postgres":
            fields = [f"estimated rows={node.get('Plan Rows')}", f"actual rows={node.get('Actual Rows')}",
                      f"loops={node.get('Actual Loops')}", f"total ms={node.get('Actual Total Time')}"]
            for key in ("Index Name", "Index Cond", "Filter", "Join Filter", "Hash Cond", "CTE Name",
                        "Shared Hit Blocks", "Shared Read Blocks", "Temp Read Blocks", "Temp Written Blocks"):
                if key in node:
                    fields.append(f"{key}={node[key]}")
            label = node["Node Type"]
        else:
            args = node.get("args", {})
            fields = [f"estimated rows={args.get('EstimatedRows')}", f"actual rows={node.get('rows')}",
                      f"DB hits={node.get('dbHits')}", f"time ns={node.get('time')}",
                      f"cache hits={node.get('pageCacheHits')}", f"cache misses={node.get('pageCacheMisses')}"]
            if args.get("Details"):
                fields.append(args["Details"])
            label = node["operatorType"]
        lines.append("  " * depth + label + " | " + " | ".join(fields))
    return "\n".join(lines) + "\n"


def query_plans(db, out, cases, prepared):
    for cid, (statement, params) in prepared.items():
        log(db.system, cid, "EXPLAIN once")
        target = out / "plans" / db.system
        target.mkdir(parents=True, exist_ok=True)
        save(target / f"{cid}-parameters.json", params)
        for mode in ("explain", "profile"):
            if db.pg:
                prefix = ("EXPLAIN (VERBOSE, COSTS, SETTINGS, FORMAT JSON) " if mode == "explain" else
                          "EXPLAIN (ANALYZE, BUFFERS, WAL, SETTINGS, VERBOSE, SUMMARY, TIMING, FORMAT JSON) ")
                command = prefix + statement
                def run_pg():
                    return db.pg.execute(command, params).fetchone()[0]
                if mode == "profile":
                    log(db.system, cid, "EXPLAIN ANALYZE once")
                raw = audit(out, db.system, f"{cid}-{mode}", command, run_pg, params)
                save(target / f"{cid}-{mode}.json", raw)
                plan = raw[0]["Plan"]
                if mode == "profile":
                    report = dict(result_rows=plan["Actual Rows"] * plan["Actual Loops"],
                                  execution_ms=raw[0]["Execution Time"], planning_ms=raw[0]["Planning Time"])
            else:
                command = ("EXPLAIN " if mode == "explain" else "PROFILE ") + statement
                if mode == "profile":
                    log(db.system, cid, "PROFILE once")
                def run_neo():
                    result = db.session.run(Query(command, timeout=db.timeout / 1000), params)
                    if mode == "profile":
                        result_path = out / "profile-results" / db.system / f"{cid}.jsonl"
                        result_path.parent.mkdir(parents=True, exist_ok=True)
                        canonical_result = canonical(result, cases[cid]["query_id"], result_path)
                    else:
                        canonical_result = None
                    summary = result.consume()
                    return dict(plan=summary.profile if mode == "profile" else summary.plan,
                                result=canonical_result, result_available_after_ms=summary.result_available_after,
                                result_consumed_after_ms=summary.result_consumed_after,
                                notifications=summary.notifications, counters=vars(summary.counters))
                raw = audit(out, db.system, f"{cid}-{mode}", command, run_neo, params)
                save(target / f"{cid}-{mode}.json", raw)
                plan = raw["plan"]
                if mode == "profile":
                    report = dict(result_rows=raw["result"]["rows"], result_sha256=raw["result"]["sha256"],
                                  result_available_after_ms=raw["result_available_after_ms"],
                                  result_consumed_after_ms=raw["result_consumed_after_ms"])
            (target / f"{cid}-{mode}.txt").write_text(render_plan(plan, db.system), encoding="utf-8")
            if mode == "profile":
                timing = read_json(out / "commands" / db.system / f"{cid}-{mode}.json")
                report.update(dbms=db.system, query_id=cases[cid]["query_id"], case_id=cid,
                              wall_ms=timing["wall_ms"], command_count=1, status="ok")
                save(target / f"{cid}-summary.json", report)
                log(db.system, cid, "rows", report["result_rows"], "profile wall ms", round(report["wall_ms"], 3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="q123-community-analyze-profile-once")
    args = parser.parse_args()
    out = ROOT / "results" / identifier(args.output)
    out.mkdir(exist_ok=False)
    project = "aml-" + out.name
    os.environ.update(COMPOSE_PROJECT_NAME=project, EXPERIMENT_ID=out.name, DB_CPUS="0", DB_MEMORY="4g",
                      NEO4J_HEAP="1G", NEO4J_PAGECACHE="1G", PREPARED_DIR="./prepared",
                      COMPOSE_FILE=os.pathsep.join(map(str, (ROOT / "compose.yaml", FOLDER / "compose.diagnostics.yaml"))))
    receipt_path = ROOT / "results/q3-preplan-cpu"
    receipts = {s: read_json(receipt_path / f"source-import-{s}.json") for s in ("postgres", "neo4j")}
    manifest = receipts["postgres"]["manifest"]
    assert manifest == receipts["neo4j"]["manifest"]
    cases = load_cases(ROOT / "cases.json", manifest, out)
    snapshot = read_json(out / "experiment.json")
    snapshot["collection"] = dict(explain_per_case=1, profile_per_case=1, warmup=0, benchmark_repetitions=0,
                                  timeout_ms=900000, cpu_limit=None, memory_bytes=4 * 2**30,
                                  optimizer_hints=False, index_ddl=False,
                                  row_validation="Compare output counts; PostgreSQL EXPLAIN ANALYZE does not return result IDs",
                                  statistics="ANALYZE VERBOSE on PostgreSQL; db.prepareForReplanning on Neo4j")
    snapshot["host"] = json.loads(docker("info", "--format",
        '{"logical_cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"docker_version":"{{.ServerVersion}}"}'))
    assert snapshot["host"]["logical_cpus"] > 0 and snapshot["host"]["memory_bytes"] > 0, "Docker engine is not ready"
    save(out / "experiment.json", snapshot)
    shutil.copyfile(ROOT / "cases.json", out / "cases.json")
    shutil.copyfile(FOLDER / "compose.diagnostics.yaml", out / "compose.diagnostics.yaml")
    (out / "queries").mkdir()
    for name, expected in snapshot["queries"].items():
        path = ROOT / "queries" / name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
        assert not re.search(r"\bUSING\s+(INDEX|SCAN|JOIN)\b|/\*\+|\bCYPHER\s+runtime\b", path.read_text(encoding="utf-8"), re.I)
        shutil.copyfile(path, out / "queries" / name)
    try:
        for system in ("postgres", "neo4j"):
            log("Starting", system)
            service = start(system, receipts[system])
            with closing(Database(system, 900000)) as db:
                statistics(db, out, manifest, receipts[system], service)
                prepared = compile_cases(db, cases)
                query_plans(db, out, cases, prepared)
            compose("stop", system)
        save(out / "completion.json", dict(status="complete", cases=len(cases),
                  explain_commands=2 * len(cases), instrumented_executions=2 * len(cases),
                  warmup=0, benchmark_repetitions=0, completed_at=datetime.now().astimezone().isoformat()))
        log("Completed", out.name)
    except BaseException as exc:
        save(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        compose("down")


if __name__ == "__main__":
    main()
