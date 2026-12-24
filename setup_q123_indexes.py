"""Install query-specific indexes for Q1/Q2/Q3 on the existing databases."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from time import perf_counter

from db import Database, ROOT, save_json
from setup_q3_indexes import POSTGRES as Q3_POSTGRES

POSTGRES = Q3_POSTGRES + (
    "CREATE INDEX IF NOT EXISTS transfers_currency_ts_amt ON transfers "
    "(currency,ts,amount_paid) INCLUDE (txn_id)",
    "CREATE INDEX IF NOT EXISTS transfers_reach_src_ts ON transfers (src_key,ts) "
    "INCLUDE (dst_key) WHERE src_key <> dst_key",
    "CREATE INDEX IF NOT EXISTS transfers_cycle_second ON transfers (src_key,ts) "
    "INCLUDE (dst_key,txn_id) WHERE src_key <> dst_key",
)
NEO4J = (
    "CREATE CONSTRAINT account_key IF NOT EXISTS FOR (a:Account) REQUIRE a.acc_key IS UNIQUE",
    "CREATE INDEX account_identity IF NOT EXISTS FOR (a:Account) ON (a.bank_id,a.account_id)",
    "CREATE RANGE INDEX transfer_currency_ts_amount IF NOT EXISTS FOR ()-[r:TRANSFER]-() "
    "ON (r.currency,r.ts,r.amount_paid)",
    "CREATE RANGE INDEX transfer_ts IF NOT EXISTS FOR ()-[r:TRANSFER]-() ON (r.ts)",
)


def inventory(db):
    if db.pg is not None:
        return dict(
            version=list(db.rows("SHOW server_version"))[0][0],
            counts=list(db.rows("SELECT (SELECT count(*) FROM accounts), (SELECT count(*) FROM transfers)"))[0],
            indexes=[list(r) for r in db.rows(
                "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1")],
            settings=[list(r) for r in db.rows(
                "SELECT name,setting,unit FROM pg_settings WHERE name IN "
                "('shared_buffers','work_mem','max_parallel_workers_per_gather','jit') ORDER BY 1")])
    return dict(
        counts=[list(db.rows("MATCH (a:Account) RETURN count(a)"))[0][0],
                list(db.rows("MATCH ()-[r:TRANSFER]->() RETURN count(r)"))[0][0]],
        version=[r.data() for r in db.rows(
            "CALL dbms.components() YIELD versions,edition RETURN versions,edition")],
        indexes=[r.data() for r in db.rows(
            "SHOW INDEXES YIELD name,state,type,labelsOrTypes,properties RETURN * ORDER BY name")],
        settings=[r.data() for r in db.rows(
            "SHOW SETTINGS YIELD name,value WHERE name STARTS WITH 'server.memory.' RETURN name,value")])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    stamp = datetime.now(timezone(timedelta(hours=7))).strftime("%Y%m%d-%H%M%S")
    out = args.out or ROOT / "results" / ("Q123-index-setup-" + stamp)
    out.mkdir(parents=True, exist_ok=False)
    report = {}
    for system, statements in (("postgres", POSTGRES), ("neo4j", NEO4J)):
        print(f"Preparing {system} indexes", flush=True)
        with closing(Database(system, 600_000)) as db:
            before = inventory(db)
            phases = []
            for statement in statements:
                start = perf_counter()
                if db.pg is not None:
                    db.pg.execute(statement)
                else:
                    list(db.rows(statement))
                phases.append(dict(statement=statement, elapsed_ms=(perf_counter()-start)*1000))
            maintenance = ("VACUUM (ANALYZE, PARALLEL 0) transfers" if system == "postgres"
                           else "CALL db.awaitIndexes(600)")
            start = perf_counter()
            if db.pg is not None:
                db.pg.execute(maintenance)
            else:
                list(db.rows(maintenance))
            phases.append(dict(statement=maintenance, elapsed_ms=(perf_counter()-start)*1000))
            after = inventory(db)
            if before["counts"] != after["counts"]:
                raise RuntimeError("Data counts changed while preparing indexes")
            report[system] = dict(before=before, after=after, phases=phases)
            save_json(out / "setup.json", report)
            print(f"{system}: {len(after['indexes'])} indexes; {after['counts']} records", flush=True)
    print(f"Setup saved: {out}", flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    main()
