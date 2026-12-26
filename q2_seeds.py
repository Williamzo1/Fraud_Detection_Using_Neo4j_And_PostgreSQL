"""Q2 với nhiều seed: tạo 36 ca thử nghiệm và tổng hợp kết quả theo nhóm bậc.

  python q2_seeds.py generate   # prepared/*.csv -> cases-q2-seeds.json
  python q2_seeds.py report     # results/<EXPERIMENT_ID>/ -> q2_seeds_*.csv

Bậc của một tài khoản là số tài khoản đích khác nhau trong cửa sổ, không tính tự chuyển.
"""
import argparse
import csv
import json
import os
import random
from collections import defaultdict
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases-q2-seeds.json"
T0, T1 = "2022-09-01T00:00:00", "2022-09-03T00:00:00"
KS = (3, 12)
RANDOM_SEED = 42
PER_GROUP, HUBS = 5, 3
ORIGINAL = ("70", "100428660")
GROUPS = ("low", "mid", "high", "hub")


def load_graph(path):
    targets, sent = defaultdict(set), defaultdict(int)
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        if header[:4] != ["src_key", "dst_key", "txn_id", "ts"]:
            raise ValueError(f"Unexpected columns in {path}")
        for row in reader:
            src, dst = int(row[0]), int(row[1])
            sent[src] += 1
            if src != dst and T0 <= row[3] < T1:
                targets[src].add(dst)
    return dict(targets), sent


def reachable(targets, seed):
    """Số tài khoản khác seed đến được sau tối đa k bước, tính độc lập với hai DBMS."""
    seen, frontier, counts = {seed}, {seed}, {}
    for depth in range(1, max(KS) + 1):
        frontier = set().union(*(targets.get(a, ()) for a in frontier)) - seen
        seen |= frontier
        if depth in KS:
            counts[depth] = len(seen) - 1
    return counts


def select(degree):
    ranked = sorted(degree, key=lambda a: (-degree[a], a))
    hubs = ranked[:HUBS]
    values = sorted(degree.values())
    p99 = values[int(len(values) * .99)]
    pools = dict(low=lambda d: d == 1, mid=lambda d: 2 <= d <= 4, high=lambda d: d >= p99)
    rng = random.Random(RANDOM_SEED)
    chosen = {}
    for group, accept in pools.items():
        pool = sorted(a for a, d in degree.items() if accept(d) and a not in hubs)
        chosen[group] = sorted(rng.sample(pool, PER_GROUP), key=lambda a: (degree[a], a))
    chosen["hub"] = hubs
    return chosen, p99


def generate(source):
    targets, sent = load_graph(source / "transfers.csv")
    degree = {a: len(t) for a, t in targets.items()}
    chosen, p99 = select(degree)
    wanted = {a for group in chosen.values() for a in group}
    with (source / "accounts.csv").open(encoding="utf-8", newline="") as f:
        names = {int(r["acc_key"]): (r["bank_id"], r["account_id"])
                 for r in csv.DictReader(f) if int(r["acc_key"]) in wanted}
    seeds, cases = [], []
    for group in GROUPS:
        for i, account in enumerate(chosen[group], 1):
            seed_id, counts = f"{group}{i}", reachable(targets, account)
            seeds.append(dict(seed_id=seed_id, group=group, acc_key=account, bank_id=names[account][0],
                              account_id=names[account][1], original=names[account] == ORIGINAL,
                              degree_48h=degree[account], transfers_total=sent[account],
                              expected_rows={str(k): counts[k] for k in KS}))
            cases += [dict(case_id=f"q2-{seed_id}-48h-k{k}", query_id="Q2", t0=T0, t1=T1,
                           seed=list(names[account]), k=k) for k in KS]
    if not any(s["original"] for s in seeds):
        raise ValueError("The original seed should be among the hubs")
    config = dict(max_k=max(KS), selection=dict(random_seed=RANDOM_SEED, high_min_degree=p99), seeds=seeds, cases=cases)
    CASES.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(cases)} cases -> {CASES.name}")


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def report(out):
    config = json.loads(CASES.read_text(encoding="utf-8"))
    with (out / "summary.csv").open(encoding="utf-8", newline="") as f:
        summary = {(r["case_id"], r["dbms"]): r for r in csv.DictReader(f)}
    rows = []
    for s in config["seeds"]:
        for k in KS:
            cid = f"q2-{s['seed_id']}-48h-k{k}"
            state = json.loads((out / "verify" / f"{cid}.json").read_text(encoding="utf-8"))
            found = {state[d]["rows"] for d in ("postgres", "neo4j")}
            if state["status"] != "match" or found != {s["expected_rows"][str(k)]}:
                raise ValueError(f"{cid}: databases or CSV disagree: {found}, {s['expected_rows'][str(k)]}")
            row = dict(case_id=cid, group=s["group"], bank_id=s["bank_id"], account_id=s["account_id"],
                       original=s["original"], degree_48h=s["degree_48h"], k=k, rows=found.pop())
            for dbms in ("postgres", "neo4j"):
                r = summary[cid, dbms]
                row.update({f"{dbms}_{m}": round(float(r[m]), 3) if r[m] else None
                            for m in ("p50_ms", "p95_ms", "iqr_ms")})
                row[f"{dbms}_completed"] = f"{r['completed']}/{r['measured']}"
            ratio = summary[cid, "neo4j"]["p50_postgres_over_neo4j"]
            row["p50_pg_over_neo4j"] = round(float(ratio), 3) if ratio else None
            rows.append(row)
    write_csv(out / "q2_seeds_by_seed.csv", rows)
    groups = []
    for group in GROUPS:
        for k in KS:
            part = [r for r in rows if r["group"] == group and r["k"] == k]
            record = dict(group=group, k=k, seeds=len(part))
            for name in ("rows", "postgres_p50_ms", "neo4j_p50_ms", "p50_pg_over_neo4j"):
                values = [r[name] for r in part if r[name] is not None]
                record.update({f"{name}_median": median(values) if values else None,
                               f"{name}_min": min(values, default=None), f"{name}_max": max(values, default=None)})
            groups.append(record)
    write_csv(out / "q2_seeds_by_group.csv", groups)
    print(f"-> {out / 'q2_seeds_by_seed.csv'}\n-> {out / 'q2_seeds_by_group.csv'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("generate", "report"))
    command = parser.parse_args().command
    if command == "generate":
        generate(ROOT / os.getenv("PREPARED_DIR", "prepared"))
    else:
        report(ROOT / "results" / os.environ["EXPERIMENT_ID"])
