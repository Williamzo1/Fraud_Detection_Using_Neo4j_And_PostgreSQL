// Make all distinct-account constraints explicit so self-transfers can be
// discarded in each indexed branch, and start from x's time index.
MATCH (a:Account)-[x:TRANSFER]->(b:Account)-[y:TRANSFER]->(c:Account)-[z:TRANSFER]->(a)
USING INDEX x:TRANSFER(ts)
USING INDEX y:TRANSFER(ts)
WHERE x.ts >= localdatetime($t0) AND x.ts < localdatetime($t1)
  AND y.ts >= localdatetime($t0) AND y.ts < localdatetime($t1)
  AND z.ts >= localdatetime($t0) AND z.ts < localdatetime($t1)
  AND a <> b AND a <> c AND b <> c
  AND startNode(x).acc_key < endNode(x).acc_key AND endNode(z).acc_key < startNode(z).acc_key
RETURN x.txn_id, y.txn_id, z.txn_id
