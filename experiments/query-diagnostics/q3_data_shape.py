"""Independently reconstruct Q3 intermediate cardinalities from prepared CSV."""
from collections import Counter, defaultdict
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results/q3-cause-analysis"
OUT.mkdir(exist_ok=True)


def save(name, value):
    (OUT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    start = time.monotonic()
    low, high = "2022-09-01T00:00:00", "2022-09-02T00:00:00"
    outgoing, incoming = defaultdict(list), defaultdict(list)
    counts = Counter()
    by_hour = Counter()
    all_out, all_in = Counter(), Counter()
    path = ROOT / "prepared/transfers.csv"
    with path.open(encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream)
        header = next(rows)
        assert header[:4] == ["src_key", "dst_key", "txn_id", "ts"]
        for row in rows:
            a, b, ts = int(row[0]), int(row[1]), row[3]
            counts["all_transfers"] += 1
            all_out[a] += 1
            all_in[b] += 1
            if low <= ts < high:
                counts["window_transfers"] += 1
                by_hour[ts[:13]] += 1
                outgoing[a].append(b)
                if a != b:
                    incoming[b].append(a)
                if a == b:
                    counts["window_self_loops"] += 1
                elif a < b:
                    counts["canonical_first_edges"] += 1
    assert counts["all_transfers"] == 5078345
    counts["window_non_self_loops"] = counts["window_transfers"] - counts["window_self_loops"]
    contributions = sorted(((len(preds) * len(outgoing.get(c, [])), c, len(preds), len(outgoing.get(c, [])))
                            for c, preds in incoming.items()), reverse=True)
    counts["node_hash_join_rows"] = sum(n for n, _, _, _ in contributions)
    candidate_pairs = Counter()
    for c, preds in incoming.items():
        for a in outgoing.get(c, []):
            if a >= c:
                continue
            for b in preds:
                if a < b:
                    candidate_pairs[a, b] += 1
    counts["candidates_after_minimum_key_filter"] = sum(candidate_pairs.values())
    counts["distinct_closing_account_pairs"] = len(candidate_pairs)
    counts["repeated_closing_pair_candidates"] = sum(v - 1 for v in candidate_pairs.values())
    canonical_xy = 0
    for a, first_targets in outgoing.items():
        for b in first_targets:
            if a < b:
                canonical_xy += sum(c > a and c != b for c in outgoing.get(b, []))
    counts["postgres_xy_candidates"] = canonical_xy
    print("Intermediate cardinalities reconstructed", dict(counts), flush=True)
    closures = []
    with path.open(encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream)
        next(rows)
        for row in rows:
            a, b = int(row[0]), int(row[1])
            weight = candidate_pairs.get((a, b), 0)
            if weight:
                counts["closing_relationships_all_time_weighted"] += weight
                if low <= row[3] < high:
                    counts["closing_relationships_in_window_weighted"] += weight
                closures.append(dict(src_key=a, dst_key=b, txn_id=row[2], ts=row[3],
                                     candidate_multiplicity=weight, in_window=low <= row[3] < high))
    assert counts["window_transfers"] == 1114921
    assert counts["canonical_first_edges"] == 315080
    assert counts["node_hash_join_rows"] == 2268685
    assert counts["candidates_after_minimum_key_filter"] == 497513
    assert counts["postgres_xy_candidates"] == 470139
    assert counts["closing_relationships_all_time_weighted"] == 11
    assert counts["closing_relationships_in_window_weighted"] == 0
    counts.setdefault("closing_relationships_in_window_weighted", 0)
    top = [dict(acc_key=c, pair_contribution=n, incoming_non_loop_degree=indeg,
                outgoing_window_degree=outdeg, all_time_out_degree=all_out[c], all_time_in_degree=all_in[c])
           for n, c, indeg, outdeg in contributions[:30]]
    report = dict(source=str(path.relative_to(ROOT)), source_bytes=path.stat().st_size,
                  method="Two streaming CSV reads; no database queries, hints, indexes, or data modifications",
                  time_window=dict(t0=low, t1=high), counts=dict(counts), by_hour=dict(sorted(by_hour.items())),
                  top_join_contributors=top,
                  top_10_join_share=sum(r[0] for r in contributions[:10]) / counts["node_hash_join_rows"],
                  top_100_join_share=sum(r[0] for r in contributions[:100]) / counts["node_hash_join_rows"],
                  max_all_time_out_degree=max(all_out.values()), max_all_time_in_degree=max(all_in.values()),
                  closable_edges_all_time=closures, elapsed_seconds=time.monotonic() - start,
                  validation="All reconstructed cardinalities match the saved database profiles exactly")
    save("data-shape.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
