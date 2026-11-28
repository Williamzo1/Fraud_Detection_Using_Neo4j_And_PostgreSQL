"""Q3: Enterprise versus PostgreSQL, 4 GiB each, unrestricted container CPUs."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace

from neo4j import GraphDatabase

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
sys.path.insert(0, str(ROOT))
from db import Database, SYSTEMS, compose, identifier, read_json, reconcile, save_json, service_info
from runner import benchmark, compile_cases, load_cases, summarize, verify


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, encoding="utf-8").strip()


def log(*values):
    print(datetime.now().astimezone().isoformat(timespec="seconds"), *values, flush=True)


def copy_store(source, destination, image):
    if docker("ps", "--filter", f"volume={source}", "-q"):
        raise RuntimeError(f"Source volume is in use: {source}")
    if destination in docker("volume", "ls", "--format", "{{.Name}}").splitlines():
        raise FileExistsError(f"Destination volume already exists: {destination}")
    docker("volume", "inspect", source)
    docker("volume", "create", destination)
    log("Copying", source, "to", destination)
    docker("run", "--rm", "--network", "none", "--entrypoint", "bash",
           "--mount", f"type=volume,source={source},target=/source,readonly",
           "--mount", f"type=volume,source={destination},target=/destination",
           image, "-c", "set -e; test -z \"$(ls -A /destination)\"; cp -a /source/. /destination/")


def register_community_store(out):
    # https://neo4j.com/docs/upgrade-migration-guide/current/version-5/ce-to-ee/
    # A copied Community system graph has no Enterprise database allocation.
    cid = compose("ps", "-q", "neo4j", capture=True).strip()
    mounted = json.loads(docker("inspect", cid))[0]["Mounts"]
    expected = os.environ["BENCHMARK_VOLUME_PREFIX"] + "_neo_data"
    assert next(m["Name"] for m in mounted if m["Destination"] == "/data") == expected
    uri = "bolt://127.0.0.1:" + os.getenv("BOLT_PORT", "7687")
    with GraphDatabase.driver(uri, auth=("neo4j", os.environ["NEO4J_PASSWORD"])) as driver:
        with driver.session(database="system") as session:
            before = [r.data() for r in session.run("SHOW DATABASES")]
            database = next(r for r in before if r["name"] == "neo4j")
            assert database["statusMessage"] == "Database not currently allocated to any servers", database
            report = dict(before=before, servers=[r.data() for r in session.run("SHOW SERVERS")],
                          action=["DROP DATABASE neo4j", "CREATE DATABASE neo4j WAIT 30 SECONDS"],
                          scope="Only benchmark clone; original source volume untouched")
            save_json(out / "enterprise-registration.json", report)
            # An unallocated database has no hosted store to delete. The existing
            # store is adopted on CREATE, as in the official CE -> EE workflow.
            session.run("DROP DATABASE neo4j").consume()
            status = [r.data() for r in session.run("CREATE DATABASE neo4j WAIT 30 SECONDS")]
            assert all(r["success"] for r in status), status
            report["after"] = [r.data() for r in session.run("SHOW DATABASES")]
            save_json(out / "enterprise-registration.json", report)
            log("Registered existing Community store with Enterprise")


def start(system, out, timeout_ms):
    compose("up", "-d", system)
    deadline = time.monotonic() + 240
    while True:
        try:
            with closing(Database(system, timeout_ms)) as db:
                list(db.rows("SELECT 1" if db.pg else "RETURN 1"))
            break
        except Exception as exc:
            if system == "neo4j" and getattr(exc, "code", "") == "Neo.ClientError.Database.DatabaseNotFound":
                register_community_store(out)
                continue
            if time.monotonic() >= deadline:
                (out / f"startup-{system}.log").write_text(compose("logs", system, capture=True), encoding="utf-8")
                raise
            time.sleep(2)
    cid = compose("ps", "-q", system, capture=True).strip()
    inspected = json.loads(docker("inspect", cid))[0]
    limits = inspected["HostConfig"]
    assert limits["Memory"] == limits["MemorySwap"] == 4 * 2**30, limits
    assert all(limits[key] == 0 for key in ("NanoCpus", "CpuQuota", "CpuPeriod", "CpuShares")), limits
    assert not limits["CpusetCpus"], limits
    assert inspected["Config"]["Healthcheck"]["Test"] == ["NONE"]
    assert compose("ps", "--services", "--status", "running", capture=True).split() == [system]
    return dict(**service_info(system), image_tag=inspected["Config"]["Image"],
                memory_swap_bytes=limits["MemorySwap"], cpu_quota=limits["CpuQuota"],
                cpu_period=limits["CpuPeriod"], cpu_shares=limits["CpuShares"],
                cpuset_cpus=limits["CpusetCpus"], healthcheck="disabled")


def configuration(db, manifest, receipt, service):
    result = dict(service=service, counts=reconcile(db, manifest))
    if db.pg:
        result["version"] = list(db.rows("SELECT version()"))[0][0]
        result["indexes"] = [list(r) for r in db.rows(
            "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1")]
        result["settings"] = [list(r) for r in db.rows(
            "SELECT name,setting,unit,source FROM pg_settings WHERE name IN "
            "('shared_buffers','work_mem','effective_cache_size','max_worker_processes',"
            "'max_parallel_workers','max_parallel_workers_per_gather','jit','enable_hashjoin',"
            "'enable_mergejoin','enable_nestloop','enable_seqscan','enable_indexscan',"
            "'enable_indexonlyscan','enable_bitmapscan') ORDER BY name")]
    else:
        result["version"] = [r.data() for r in db.rows(
            "CALL dbms.components() YIELD name,versions,edition RETURN name,versions,edition")]
        assert result["version"][0]["edition"] == "enterprise", result["version"]
        assert result["version"][0]["versions"] == [os.getenv("NEO4J_BENCHMARK_VERSION", "5.26.34")], result["version"]
        result["indexes"] = [list(r) for r in db.rows(
            "SHOW INDEXES YIELD name,state,properties RETURN name,state,properties ORDER BY name")]
        result["settings"] = [r.data() for r in db.rows(
            "SHOW SETTINGS YIELD name,value,isExplicitlySet WHERE name STARTS WITH 'server.memory.' "
            "OR name CONTAINS 'runtime' RETURN name,value,isExplicitlySet ORDER BY name")]
    assert result["indexes"] == receipt["indexes"], "Index inventory differs from the original import"
    return result


def explain(db, prepared, out):
    for cid, (statement, params) in prepared.items():
        if db.pg:
            plan = db.pg.execute("EXPLAIN (FORMAT JSON) " + statement, params).fetchone()[0]
        else:
            result = db.session.run("EXPLAIN " + statement, params)
            plan = result.consume().plan
        save_json(out / "plans" / db.system / f"{cid}.json", plan)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="q3-enterprise-5-26-34-1day-4g-unlimited-cpu")
    parser.add_argument("--reuse-stores", help="Reuse inactive benchmark clone volumes from this prefix")
    options = parser.parse_args()
    name = identifier(options.output)
    out = ROOT / "results" / name
    out.mkdir(exist_ok=False)
    project = "aml-" + name
    volume_prefix = identifier(options.reuse_stores) if options.reuse_stores else project
    if options.reuse_stores and not volume_prefix.startswith("aml-q3-enterprise-"):
        raise ValueError("Only isolated Q3 Enterprise clone volumes may be reused")
    os.environ.update(COMPOSE_PROJECT_NAME=project, EXPERIMENT_ID=name,
                      BENCHMARK_VOLUME_PREFIX=volume_prefix, PREPARED_DIR="./prepared",
                      COMPOSE_FILE=os.pathsep.join(map(str, (ROOT / "compose.yaml", FOLDER / "compose.benchmark.yaml"))),
                      DB_CPUS="0", DB_MEMORY="4g", NEO4J_HEAP="1G", NEO4J_PAGECACHE="1G")
    args = SimpleNamespace(warmup=2, repetitions=5, timeout_ms=900000, seed=42)
    receipt_folder = ROOT / "results/q3-preplan-cpu"
    receipts = {s: read_json(receipt_folder / f"source-import-{s}.json") for s in SYSTEMS}
    for system in SYSTEMS:
        save_json(out / f"source-import-{system}.json", receipts[system])
    manifest = receipts["postgres"]["manifest"]
    assert manifest == receipts["neo4j"]["manifest"]
    cases = load_cases(ROOT / "cases-q3-1day.json", manifest, out)
    snapshot = read_json(out / "experiment.json")
    snapshot["benchmark"] = dict(**vars(args), memory_bytes=4 * 2**30, cpu_limit=None,
                                 query_hints=False, schema_indexes="unchanged from source import",
                                 verification="Separate runs before the two benchmark warmups",
                                 timing="Client wall time through complete result consumption",
                                 plan_collection="EXPLAIN only, after measured runs")
    snapshot["host"] = json.loads(docker("info", "--format",
        '{"logical_cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"docker_version":"{{.ServerVersion}}"}'))
    save_json(out / "experiment.json", snapshot)
    for ext in ("sql", "cypher"):
        path = ROOT / "queries" / f"Q3.{ext}"
        stmt = path.read_text(encoding="utf-8")
        assert not re.search(r"\bUSING\s+(INDEX|SCAN|JOIN)\b|/\*\+|\bCYPHER\s+runtime\b", stmt, re.I)
        assert not re.search(r"\b(CREATE\s+INDEX|SET\s+enable_)\b", stmt, re.I)
        (out / "queries").mkdir(exist_ok=True)
        shutil.copyfile(path, out / "queries" / path.name)
    shutil.copyfile(FOLDER / "compose.benchmark.yaml", out / "compose.benchmark.yaml")
    info = {}
    for system in SYSTEMS:
        image = "postgres:16.8" if system == "postgres" else "neo4j:5.26.5-community"
        destination = volume_prefix + ("_pg_data" if system == "postgres" else "_neo_data")
        if options.reuse_stores:
            assert destination != receipts[system]["service"]["volume"]
            docker("volume", "inspect", destination)
            if docker("ps", "--filter", f"volume={destination}", "-q"):
                raise RuntimeError(f"Benchmark clone volume is already in use: {destination}")
            log("Reusing benchmark clone", destination)
        else:
            copy_store(receipts[system]["service"]["volume"], destination, image)
    try:
        for phase in ("verify", "benchmark"):
            for system in SYSTEMS:
                log(phase, system, "starting")
                service = start(system, out, args.timeout_ms)
                with closing(Database(system, args.timeout_ms)) as db:
                    if phase == "verify":
                        info[system] = configuration(db, manifest, receipts[system], service)
                        save_json(out / "configuration.json", info)
                    else:
                        assert info[system]["service"] == service
                    prepared = compile_cases(db, cases)
                    for cid, (stmt, _) in prepared.items():
                        ext = "sql" if db.pg else "cypher"
                        assert stmt == (out / "queries" / f"Q3.{ext}").read_text(encoding="utf-8")
                        assert hashlib.sha256((ROOT / "queries" / f"Q3.{ext}").read_bytes()).hexdigest() == snapshot["queries"][f"Q3.{ext}"]
                    if phase == "verify":
                        verify(db, prepared, cases, out)
                        for cid in cases:
                            log("Verified", system, cid, read_json(out / "verify" / f"{cid}.json")[system])
                    else:
                        benchmark(db, prepared, cases, out, args)
                        with (out / "runs.csv").open(newline="", encoding="utf-8") as stream:
                            rows = [r for r in csv.DictReader(stream) if r["dbms"] == system]
                        assert [r["phase"] for r in rows] == ["warmup"] * 2 + ["measure"] * 5
                        assert all(r["status"] == "ok" for r in rows), rows
                        for row in rows:
                            expected = read_json(out / "verify" / f'{row["case_id"]}.json')[system]["rows"]
                            assert int(row["row_count"]) == expected
                        log(system, "p50_ms", statistics.median(float(r["latency_ms"]) for r in rows if r["phase"] == "measure"))
                        with closing(Database(system, args.timeout_ms)) as plan_db:
                            explain(plan_db, prepared, out)
                compose("stop", system)
        summarize(out)
        with (out / "summary.csv").open(newline="", encoding="utf-8") as stream:
            summary = list(csv.DictReader(stream))
        with (out / "comparison.csv").open("w", newline="", encoding="utf-8") as stream:
            fields = ["edition", "cpu_limit", "host_logical_cpus", "memory_gib", *summary[0]]
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for row in summary:
                writer.writerow(dict(edition="enterprise" if row["dbms"] == "neo4j" else "postgresql",
                    cpu_limit="unlimited", host_logical_cpus=snapshot["host"]["logical_cpus"], memory_gib=4, **row))
        save_json(out / "completion.json", dict(status="complete", completed_at=datetime.now().astimezone().isoformat(),
                  measured_per_dbms=5, warmup_per_dbms=2, verification="match"))
        log("Completed", out)
    except BaseException as exc:
        save_json(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        compose("down")


if __name__ == "__main__":
    main()
