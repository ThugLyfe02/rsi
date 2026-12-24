import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from factory import demo
from native import apply
from portfolio import plan, campaign, verified_tip, remap, allocate
from referee import adjudicate
from trust import fingerprint


class Portfolio(unittest.TestCase):
    def setUp(self):
        self.now = demo('n',255)
        self.old = demo('o',255)

    def run_plan(self, **kw):
        return plan(self.now,self.old,0,[3,252],**kw)

    def test_compose(self):
        result = self.run_plan()
        self.assertEqual(result['candidate'],15)
        self.assertEqual(result['impact']['wins'],1024)
        self.assertEqual(result['impact']['tokens_saved'],20480)
        self.assertEqual(result['impact']['p95_delta_ms'],0)
        self.assertEqual(result['slices'][0]['current']['p95_delta_ms'],-5)
        self.assertEqual(result['retention']['regressions'],0)
        self.assertEqual(result,self.run_plan())
        self.assertEqual(self.run_plan(changes=1)['candidate'],1)

    def test_memory(self):
        self.old[0][-1] = 21
        self.now[1][6] = 101
        result = self.run_plan()
        self.assertEqual(result['candidate']&3,0)
        self.assertIn('forgetting',result['slices'][0]['alerts'])
        self.assertIn('current_regression',result['slices'][1]['alerts'])

    def test_drift(self):
        for row in self.now[:2048]:
            row[1] = 0
        result = self.run_plan()
        self.assertEqual(result['reason'],'distribution_shift')
        self.assertEqual(result['candidate'],0)
        self.assertGreater(result['next_samples'][0],result['next_samples'][1])

    def test_uncertain(self):
        result = plan(self.now[:160],self.old[:160],0,[255])
        self.assertEqual(result['reason'],'abstain')
        self.assertIn('undersampled',result['slices'][0]['alerts'])

    def test_budget(self):
        for budget in [0,1,29,128,999999]:
            assigned = allocate(list(range(1,17)),budget)
            self.assertEqual(sum(assigned),budget)
            self.assertEqual(len(assigned),16)
        with self.assertRaises(ValueError):
            self.run_plan(budget=-1)

    def test_input(self):
        with self.assertRaises(ValueError):
            plan(self.now,self.now,0,[255])
        for p in [True,65536,-1]:
            with self.assertRaises(ValueError):
                plan(self.now,self.old,0,[p])

    def test_deterioration(self):
        for row in self.now[:1024]:
            row[5] = 0
        result = self.run_plan()
        self.assertIn('deteriorating',result['slices'][0]['alerts'])
        self.assertEqual(result['candidate'],0)


class Signed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.secret,self.public = root/'secret',root/'public'
        key = Ed25519PrivateKey.generate()
        self.secret.write_bytes(key.private_bytes_raw())
        self.public.write_bytes(key.public_key().public_bytes_raw())
        self.path = root/'local.db'
        self.db,self.ledger = sqlite3.connect(self.path),sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.addCleanup(self.ledger.close)
        train = demo('first',255)
        request = dict(parent=0,candidate=255,train=fingerprint(train),head=fingerprint({}))
        self.packet = adjudicate(self.ledger,request,train,demo('hidden',255),self.secret)
        self.head = fingerprint(self.packet)
        apply(self.db,self.packet,self.public)

    def test_cross_system(self):
        self.assertEqual(remap(self.packet,self.public,self.head,[[0,15],[15,0]],1),32768)
        for mapping in ([[1,1],[2,1]],[[2,1],[2,2]],[[0,16]],[]):
            with self.assertRaises(ValueError):
                remap(self.packet,self.public,self.head,mapping,0)
        with self.assertRaises(ValueError):
            remap(self.packet,self.public,'wrong',[[1,2]],0)

    def test_corruption(self):
        self.assertEqual(verified_tip(self.db,self.public,self.head),(255,self.head))
        with self.assertRaises(ValueError):
            verified_tip(self.db,self.public,'old')
        row = json.loads(self.db.execute('SELECT receipt FROM history').fetchone()[0])
        row['active'] = 1
        self.db.execute('UPDATE history SET receipt=?',(json.dumps(row),))
        with self.assertRaises(ValueError):
            verified_tip(self.db,self.public,self.head)

    @unittest.skipUnless(Path('engine/target/release/rsi-evolve').exists(),'native build required')
    def test_second_generation(self):
        source = sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True)
        self.addCleanup(source.close)
        train = demo('new',65535)
        evidence = campaign(source,train,demo('memory',65535),self.public,self.head,
                            500,4,(self.packet,self.public,self.head,[[0,8]]))
        self.assertEqual(evidence['request']['candidate'],4095)
        self.assertEqual(evidence['digest'],fingerprint(evidence['report']))
        packet = adjudicate(self.ledger,evidence['request'],train,demo('sealed',65535),self.secret)
        self.assertEqual(apply(self.db,packet,self.public),4095)
        self.assertEqual(verified_tip(self.db,self.public,fingerprint(packet))[0],4095)


class Retention(unittest.TestCase):
    def test_accumulate(self):
        from retention import remember, export
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        first = demo('archive',255)
        first[0][-1] = 5000
        remember(db,first,'v1')
        remember(db,first,'v1')
        remember(db,demo('recent',255),'v1')
        memory = export(db,'v1')
        self.assertLessEqual(len(memory),4096)
        self.assertIn(first[0],memory)
        result = plan(demo('new',255),demo('previous',255),0,[1],memory=memory)
        self.assertEqual(result['reason'],'abstain')
        self.assertIn('memory_regression',result['slices'][0]['alerts'])
        with self.assertRaises(ValueError):
            remember(db,first,'v2')
        with self.assertRaises(sqlite3.IntegrityError):
            remember(db,first[:2],'v1')
        self.assertEqual(memory,export(db,'v1'))
