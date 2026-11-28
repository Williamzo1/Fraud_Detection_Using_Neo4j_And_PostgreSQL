// First discover unique account triangles, then recover every qualifying
// transaction combination. DISTINCT is only used on account identities.
MATCH (a:Account)-[first:TRANSFER]->(b:Account)
USING INDEX first:TRANSFER(ts)
WHERE first.ts >= localdatetime($t0) AND first.ts < localdatetime($t1)
  AND a.acc_key < b.acc_key
WITH DISTINCT a, b
CALL {
  WITH a, b
  MATCH (b)-[second:TRANSFER]->(c:Account)
  WHERE second.ts >= localdatetime($t0) AND second.ts < localdatetime($t1)
    AND a.acc_key < c.acc_key AND b <> c
  WITH DISTINCT a, c
  MATCH (c)-[third:TRANSFER]->(a)
  WHERE third.ts >= localdatetime($t0) AND third.ts < localdatetime($t1)
  RETURN DISTINCT c
}
MATCH (a)-[x:TRANSFER]->(b)
WHERE x.ts >= localdatetime($t0) AND x.ts < localdatetime($t1)
MATCH (b)-[y:TRANSFER]->(c)
WHERE y.ts >= localdatetime($t0) AND y.ts < localdatetime($t1)
MATCH (c)-[z:TRANSFER]->(a)
WHERE z.ts >= localdatetime($t0) AND z.ts < localdatetime($t1)
RETURN x.txn_id, y.txn_id, z.txn_id
