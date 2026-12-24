import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.exceptions import InvalidSignature
from benchmark import collect, export, ingest, tick
from factory import demo
from federation import publish, sync
from trust import fingerprint, seal


class Benchmark(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.local,self.hub = self.connect(),self.connect()
        self.keys = {}
        for name in ['a','b']:
            key = Ed25519PrivateKey.generate()
            (self.root/name).write_bytes(key.private_bytes_raw())
            pub = self.root/(name+'.pub')
            pub.write_bytes(key.public_key().public_bytes_raw())
            self.keys[name] = dict(public=pub,contract='v1')

    def connect(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        return db

    def add(self, i, rows=None, donor=None):
        return ingest(self.local,'a','v1',i,rows or demo(f'epoch{i}',255),donor=donor)

    def test_prequential_and_repair(self):
        self.add(1)
        self.assertEqual(self.add(2)['next'],15)
        third = self.add(3)
        self.assertEqual(third['baseline']['wins'],0)
        self.assertEqual(third['champion'],15)
        bad = demo('fresh',255)
        bad[0][-1] = 200
        fourth = self.add(4,bad)
        self.assertEqual(fourth['baseline']['regressions'],1)
        self.assertEqual(fourth['repaired'],[0])
        self.assertFalse(fourth['champion']&1)
        self.assertFalse(fourth['next']&1)

    def test_adverse_unseen_epoch(self):
        self.add(1)
        self.add(2)
        failed = demo('adverse',255)
        failed[0][6] += 60
        self.assertFalse(self.add(3,failed)['accepted'])

    def test_rollback(self):
        first = self.add(1)
        self.assertEqual(first,self.add(1))
        with self.assertRaises(ValueError):
            self.add(1,demo('fork',255))
        with self.assertRaises(ValueError):
            self.add(3)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(2,demo('epoch1',255))
        self.assertEqual(self.add(2)['previous'],fingerprint(first))
        self.local.execute("UPDATE state SET data=json_set(data,'$.champion',254)")
        self.local.commit()
        with self.assertRaises(ValueError):
            self.add(3)

    def test_transfer(self):
        packet = seal('policy',dict(reason='accept',active=16,candidate=16),self.root/'b')
        donor = (packet,self.keys['b']['public'],fingerprint(packet),[[4,4]])
        self.add(1)
        self.add(2,donor=donor)
        third = self.add(3)
        self.assertEqual(third['transfer']['policy'],16)
        self.assertEqual(third['transfer']['versus_parent']['wins'],256)
        self.assertEqual(third['transfer']['versus_local']['losses'],1024)

    def test_signed_chain(self):
        self.add(1)
        self.add(2)
        a,b = [export(self.local,i,self.root/'a') for i in (1,2)]
        self.assertNotIn('epoch1-',json.dumps(a))
        with self.assertRaises(ValueError):
            collect(self.hub,b,self.keys)
        self.assertTrue(collect(self.hub,a,self.keys))
        self.assertFalse(collect(self.hub,a,self.keys))
        b['body']['wins'] = 22
        with self.assertRaises(InvalidSignature):
            collect(self.hub,b,self.keys)

    def test_stream_and_federation(self):
        folder = self.root/'exchange'
        self.assertIsNone(tick(self.local,self.root,'a','v1'))
        (self.root/'1.json').write_text(json.dumps(demo('x',255)))
        tick(self.local,self.root,'a','v1')
        other = self.connect()
        ingest(other,'b','v1',1,demo('b',255))
        for source,node in [('a',self.local),('b',other)]:
            self.assertEqual(publish(node,folder,self.root/source),1)
            self.assertEqual(publish(node,folder,self.root/source),0)
        file = folder/'a/1.json'
        good = file.read_bytes()
        file.write_bytes(b'broken')
        partial = sync(self.hub,folder,self.keys)
        self.assertIn('a',partial['blocked'])
        self.assertEqual(list(partial['systems']),['b'])
        file.write_bytes(good)
        total = sync(self.hub,folder,self.keys)
        self.assertFalse(total['blocked'])
        self.assertEqual(total['systems']['a']['n'],4096)
        self.assertEqual(sync(self.hub,folder,self.keys),total)
