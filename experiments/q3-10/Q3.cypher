// Ten distinct accounts, rooted at the smallest acc_key. Parallel transfers
// represent one neighbour during discovery and separate output rows at the end.
MATCH (a:Account)-[seed:TRANSFER]->(b:Account)
WHERE seed.ts >= localdatetime($t0) AND seed.ts < localdatetime($t1)
  AND a.acc_key < b.acc_key
WITH DISTINCT a
CALL (a) {
  CALL (a) {
    MATCH (a)<-[e:TRANSFER]-(n:Account)
    WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
      AND n.acc_key > a.acc_key
    RETURN DISTINCT n AS r1
  }
  CALL (a, r1) {
    MATCH (r1)<-[e:TRANSFER]-(n:Account)
    WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
      AND n.acc_key > a.acc_key
    RETURN DISTINCT n AS r2
  }
  WITH a, r1, r2
  WHERE NOT r2 IN [r1]
  CALL (a, r2) {
    MATCH (r2)<-[e:TRANSFER]-(n:Account)
    WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
      AND n.acc_key > a.acc_key
    RETURN DISTINCT n AS r3
  }
  WITH a, r1, r2, r3
  WHERE NOT r3 IN [r1, r2]
  CALL (a, r3) {
    MATCH (r3)<-[e:TRANSFER]-(n:Account)
    WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
      AND n.acc_key > a.acc_key
    RETURN DISTINCT n AS r4
  }
  WITH a, r1, r2, r3, r4
  WHERE NOT r4 IN [r1, r2, r3]
  CALL (a, r4) {
    MATCH (r4)<-[e:TRANSFER]-(n:Account)
    WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
      AND n.acc_key > a.acc_key
    RETURN DISTINCT n AS r5
  }
  WITH a, r1, r2, r3, r4, r5
  WHERE NOT r5 IN [r1, r2, r3, r4]
  RETURN collect([r1, r2, r3, r4, r5]) AS incoming
}
WITH a, incoming WHERE size(incoming) > 0
CALL (a) {
  MATCH (a)-[e:TRANSFER]->(n:Account)
  WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
    AND n.acc_key > a.acc_key
  RETURN DISTINCT n AS f1
}
CALL (a, f1) {
  MATCH (f1)-[e:TRANSFER]->(n:Account)
  WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
    AND n.acc_key > a.acc_key
  RETURN DISTINCT n AS f2
}
WITH a, incoming, f1, f2
WHERE NOT f2 IN [f1]
CALL (a, f2) {
  MATCH (f2)-[e:TRANSFER]->(n:Account)
  WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
    AND n.acc_key > a.acc_key
  RETURN DISTINCT n AS f3
}
WITH a, incoming, f1, f2, f3
WHERE NOT f3 IN [f1, f2]
CALL (a, f3) {
  MATCH (f3)-[e:TRANSFER]->(n:Account)
  WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
    AND n.acc_key > a.acc_key
  RETURN DISTINCT n AS f4
}
WITH a, incoming, f1, f2, f3, f4
WHERE NOT f4 IN [f1, f2, f3]
CALL (a, f4) {
  MATCH (f4)-[e:TRANSFER]->(n:Account)
  WHERE e.ts >= localdatetime($t0) AND e.ts < localdatetime($t1)
    AND n.acc_key > a.acc_key
  RETURN DISTINCT n AS f5
}
WITH a, incoming, f1, f2, f3, f4, f5
WHERE NOT f5 IN [f1, f2, f3, f4]
UNWIND incoming AS rev
WITH a, f1, f2, f3, f4, f5, rev
WHERE f5 = rev[4] AND none(n IN rev[0..4] WHERE n IN [f1, f2, f3, f4])
WITH a, f1, f2, f3, f4, f5, rev[3] AS f6, rev[2] AS f7, rev[1] AS f8, rev[0] AS f9
MATCH (a)-[e1:TRANSFER]->(f1)
WHERE e1.ts >= localdatetime($t0) AND e1.ts < localdatetime($t1)
MATCH (f1)-[e2:TRANSFER]->(f2)
WHERE e2.ts >= localdatetime($t0) AND e2.ts < localdatetime($t1)
MATCH (f2)-[e3:TRANSFER]->(f3)
WHERE e3.ts >= localdatetime($t0) AND e3.ts < localdatetime($t1)
MATCH (f3)-[e4:TRANSFER]->(f4)
WHERE e4.ts >= localdatetime($t0) AND e4.ts < localdatetime($t1)
MATCH (f4)-[e5:TRANSFER]->(f5)
WHERE e5.ts >= localdatetime($t0) AND e5.ts < localdatetime($t1)
MATCH (f5)-[e6:TRANSFER]->(f6)
WHERE e6.ts >= localdatetime($t0) AND e6.ts < localdatetime($t1)
MATCH (f6)-[e7:TRANSFER]->(f7)
WHERE e7.ts >= localdatetime($t0) AND e7.ts < localdatetime($t1)
MATCH (f7)-[e8:TRANSFER]->(f8)
WHERE e8.ts >= localdatetime($t0) AND e8.ts < localdatetime($t1)
MATCH (f8)-[e9:TRANSFER]->(f9)
WHERE e9.ts >= localdatetime($t0) AND e9.ts < localdatetime($t1)
MATCH (f9)-[e10:TRANSFER]->(a)
WHERE e10.ts >= localdatetime($t0) AND e10.ts < localdatetime($t1)
RETURN e1.txn_id, e2.txn_id, e3.txn_id, e4.txn_id, e5.txn_id, e6.txn_id, e7.txn_id, e8.txn_id, e9.txn_id, e10.txn_id
