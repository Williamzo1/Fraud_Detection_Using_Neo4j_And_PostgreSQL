"""Summarize saved plans without contacting either database or rerunning commands."""
import csv
import json
from pathlib import Path
import sys
import re
from psycopg.sql import Literal

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
sys.path.insert(0, str(FOLDER))
from run import render_plan, save, tree


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_csv(path, records):
    fields = list(dict.fromkeys(k for r in records for k in r))
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)


def total_optional(nodes, field):
    values = [n[field] for _, _, n in nodes if isinstance(n.get(field), (int, float))]
    return sum(values) if values else None


def main():
    out = Path(sys.argv[1]).resolve()
    snapshot = read(out / "experiment.json")
    cases = snapshot["config"]["cases"]
    metrics, operators, comparison, text = [], [], [], []
    text.extend([
        "NEO4J COMMUNITY / POSTGRESQL - SINGLE-INVOCATION DIAGNOSTICS",
        "RAM: 4 GiB per database; CPU quota: none; services ran sequentially.",
        "Neo4j: 5.26.5 Community. PostgreSQL: 16.8.",
        "For each case and DBMS: one EXPLAIN plus one instrumented execution.",
        "No benchmark, warmup, repetitions, index DDL, runtime hints or join hints.",
        "PostgreSQL timing: native EXPLAIN ANALYZE Execution Time, plus Planning Time.",
        "Neo4j timing: driver result_available_after and result_consumed_after (server-reported milliseconds).",
        "Client wall times include result export/canonicalization for Neo4j; do not treat them as benchmark latencies.",
        "PostgreSQL buffers are inclusive at parent nodes: summary uses the root only.",
        "Neo4j DB hits are operator database accesses, not the same unit as PostgreSQL buffers.",
        "Only output row counts are compared: PostgreSQL EXPLAIN ANALYZE discards result IDs.",
        "Missing memory or operator timing metrics remain blank; no total is inferred.",
        "Neo4j page-cache counters are the reported values (all zero in these plans); they do not prove that no physical I/O occurred.",
        "", "Statistics maintenance:",
        "  PostgreSQL: ANALYZE VERBOSE public.accounts; ANALYZE VERBOSE public.transfers;",
        "  PostgreSQL: SET track_io_timing = on (collection session only).",
        "  Neo4j: CALL db.awaitIndexes(600); CALL db.prepareForReplanning(600);",
        "", "FULL PER-CASE PLANS AND COUNTERS", "",
    ])
    for case in cases:
        cid, q = case["case_id"], case["query_id"]
        pair = {}
        for system in ("postgres", "neo4j"):
            base = out / "plans" / system
            for mode in ("explain", "profile"):
                audit = read(out / "commands" / system / f"{cid}-{mode}.json")
                params = audit["parameters"]
                stmt = audit["statement"]
                if system == "postgres":
                    rendered = re.sub(r"%\((\w+)\)s", lambda m: Literal(params[m[1]]).as_string(), stmt)
                    extension = "sql"
                else:
                    rendered = "\n".join(f":param {k} => {json.dumps(v, ensure_ascii=False)}" for k, v in params.items()) + "\n" + stmt
                    extension = "cypher"
                (out / "commands" / system / f"{cid}-{mode}.{extension}").write_text(rendered.rstrip() + ";\n", encoding="utf-8")
                raw_plan = read(base / f"{cid}-{mode}.json")
                p = raw_plan[0]["Plan"] if system == "postgres" else raw_plan["plan"]
                (base / f"{cid}-{mode}.txt").write_text(render_plan(p, system), encoding="utf-8")
            brief = read(base / f"{cid}-summary.json")
            raw = read(base / f"{cid}-profile.json")
            plan = raw[0]["Plan"] if system == "postgres" else raw["plan"]
            nodes = list(tree(plan, system))
            record = dict(dbms=system, query_id=q, case_id=cid, result_rows=brief["result_rows"],
                          profile_wall_ms=brief["wall_ms"], execution_ms=brief.get("execution_ms"),
                          planning_ms=brief.get("planning_ms"),
                          result_available_after_ms=brief.get("result_available_after_ms"),
                          result_consumed_after_ms=brief.get("result_consumed_after_ms"),
                          db_hits=total_optional(nodes, "dbHits") if system == "neo4j" else None,
                          page_cache_hits=total_optional(nodes, "pageCacheHits") if system == "neo4j" else None,
                          page_cache_misses=total_optional(nodes, "pageCacheMisses") if system == "neo4j" else None,
                          shared_hit_blocks=plan.get("Shared Hit Blocks") if system == "postgres" else None,
                          shared_read_blocks=plan.get("Shared Read Blocks") if system == "postgres" else None,
                          temp_read_blocks=plan.get("Temp Read Blocks") if system == "postgres" else None,
                          temp_written_blocks=plan.get("Temp Written Blocks") if system == "postgres" else None,
                          io_read_time_ms=plan.get("I/O Read Time") if system == "postgres" else None,
                          io_write_time_ms=plan.get("I/O Write Time") if system == "postgres" else None,
                          workers_planned=max((n.get("Workers Planned", 0) for _, _, n in nodes), default=0) if system == "postgres" else None,
                          workers_launched=max((n.get("Workers Launched", 0) for _, _, n in nodes), default=0) if system == "postgres" else None,
                          runtime=plan.get("args", {}).get("runtime") if system == "neo4j" else None,
                          global_memory_bytes=plan.get("args", {}).get("GlobalMemory") if system == "neo4j" else None,
                          operator_count=len(nodes), status=brief["status"], profile_invocations=1)
            metrics.append(record)
            pair[system] = record
            text.extend([f"{system.upper()} / {q} / {cid}", "Case: " + json.dumps(case, ensure_ascii=False),
                         "Metrics: " + json.dumps(record, ensure_ascii=False), render_plan(plan, system)])
            for depth, path, node in nodes:
                args = node.get("args", {})
                operators.append(dict(dbms=system, query_id=q, case_id=cid, path=path, depth=depth,
                    operator=node.get("Node Type", node.get("operatorType")),
                    relation=node.get("Relation Name"), index=node.get("Index Name"),
                    estimated_rows=node.get("Plan Rows", args.get("EstimatedRows")),
                    actual_rows=node.get("Actual Rows", node.get("rows")), actual_loops=node.get("Actual Loops"),
                    actual_total_time_ms=node.get("Actual Total Time"), operator_time_ns=node.get("time"),
                    db_hits=node.get("dbHits"), page_cache_hits=node.get("pageCacheHits"),
                    page_cache_misses=node.get("pageCacheMisses"), shared_hit_blocks=node.get("Shared Hit Blocks"),
                    shared_read_blocks=node.get("Shared Read Blocks"), temp_read_blocks=node.get("Temp Read Blocks"),
                    temp_written_blocks=node.get("Temp Written Blocks"), peak_memory_kib=node.get("Peak Memory Usage"),
                    memory_bytes=args.get("Memory"), rows_removed_by_filter=node.get("Rows Removed by Filter"),
                    rows_removed_by_join_filter=node.get("Rows Removed by Join Filter"),
                    details=args.get("Details"), index_condition=node.get("Index Cond"), filter=node.get("Filter"),
                    join_filter=node.get("Join Filter"), hash_condition=node.get("Hash Cond"),
                    raw_operator_json=json.dumps(node, ensure_ascii=False)))
        pg, neo = pair["postgres"], pair["neo4j"]
        comparison.append(dict(query_id=q, case_id=cid, k=case.get("k"), t0=case["t0"], t1=case["t1"],
            postgres_rows=pg["result_rows"], neo4j_rows=neo["result_rows"],
            row_count_match=pg["result_rows"] == neo["result_rows"],
            postgres_execution_ms=pg["execution_ms"], postgres_planning_ms=pg["planning_ms"],
            postgres_shared_hit_blocks=pg["shared_hit_blocks"], postgres_shared_read_blocks=pg["shared_read_blocks"],
            postgres_temp_read_blocks=pg["temp_read_blocks"], postgres_temp_written_blocks=pg["temp_written_blocks"],
            neo4j_result_available_after_ms=neo["result_available_after_ms"],
            neo4j_result_consumed_after_ms=neo["result_consumed_after_ms"], neo4j_db_hits=neo["db_hits"],
            neo4j_page_cache_hits=neo["page_cache_hits"], neo4j_page_cache_misses=neo["page_cache_misses"],
            neo4j_global_memory_bytes=neo["global_memory_bytes"]))
    audits = [read(p) for p in (out / "commands").glob("*/*.json")]
    assert all(a["status"] == "ok" and a["attempts"] == 1 for a in audits)
    for system in ("postgres", "neo4j"):
        assert sum(a["dbms"] == system and a["name"].endswith("-explain") for a in audits) == len(cases)
        assert sum(a["dbms"] == system and a["name"].endswith("-profile") for a in audits) == len(cases)
    write_csv(out / "profile-summary.csv", metrics)
    write_csv(out / "comparison.csv", comparison)
    write_csv(out / "operators.csv", operators)
    (out / "results.txt").write_text("\n".join(text), encoding="utf-8")
    save(out / "validation.json", dict(status="passed", case_count=len(cases), command_count=len(audits),
        all_commands_attempted_once=True, all_row_counts_match=all(r["row_count_match"] for r in comparison),
        result_id_verification="Not performed: SQL EXPLAIN ANALYZE does not return IDs", warmup=0, repetitions=0))
    print(json.dumps(comparison, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
