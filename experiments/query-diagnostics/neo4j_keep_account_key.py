"""Delete Neo4j indexes except account_key, preserving its constraint and all graph data."""
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sys

FOLDER = Path(__file__).resolve().parent
ROOT = FOLDER.parents[1]
sys.path.insert(0, str(FOLDER))
sys.path.insert(0, str(ROOT))
from run import audit, docker, log, save, start
from db import Database, compose, read_json

INDEX_QUERY = "SHOW INDEXES YIELD * RETURN * ORDER BY name"
CONSTRAINT_QUERY = "SHOW CONSTRAINTS YIELD * RETURN * ORDER BY name"
DATA_QUERY = """MATCH (n)
RETURN 'nodes' AS kind, count(n) AS count,
       sum(size(keys(n))) AS property_entries, sum(size(labels(n))) AS label_entries
UNION ALL
MATCH ()-[r]->()
RETURN 'transactions' AS kind, count(r) AS count,
       sum(size(keys(r))) AS property_entries, 0 AS label_entries"""


def rows(db, query):
    return [r.data() for r in db.rows(query)]


def main():
    host = json.loads(docker("info", "--format", '{"logical_cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}}}'))
    assert host["logical_cpus"] > 0
    out = ROOT / "results/neo4j-only-account-key-index"
    out.mkdir(exist_ok=False)
    os.environ.update(COMPOSE_PROJECT_NAME="aml-neo4j-only-account-key-index", DB_CPUS="0", DB_MEMORY="4g",
                      NEO4J_HEAP="1G", NEO4J_PAGECACHE="1G", PREPARED_DIR="./prepared",
                      COMPOSE_FILE=os.pathsep.join(map(str, (ROOT / "compose.yaml", FOLDER / "compose.diagnostics.yaml"))))
    receipt = read_json(ROOT / "results/q3-preplan-cpu/source-import-neo4j.json")
    try:
        service = start("neo4j", receipt)
        save(out / "service.json", dict(service=service, host=host))
        with closing(Database("neo4j", 900000)) as db:
            before = rows(db, INDEX_QUERY)
            constraints_before = rows(db, CONSTRAINT_QUERY)
            save(out / "indexes-before.json", before)
            save(out / "constraints-before.json", constraints_before)
            kept, = [i for i in before if i["name"] == "account_key"]
            assert kept["owningConstraint"] == "account_key"
            assert kept["properties"] == ["acc_key"] and kept["labelsOrTypes"] == ["Account"]
            extra = [i for i in before if i["name"] != "account_key"]
            assert all(i["owningConstraint"] is None for i in extra), "An unexpected index owns another constraint"
            log("Checking graph counts and property-entry counts before deletion")
            data_before = rows(db, DATA_QUERY)
            save(out / "data-before.json", data_before)
            assert {r["kind"]: r["count"] for r in data_before} == dict(nodes=518581, transactions=5078345)
            commands = ["DROP INDEX `" + i["name"].replace("`", "``") + "`" for i in extra]
            (out / "executed-schema-change.cypher").write_text(";\n".join(commands) + ";\n", encoding="utf-8")
            (out / "recreate-removed-indexes.cypher").write_text(
                ";\n".join(i["createStatement"] for i in extra) + ";\n", encoding="utf-8")
            if commands:
                def drop_all():
                    with db.session.begin_transaction(timeout=600) as tx:
                        for command in commands:
                            tx.run(command).consume()
                        tx.commit()
                audit(out, "neo4j", "drop-indexes-except-account-key", ";\n".join(commands), drop_all)
                log("Committed deletion of", len(extra), "indexes; account_key retained")
            after = rows(db, INDEX_QUERY)
            constraints_after = rows(db, CONSTRAINT_QUERY)
            save(out / "indexes-after.json", after)
            save(out / "constraints-after.json", constraints_after)
            assert len(after) == 1 and after[0]["name"] == "account_key" and after[0]["state"] == "ONLINE"
            for key in ("id", "name", "type", "entityType", "labelsOrTypes", "properties", "owningConstraint"):
                assert after[0][key] == kept[key]
            assert constraints_after == constraints_before
            log("Checking graph counts and property-entry counts after deletion")
            data_after = rows(db, DATA_QUERY)
            save(out / "data-after.json", data_after)
            assert data_after == data_before
            save(out / "validation.json", dict(status="passed", remaining_indexes=["account_key"],
                account_key_constraint_unchanged=True, node_and_transaction_counts_unchanged=True,
                property_entry_counts_unchanged=True, label_entry_counts_unchanged=True,
                data_mutation_statements_executed=False, schema_change_committed=True,
                graph_counts=data_after))
            save(out / "completion.json", dict(status="complete", removed_indexes=[i["name"] for i in extra],
                kept_indexes=["account_key"], kept_constraint="account_key", database="neo4j",
                volume=service["volume"], data_preserved=True,
                completed_at=datetime.now().astimezone().isoformat()))
            log("Completed", out.name)
    except BaseException as exc:
        save(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        compose("down")


if __name__ == "__main__":
    main()
