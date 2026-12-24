import json
import sqlite3
import unittest
from factory import demo, evolve, search, validate, verify
from bridge import respond, readiness


class Replay(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.train = demo('t',255)
        self.hold = demo('h',255)

    def test_compound_and_rollback(self):
        self.assertEqual(evolve(self.db,self.train,self.hold)['active'],255)
        self.assertEqual(evolve(self.db,demo('x',65535),demo('y',65535))['active'],65535)
        self.assertEqual(evolve(self.db,rollback=True)['active'],255)
        with self.assertRaises(ValueError):
            evolve(self.db,rollback=True)

    def test_cost_regression(self):
        self.hold[-16][-1] = 21
        event = evolve(self.db,self.train,self.hold)
        self.assertEqual(event['active'],0)
        self.assertEqual(event['verdict']['counterexample'], self.hold[-16])

    def test_reuse(self):
        with self.assertRaises(ValueError):
            evolve(self.db,self.train,self.train)
        evolve(self.db,self.train,self.hold)
        with self.assertRaises(sqlite3.IntegrityError):
            evolve(self.db,demo('fresh',255),self.hold)
        self.assertEqual(self.db.execute('select count(*) from seen').fetchone()[0],8192)

    def test_domain(self):
        for x in [False, None, float('nan'),float('inf'),-1,10**15,[]]:
            row = self.train[0].copy()
            row[3] = x
            with self.assertRaises(ValueError):
                validate([row])

    def test_insufficient(self):
        self.assertFalse(verify(self.hold[:20],0,255,1)['pass_gate'])
        self.assertFalse(verify(self.hold,255,255,1)['pass_gate'])

    def test_determinism(self):
        self.assertEqual(search(self.train,0,10),search(self.train,0,10))

    def test_bridge(self):
        evolve(self.db,self.train,self.hold)
        obj = dict(version=1,type='TaskRequest',bucket=0,id='k',legacy=True)
        payload = json.dumps(obj)
        result = respond(self.db,payload,lambda p,b: bool(p & (1<<b)))
        self.assertEqual(respond(self.db,payload,self.fail),result)
        self.assertTrue(json.loads(result)['agree'])
        with self.assertRaises(ValueError):
            respond(self.db,json.dumps(dict(obj,bucket=1)))
        self.assertFalse(readiness(self.db,1))
        self.db.executemany('INSERT INTO replies VALUES(?, "", "", 1, ?)',
                            ((str(i),int(i>0)) for i in range(9999)))
        self.assertTrue(readiness(self.db,1))
        self.db.execute('update replies set agree=0 where key="k"')
        self.assertFalse(readiness(self.db,1))
