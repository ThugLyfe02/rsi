import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import arena
from paper_shadow import put, quotes


class Research(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.secret = Path(folder.name)/'key'
        self.public = Path(folder.name)/'pub'
        key = Ed25519PrivateKey.generate()
        self.secret.write_bytes(key.private_bytes_raw())
        self.public.write_bytes(key.public_key().public_bytes_raw())
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE events(kind,id,payload,PRIMARY KEY(kind,id))')
        def fetch(*args):
            return {'quotes':{'XYZ':{'t':dt.datetime.now(dt.timezone.utc).isoformat(),
                    'ap':10,'bp':9,'as':2,'bs':3}}}
        quotes(self.db,{'stocks':['XYZ']},'stocks',fetch)
        self.assertEqual(self.db.execute('select offers from tape').fetchone()[0],2)
        self.db.execute('delete from tape')
        self.model = dict(sip_size_unit=1,opra_size_unit=1,latency_ms=100,
                          fee_micros=10000,slippage_bps=10)
        for i in range(15):
            start = i*86400+3600
            self.d = dict(plan=dict(strategy='A',symbol='XYZ',quantity=5,horizon=60,action='take'),
                          registered=start,multiplier=1)
            put(self.db,'decision',str(i),self.d)
            for offset,bid,ask in [(0,1,2),(1,9,10),(61,8,9)]:
                source = dt.datetime.fromtimestamp(start+offset,dt.timezone.utc).isoformat()
                self.db.execute('INSERT INTO tape VALUES(?,?,?,?,?,?,?,?)',
                                ('XYZ',(start+offset)*1000000,source,str(bid),str(ask),3,2,'sip'))
        self.train,self.valid,self.hold = [arena.snapshot(self.db,self.model,i*86400,
                                            (i+5)*86400,'A') for i in (0,5,10)]

    def test_pricing(self):
        r = self.train['rows'][0]
        self.assertEqual(r['filled'],2)
        self.assertEqual(arena.D(r['net']),arena.D('-4.076'))
        self.assertEqual(self.train,arena.snapshot(self.db,self.model,0,432000,'A'))
        self.db.execute('UPDATE tape SET bs=1')
        self.assertEqual(arena.simulate(self.db,self.d,self.model)['remaining'],1)
        self.db.execute('UPDATE tape SET offers=NULL')
        self.assertEqual(arena.simulate(self.db,self.d,self.model)['status'],'unknown_size')
        self.db.execute('UPDATE tape SET received=received+6000000')
        self.assertEqual(arena.simulate(self.db,self.d,self.model)['status'],'missing_quote')

    def test_transfer_and_repair(self):
        packet = arena.packet('stock',432000,500,self.secret)
        donor = dict(enabled=True,packet=packet,public=self.public,pin=arena.fingerprint(packet['body']))
        report = arena.tournament(self.train,self.valid,{'stock':donor})
        self.assertEqual(report['proposal']['cap'],999)
        self.assertTrue(next(c for c in report['board'] if c['name']=='donor-stock')['passed'])
        donor['pin']='revoked'
        with self.assertRaises(ValueError):
            arena.tournament(self.train,self.valid,{'stock':donor})
        with self.assertRaises(ValueError):
            arena.tournament(self.train,self.train,{})
        self.valid['coverage']['missing_quote']=1
        self.assertIsNone(arena.tournament(self.train,self.valid,{})['proposal'])

    def test_no_second_look(self):
        p = arena.tournament(self.train,self.valid,{})['proposal']
        signed = arena.seal('arena-final-v1',p,self.secret)
        pin = arena.fingerprint(self.hold)
        with self.assertRaises(ValueError):
            arena.custody(self.db,self.hold,'wrong',signed,self.public)
        result = arena.custody(self.db,self.hold,pin,signed,self.public)
        self.assertTrue(result['review'])
        self.assertNotIn('delta',result)
        with self.assertRaises(sqlite3.IntegrityError):
            arena.custody(self.db,self.hold,pin,signed,self.public)

    def test_budget_and_concentration(self):
        v = arena.score(self.valid,500)
        r = dict(cents=25,limit=3,validation=v)
        self.assertEqual(arena.fund({'a':r},106),dict(trials={'a':3},unspent=31))
        for row in self.valid['rows'][1:]:
            row['net']='0'
        self.assertFalse(arena.score(self.valid,500)['eligible'])

    def test_private_cli(self):
        import json
        import subprocess
        import sys
        journal = self.secret.parent/'snapshot.db'
        config = self.secret.parent/'cfg'
        self.db.commit()
        copy = sqlite3.connect(journal)
        self.db.backup(copy)
        copy.close()
        def run(**kwargs):
            config.write_text(json.dumps(dict(model=self.model,strategy='A',**kwargs)))
            return json.loads(subprocess.check_output(
                [sys.executable,'arena.py',journal,config],timeout=10))
        signed = run(start=0,split=432000,end=864000,key=str(self.secret))['signed']
        pin = run(start=864000,end=1296000,pin_only=True)['pin']
        verdict = run(start=864000,end=1296000,custody=dict(proposal=signed,
                      pin=pin,public=str(self.public),ledger=str(self.secret.parent/'ledger')))
        self.assertTrue(verdict['review'])
        export = run(export=dict(proposal=signed,public=str(self.public),source='mff'),
                     key=str(self.secret))
        self.assertEqual(arena.authenticate('shadow-spread-v1',export,self.public)['cap'],999)
