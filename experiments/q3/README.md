# Q3 experiments

These are independent candidates. The production query `queries/Q3.cypher`,
runner, schema, and existing benchmark files are unchanged.
Keeping candidates outside `queries/` also preserves the old experiment's query-file signature.

Run inside WSL from `/root/IMB_AML` with the existing Neo4j container running:

```bash
source .venv/bin/activate
python experiments/q3/compare.py indexed_start --explain
python experiments/q3/compare.py indexed_start --case cycles-4d
python experiments/q3/compare.py indexed_start --case cycles-2d
```

Use `--profile` for actual operator metrics. EXPLAIN does not execute Q3.
The default case source is the frozen `results/hi-small-cases-04/experiment.json`.
Each actual run compares the complete result multiset against that experiment's
verified JSONL, including duplicate multiplicity, and saves a timestamped report
under `results/diagnostics/`. The JSONL hash is checked before use.
Actual runs refuse to start alongside a local `runner.py benchmark` process.

Candidates:

- `indexed_start.cypher`: the original pattern with a time-index hint on x.
- `indexed_distinct.cypher`: also makes all distinct-account conditions explicit.
- `account_cycles.cypher`: discovers account triangles before recovering transactions.
- `group_parallel.cypher`: groups first-edge transactions and searches per account pair.
- `minimum_anchor.cypher`: groups outgoing transactions at the minimum account.

Observed on `cycles-4d`: the unchanged baseline took 96.948 seconds in an ordinary
execution; `indexed_start` took 77.386 and 76.444 seconds in two ordinary executions,
with identical result multisets (132 rows). This is an exploratory comparison,
not the runner's full 30-repetition benchmark. The other profiled rewrites did not
show a comparable improvement. See `results/diagnostics/q3-optimization.md` for evidence.

The promising change is just `USING INDEX x:TRANSFER(ts)` after MATCH.
On the observed plan, this changes the indexed branches and the closing edge;
it is not a guarantee for other time windows or datasets.
See [Neo4j's index-hint documentation](https://neo4j.com/docs/cypher-manual/5/indexes/performance-indexes/index-hints/).

Hints can change plans without improving them. Keep the measured results and
case window in view; do not assume a candidate is faster because it is longer or
has fewer DB hits. Profiling time is not ordinary execution time.

Semantic checks, using independent temporary labels/types and rollback-only transactions:

```bash
python experiments/q3/test_semantics.py
```

The tests compare all candidates to brute-force enumeration on 30 random
multigraphs, an empty graph, and a graph containing parallel transfers, both
cycle orientations, self-loops, large account keys, unordered timestamps, and
half-open time boundaries. No test data is committed.
