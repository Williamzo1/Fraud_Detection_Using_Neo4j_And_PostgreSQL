-- Ten distinct accounts. Build simple five-hop paths in both directions,
-- join their opposite endpoints, then recover every transaction combination.
WITH RECURSIVE arcs AS MATERIALIZED (
    SELECT DISTINCT src_key, dst_key
    FROM transfers
    WHERE ts >= %(t0)s AND ts < %(t1)s AND src_key <> dst_key
),
forward(anchor, tip, path, depth) AS (
    SELECT src_key, dst_key, ARRAY[src_key, dst_key], 1
    FROM arcs WHERE src_key < dst_key
    UNION ALL
    SELECT p.anchor, e.dst_key, p.path || e.dst_key, p.depth + 1
    FROM forward p JOIN arcs e ON e.src_key = p.tip
    WHERE p.depth < 5 AND e.dst_key > p.anchor AND e.dst_key <> ALL(p.path)
),
backward(anchor, tip, path, depth) AS (
    SELECT dst_key, src_key, ARRAY[dst_key, src_key], 1
    FROM arcs WHERE dst_key < src_key
    UNION ALL
    SELECT p.anchor, e.src_key, p.path || e.src_key, p.depth + 1
    FROM backward p JOIN arcs e ON e.dst_key = p.tip
    WHERE p.depth < 5 AND e.src_key > p.anchor AND e.src_key <> ALL(p.path)
),
cycles AS MATERIALIZED (
    SELECT f.path || ARRAY[b.path[5], b.path[4], b.path[3], b.path[2]] AS accounts
    FROM forward f JOIN backward b ON b.anchor = f.anchor AND b.tip = f.tip
    WHERE f.depth = 5 AND b.depth = 5 AND NOT (f.path[2:5] && b.path[2:5])
)
SELECT e1.txn_id, e2.txn_id, e3.txn_id, e4.txn_id, e5.txn_id, e6.txn_id, e7.txn_id, e8.txn_id, e9.txn_id, e10.txn_id
FROM cycles c
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[1] AND dst_key = c.accounts[2]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e1
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[2] AND dst_key = c.accounts[3]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e2
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[3] AND dst_key = c.accounts[4]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e3
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[4] AND dst_key = c.accounts[5]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e4
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[5] AND dst_key = c.accounts[6]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e5
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[6] AND dst_key = c.accounts[7]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e6
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[7] AND dst_key = c.accounts[8]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e7
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[8] AND dst_key = c.accounts[9]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e8
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[9] AND dst_key = c.accounts[10]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e9
CROSS JOIN LATERAL (
    SELECT txn_id FROM transfers
    WHERE src_key = c.accounts[10] AND dst_key = c.accounts[1]
      AND ts >= %(t0)s AND ts < %(t1)s
    OFFSET 0
) e10
