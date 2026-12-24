"""Create the Q3 access paths without rewriting or materializing transactions."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from time import perf_counter

from db import Database, ROOT, save_json

NEO4J = "CREATE RANGE INDEX transfer_ts IF NOT EXISTS FOR ()-[r:TRANSFER]-() ON (r.ts)"
POSTGRES = (
    "CREATE INDEX IF NOT EXISTS transfers_src_ts ON transfers (src_key,ts) INCLUDE (dst_key,txn_id)",
    "CREATE INDEX IF NOT EXISTS transfers_cycle_start ON transfers (ts,src_key,dst_key) "
    "INCLUDE (txn_id) WHERE src_key < dst_key",
    "CREATE INDEX IF NOT EXISTS transfers_cycle_close ON transfers (src_key,dst_key,ts) INCLUDE (txn_id)",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres", action="store_true", help="Also restore PostgreSQL's Q3 indexes")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = {}
    with closing(Database("neo4j", 600_000)) as db:
        inventory = ("SHOW INDEXES YIELD name,state,type,entityType,labelsOrTypes,properties "
                     "RETURN * ORDER BY name")
        before = [r.data() for r in db.rows(inventory)]
        start = perf_counter()
        list(db.rows(NEO4J))
        list(db.rows("CALL db.awaitIndexes(600)"))
        elapsed = (perf_counter()-start)*1000
        after = [r.data() for r in db.rows(inventory)]
        if not any(r["type"] == "RANGE" and r["labelsOrTypes"] == ["TRANSFER"]
                   and r["properties"] == ["ts"] and r["state"] == "ONLINE" for r in after):
            raise RuntimeError("TRANSFER(ts) index is not online")
        report["neo4j"] = dict(ddl=[NEO4J], elapsed_ms=elapsed, before=before, after=after)
    if args.postgres:
        with closing(Database("postgres", 600_000)) as db:
            query = "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1"
            before = [list(r) for r in db.rows(query)]
            start = perf_counter()
            for ddl in POSTGRES:
                db.pg.execute(ddl)
            db.pg.execute("ANALYZE transfers")
            report["postgres"] = dict(ddl=list(POSTGRES) + ["ANALYZE transfers"],
                                      elapsed_ms=(perf_counter()-start)*1000,
                                      before=before, after=[list(r) for r in db.rows(query)])
    local_time = datetime.now(timezone(timedelta(hours=7)))
    out = args.out or ROOT / "results" / ("Q3-index-setup-" + local_time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=False)
    save_json(out / "setup.json", report)
    for system, entry in report.items():
        print(f"{system}: Q3 indexes ready; setup {entry['elapsed_ms']:.3f} ms")
    print(f"Saved: {out}")


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    main()
