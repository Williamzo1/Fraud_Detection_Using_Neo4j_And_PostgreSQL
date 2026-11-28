// Read outgoing eligible transactions once per minimum account a.
// Filter incoming transactions before combining the two branches.
MATCH (a:Account)-[x:TRANSFER]->(b:Account)
USING INDEX x:TRANSFER(ts)
WHERE x.ts >= localdatetime($t0) AND x.ts < localdatetime($t1)
  AND a.acc_key < b.acc_key
WITH a, collect({b:b, x_id:x.txn_id}) AS outgoing
MATCH (c:Account)-[z:TRANSFER]->(a)
WHERE z.ts >= localdatetime($t0) AND z.ts < localdatetime($t1)
  AND a.acc_key < c.acc_key
WITH a, c, z, outgoing SKIP 0
UNWIND outgoing AS edge
WITH edge.b AS b, edge.x_id AS x_id, c, z
WHERE b <> c
MATCH (b)-[y:TRANSFER]->(c)
WHERE y.ts >= localdatetime($t0) AND y.ts < localdatetime($t1)
RETURN x_id, y.txn_id, z.txn_id
