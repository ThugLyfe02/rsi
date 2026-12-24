import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from audit import audit
from bridge import respond
from factory import demo
from native import apply, propose
from referee import adjudicate
from release import manifest, check
from trust import fingerprint, seal


class Boundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        key = Ed25519PrivateKey.generate()
        self.secret,self.public = self.root/'secret',self.root/'public'
        self.secret.write_bytes(key.private_bytes_raw())
        self.public.write_bytes(key.public_key().public_bytes_raw())
        self.db,self.ledger = sqlite3.connect(':memory:'),sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.addCleanup(self.ledger.close)
        self.train,self.hold = demo('train',255),demo('hold',255)
        self.req = dict(parent=0, candidate=255, head=fingerprint({}),train=fingerprint(self.train))

    def issue(self):
        return adjudicate(self.ledger,self.req,self.train,self.hold,self.secret)

    def test_process(self):
        files = []
        for i, data in enumerate((self.req,self.train,self.hold)):
            path = self.root/str(i)
            path.write_text(json.dumps(data))
            files.append(path)
        result = subprocess.check_output([sys.executable,'referee.py',self.root/'db',*files,self.secret],
                                         timeout=10,env={})
        packet = json.loads(result)
        self.assertEqual(apply(self.db,packet,self.public),255)
        self.assertEqual(apply(self.db,packet,self.public),255)
        packet['body']['active'] = 4
        with self.assertRaises(InvalidSignature):
            apply(self.db,packet,self.public)

    def test_reject_and_fork(self):
        self.hold[0][-1] = 21
        packet = self.issue()
        self.assertEqual(apply(self.db,packet,self.public),0)
        with self.assertRaises(ValueError):
            self.issue()
        with self.assertRaises(ValueError):
            apply(self.db,seal('policy',dict(packet['body'],seq=4),self.secret),self.public)

    def test_contamination(self):
        self.hold[0][0] = self.train[0][0]
        with self.assertRaises(ValueError):
            self.issue()

    def test_artifact(self):
        artifact = self.root/'fixture.conda'
        artifact.write_bytes(b'fixture')
        revision = 'a'*40
        packet = seal('rattler',manifest(artifact,revision),self.secret)
        check(artifact,revision,packet,self.public)
        with self.assertRaises(ValueError):
            apply(self.db,packet,self.public)
        artifact.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            check(artifact,revision,packet,self.public)

    def test_circuit(self):
        apply(self.db,self.issue(),self.public)
        for i in range(104):
            frame = dict(version=1,id=str(i),type='TaskRequest',legacy=i>=3,bucket=0)
            result = json.loads(respond(self.db,json.dumps(frame),lambda p,b: True))
            self.assertEqual(result['fallback'],3<=i<103)

    def test_ast(self):
        audit(Path('referee.py').read_text())
        for bad in ('assert True','import socket','eval("1")'):
            with self.assertRaises(ValueError):
                audit(bad)

    @unittest.skipUnless(Path('engine/target/release/rsi-evolve').exists(),'native binary unavailable')
    def test_native(self):
        for row in self.train:
            if row[1] >= 8:
                row[6:] = row[3:5]
        self.req["train"] = fingerprint(self.train)
        self.assertEqual(propose(self.db,self.train),self.req)
        self.assertEqual(apply(self.db,self.issue(),self.public),255)

    def test_atomic_restore(self):
        from recover import restore
        archive, target = self.root/'archive', self.root/'restored.db'
        packet = self.issue()
        checkpoint = fingerprint(packet)
        archive.write_text(json.dumps(packet))
        with self.assertRaises(ValueError):
            restore(archive,self.public,'0'*64,target)
        self.assertFalse(target.exists())
        damaged = dict(packet,signature='0'*128)
        archive.write_text(json.dumps(damaged))
        with self.assertRaises(InvalidSignature):
            restore(archive,self.public,checkpoint,target)
        self.assertFalse(target.exists())
        archive.write_text(json.dumps(packet))
        restore(archive,self.public,checkpoint,target)
        with self.assertRaises(FileExistsError):
            restore(archive,self.public,checkpoint,target)
        from native import tip
        db = sqlite3.connect(target)
        self.addCleanup(db.close)
        self.assertEqual(tip(db),(255,1,checkpoint))

    def test_pairing(self):
        from telemetry import join
        event = dict(id='q',bucket=0,route='primary',success=0,tokens=4,ms=2)
        a,b = json.dumps(event),json.dumps(dict(event,route='secondary',success=1))
        self.assertEqual(join([b,a,b]),[['q',0,0,4,2,1,4,2]])
        for batch in ([a],[a,b,json.dumps(dict(event,ms=1))]):
            with self.assertRaises(ValueError):
                join(batch)
