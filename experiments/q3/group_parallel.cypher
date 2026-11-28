// Search each initial account pair once; preserve transaction multiplicity
// in lists and restore all transaction combinations at the end.
MATCH (a:Account)-[x:TRANSFER]->(b:Account)
USING INDEX x:TRANSFER(ts)
WHERE x.ts >= localdatetime($t0) AND x.ts < localdatetime($t1)
  AND a.acc_key < b.acc_key
WITH a, b, collect(x.txn_id) AS x_ids
CALL {
  WITH a, b
  MATCH (b)-[candidate:TRANSFER]->(c:Account)
  WHERE candidate.ts >= localdatetime($t0) AND candidate.ts < localdatetime($t1)
    AND a.acc_key < c.acc_key AND b <> c
  WITH DISTINCT a, c
  MATCH (c)-[z:TRANSFER]->(a)
  WHERE z.ts >= localdatetime($t0) AND z.ts < localdatetime($t1)
  RETURN c, collect(z.txn_id) AS z_ids
}
MATCH (b)-[y:TRANSFER]->(c)
WHERE y.ts >= localdatetime($t0) AND y.ts < localdatetime($t1)
WITH x_ids, z_ids, y.txn_id AS y_id
UNWIND x_ids AS x_id
UNWIND z_ids AS z_id
RETURN x_id, y_id, z_id
