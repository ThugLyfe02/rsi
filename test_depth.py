import io
import json
import random
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

import depth

KEY = ('X','ABC','day1')


def frame(seq=1, **kwargs):
    event = dict(venue=KEY[0],symbol=KEY[1],session=KEY[2],
                 sequence=seq,exchange_us=seq*1000000-100,
                 received_us=seq*1000000,snapshot=seq==1,
                 bids=[[100,3],[99,5]],asks=[[101,2],[102,4]])
    return dict(event,**kwargs)


def request(**kwargs):
    return dict(dict(venue=KEY[0],symbol=KEY[1],session=KEY[2],
                     start_us=1000000,duration_us=1000000,delay_us=0,
                     max_age_us=500000,multiplier=100,size=5,
                     fee_micros=3,slippage_bps=10),**kwargs)


class DepthJournal(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)/'book'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        depth.schema(self.db)
        self.assertEqual(depth.append(self.db,frame()),'accepted')

    def head(self):
        return self.db.execute('SELECT digest FROM frames ORDER BY seq DESC LIMIT 1').fetchone()[0]

    def test_exact_duplicates(self):
        before = self.head()
        self.assertEqual(depth.append(self.db,frame()),'duplicate')
        self.assertEqual(self.head(),before)
        self.assertEqual(depth.audit(self.db,KEY,before),before)

    def test_conflicting_duplicates(self):
        self.assertEqual(depth.append(self.db,frame(asks=[[103,1]])),'quarantined')
        with self.assertRaisesRegex(ValueError,'quarantined'):
            depth.at(self.db,KEY,1000000,1000)
        self.assertEqual(depth.append(self.db,frame(2)),'quarantined')

    def test_incremental_book(self):
        update = frame(2,bids=[[100,0],[98,6]],asks=[[101,4]])
        self.assertEqual(depth.append(self.db,update),'accepted')
        state,_ = depth.at(self.db,KEY,2000000,5000)
        self.assertEqual(state['bids'],[[99,5],[98,6]])
        self.assertEqual(state['asks'],[[101,4],[102,4]])
        prior,_ = depth.at(self.db,KEY,1999999,2000000)
        self.assertEqual(prior['bids'][0],[100,3])

    def test_recovery_survives_restart(self):
        self.assertEqual(depth.append(self.db,frame(3)),'quarantined')
        other = sqlite3.connect(self.path)
        self.addCleanup(other.close)
        depth.schema(other)
        self.assertEqual(depth.append(other,frame(4)),'quarantined')
        self.assertEqual(depth.append(other,frame(5,snapshot=True)),'accepted')
        with self.assertRaisesRegex(ValueError,'quarantined'):
            depth.at(other,KEY,4000000,5000000)
        latest,_ = depth.at(other,KEY,5000000,5000000)
        self.assertEqual(latest['bids'][0],[100,3])

    def test_venue_isolation(self):
        self.assertEqual(depth.append(self.db,frame(2,venue='Y')),'quarantined')
        self.assertEqual(depth.append(self.db,frame(2)),'accepted')
        self.assertEqual(depth.append(self.db,frame(3,session='day2')),'quarantined')
        with self.assertRaises(ValueError):
            depth.at(self.db,('Y','ABC','day1'),3000000,5000000)

    def test_snapshot_replaces_stale_levels(self):
        update = frame(8,snapshot=True,bids=[[87,2]],asks=[[89,3]])
        self.assertEqual(depth.append(self.db,update),'accepted')
        current,_ = depth.at(self.db,KEY,8000000,500)
        self.assertEqual(current,dict(bids=[[87,2]],asks=[[89,3]]))

    def test_corruption(self):
        depth.append(self.db,frame(2))
        head = self.head()
        self.db.execute("UPDATE frames SET state='{}' WHERE seq=1")
        with self.assertRaisesRegex(ValueError,'chain'):
            depth.audit(self.db,KEY,head)

    def test_external_checkpoint(self):
        head = self.head()
        depth.append(self.db,frame(2))
        with self.assertRaisesRegex(ValueError,'untrusted'):
            depth.audit(self.db,KEY,head)

    def test_clock_quarantine(self):
        for timestamp in [2000001, 12000000]:
            with self.subTest(timestamp=timestamp):
                event = frame(2,exchange_us=timestamp,session=str(timestamp),snapshot=True)
                self.assertEqual(depth.append(self.db,event),'quarantined')

    def test_invalid_updates_never_touch_previous_state(self):
        cases = [
            dict(asks=[[100,3]]),
            dict(asks=[[98,4]]),
            dict(bids=[[99,1],[99,4]]),
            dict(asks=[[111,0]]),
            dict(bids=[[100,0],[99,0]]),
            dict(bids=[[True,4]]),
            dict(bids=[[1,-1]]),
            dict(asks=[[3,4,5]]),
            dict(bids=[],asks=[]),
        ]
        for index, changes in enumerate(cases):
            name = 's'+str(index)
            depth.append(self.db,frame(session=name))
            update = frame(2,session=name,**changes)
            with self.subTest(index=index):
                self.assertEqual(depth.append(self.db,update),'quarantined')
                self.assertIsNone(self.db.execute(
                    'SELECT 1 FROM frames WHERE session=? AND seq=2',(name,)).fetchone())

    def test_asof_constraints(self):
        depth.append(self.db,frame(2))
        for args in [dict(start_us=999999),dict(duration_us=500000),dict(size=True),
                     dict(multiplier=20),dict(delay_us=500001),dict(slippage_bps=1001)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                depth.trial(self.db,request(**args))

    def test_reference_waterfall(self):
        depth.append(self.db,frame(2))
        row = depth.trial(self.db,request())
        result = depth.reference(row)
        # 508 micros paid, 498 received. Five micros lost to depth per share basket.
        self.assertEqual(result,['closed',5,2,2,-1000,131,-1131,500])
        self.assertEqual(depth.encode(row),'5 100 3 10 2 101 2 102 4 2 100 3 99 5')

    def test_unclosed_inventory(self):
        depth.append(self.db,frame(2,snapshot=True,bids=[[96,1]]))
        row = depth.trial(self.db,request(size=20))
        self.assertEqual(depth.reference(row),['open',6,5])

    def test_import_stream(self):
        data = b''.join(json.dumps(frame(i)).encode()+b'\n' for i in [1,2,4])
        self.assertEqual(list(depth.ingest(self.db,io.BytesIO(data))),
                         ['duplicate','accepted','quarantined'])
        for bad in (b'{}',b'x'*(1024*1024+1)):
            with self.assertRaises(ValueError):
                list(depth.ingest(self.db,io.BytesIO(bad)))

    def test_empty_batch(self):
        with self.assertRaises(ValueError):
            depth.replay([])

    @unittest.skipUnless(depth.BINARY.exists(),'build native depth binary')
    def test_native_randomized_differential(self):
        rng = random.Random(1984)
        rows = []
        for index in range(4096):
            n = rng.randint(1,20)
            asks = [[100000+p,rng.randint(1,400)] for p in range(n)]
            bids = [[99999-p,rng.randint(1,400)] for p in range(n)]
            rows.append(dict(size=rng.randint(1,3000),unit=rng.choice([1,100]),
                             fee=rng.randint(0,10**6),slip=rng.randint(0,1000),
                             asks=asks,bids=bids,evidence=str(index)))
        output = depth.replay(rows,verify=True)
        self.assertEqual(len(output),4096)
        self.assertEqual(output,depth.replay(rows))
        self.assertEqual({r['settlement'][0] for r in output},{'open','closed'})

    @unittest.skipUnless(depth.BINARY.exists(),'build native depth binary')
    def test_native_rejects_bad_batch_atomically(self):
        raw = b'1 1 0 0 1 10 1 1 12 1\n1 1 0 0 1 broken\n'
        result = subprocess.run([depth.BINARY],input=raw,capture_output=True,timeout=5)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(result.stdout,b'')
