"""Check separate Q3 candidates against brute-force triangles; all writes roll back."""
from collections import Counter
import os
import logging
from pathlib import Path
import random
import re
import sys
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from test_queries import edge, triangle_transactions, T0, T1
from dotenv import load_dotenv
from neo4j import GraphDatabase
logging.getLogger('neo4j').setLevel(logging.ERROR)


class CandidateSemantics(unittest.TestCase):
    def setUp(self):
        load_dotenv(ROOT / '.env', override=False)
        driver = GraphDatabase.driver('bolt://127.0.0.1:' + os.getenv('BOLT_PORT', '7687'),
                                      auth=('neo4j', os.environ['NEO4J_PASSWORD']))
        self.addCleanup(driver.close)
        session = driver.session(database='neo4j')
        self.addCleanup(session.close)
        self.tx = session.begin_transaction(timeout=120)
        self.addCleanup(self.tx.rollback)
        suffix = uuid4().hex
        self.label, self.rel = 'Q3ProbeAccount_' + suffix, 'Q3ProbeTransfer_' + suffix

    def check_graph(self, edges):
        rows = [dict(row, txn_id=f'tx-{i:04d}') for i, row in enumerate(edges)]
        self.tx.run(f'MATCH (n:{self.label}) DETACH DELETE n').consume()
        keys = sorted({r[k] for r in rows for k in ['src_key', 'dst_key']})
        self.tx.run(f'UNWIND $keys AS key CREATE (:{self.label} {{acc_key:key}})', keys=keys).consume()
        self.tx.run(f'UNWIND $rows AS row MATCH (a:{self.label} {{acc_key:row.src_key}}), '
                    f'(b:{self.label} {{acc_key:row.dst_key}}) '
                    f'CREATE (a)-[:{self.rel} {{txn_id:row.txn_id,ts:localdatetime(row.ts)}}]->(b)', rows=rows).consume()
        expected = triangle_transactions(rows)
        for name in ['group_parallel', 'account_cycles', 'minimum_anchor', 'indexed_start', 'indexed_distinct']:
            query = (Path(__file__).parent / (name + '.cypher')).read_text()
            # Hints affect the plan, not results; test labels have no indexes.
            query = re.sub(r'(?m)^USING INDEX[^\n]*\n', '', query)
            query = query.replace(':Account', ':' + self.label).replace(':TRANSFER', ':' + self.rel)
            actual = Counter(tuple(r) for r in self.tx.run(query, {'t0': T0, 't1': T1}))
            self.assertEqual(actual, expected, name)

    def test_parallel_edges_orientations_boundaries_and_big_keys(self):
        a = 2 ** 40
        self.check_graph(
            [edge(a, a + 1, T0)] * 2
            + [edge(a + 1, a + 2, '2022-09-01T00:50:00')] * 3
            + [edge(a + 2, a, '2022-09-01T00:10:00')] * 4
            + [edge(a, a + 2), edge(a + 2, a + 1), edge(a + 1, a),
               edge(a, a), edge(a + 1, a + 1), edge(a + 2, a + 2), edge(a, a + 1, T1)])

    def test_empty_graph(self):
        self.check_graph([])

    def test_random_multigraphs(self):
        rng = random.Random(20261127)
        for graph in range(30):
            with self.subTest(graph=graph):
                self.check_graph([edge(rng.randrange(1, 7), rng.randrange(1, 7),
                                       rng.choice([T0, '2022-09-01T00:20:00', T1]))
                                  for _ in range(18)])


if __name__ == '__main__':
    unittest.main()
