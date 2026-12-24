"""Exercise process boundaries with distinct offline journals and signing identities."""
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from paper_shadow import put
from trust import authenticate

WEEK = 604800
MODEL = dict(sip_size_unit=1,opra_size_unit=1,latency_ms=50,
             slippage_bps=10,fee_micros=1000)


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ('lab','judge','shadow'):
            folder = self.root/name
            folder.mkdir()
            if name!='shadow':
                key = Ed25519PrivateKey.generate()
                (folder/'signing-key').write_bytes(key.private_bytes_raw())
                (self.root/(name+'.pub')).write_bytes(key.public_key().public_bytes_raw())
        self.lab = self.config('lab',1,19)
        self.lab['split'] = 10*WEEK
        self.judge = self.config('judge',19,39)
        self.shadow = self.config('shadow',39,40)
        self.shadow.update(symbols=['XYZ'],loss_limit_usd=50)
        self.judge['research_public'] = str(self.root/'lab.pub')
        self.populate(self.lab)
        self.populate(self.judge)
        self.populate(self.shadow)

    def config(self, name, start, stop):
        folder = self.root/name
        settings = {item:str(folder/item) for item in
                    ('journal','ledger','output','inbox','status')}
        return dict(settings,start=start*WEEK,end=stop*WEEK,
                    strategy='test',model=MODEL,
                    verifier_public=str(self.root/'judge.pub'))

    def populate(self, cfg):
        db = sqlite3.connect(cfg['journal'])
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE events(kind TEXT,id TEXT,payload TEXT,PRIMARY KEY(kind,id));
            CREATE TABLE tape(symbol,received,source,bid,ask,bs,offers,feed,
                              PRIMARY KEY(symbol,received,source));
        """)
        with db:
            for second in range(cfg['start']+60,cfg['end'],WEEK):
                decision = dict(registered=second,multiplier=1,
                                plan=dict(strategy='test',symbol='XYZ',quantity=2,
                                          horizon=60,action='take'))
                put(db,'decision',str(second),decision)
                for offset in (1,61):
                    stamp = datetime.datetime.fromtimestamp(second+offset,datetime.timezone.utc)
                    db.execute('INSERT INTO tape VALUES(?,?,?,?,?,?,?,?)',
                               ('XYZ',(second+offset)*1000000,stamp.isoformat(),
                                '99','100',5,5,'sip'))

    def invoke(self, role, mode, cfg, accepted=True):
        folder = self.root/role
        config = folder/'config'
        config.write_text(json.dumps(cfg))
        env = dict(os.environ,CREDENTIALS_DIRECTORY=str(folder))
        result = subprocess.run([sys.executable,'-B','-E','-s','campaign.py',mode,config],
                                env=env,capture_output=True,timeout=20)
        if not accepted:
            self.assertNotEqual(result.returncode,0)
            return result.stderr
        self.assertEqual(result.returncode,0,result.stderr.decode())
        if mode in ('pin','verify'):
            return result.stdout.decode().strip()
        return json.loads(Path(cfg['output']).read_bytes())

    def discover(self):
        report = self.invoke('lab','discover',self.lab)
        self.assertEqual(report['diagnostics']['coverage'],[{'priced':9},{'priced':9}])
        packet = report['packet']
        self.assertIsNotNone(packet)
        Path(self.judge['inbox']).write_text(json.dumps(packet))
        self.judge['partition_pin'] = self.invoke('judge','pin',self.judge)
        return report

    def test_complete_private_handoff(self):
        report = self.discover()
        self.lab['head'] = report['head']
        self.assertEqual(self.invoke('lab','verify',self.lab),report['head'])
        verdict = self.invoke('judge','custody',self.judge)
        body = authenticate('rsi-shadow-canary-v1',verdict,self.root/'judge.pub')
        self.assertEqual(body['policy']['cap'],99)
        self.assertEqual(body['partition'],self.judge['partition_pin'])
        self.assertNotIn('rows',body)
        Path(self.judge['output']).unlink()
        restored = self.invoke('judge','recover',self.judge)
        self.assertEqual(restored,verdict)
        failure = self.invoke('judge','custody',self.judge,False)
        self.assertIn(b'IntegrityError',failure)
        Path(self.shadow['inbox']).write_text(json.dumps(verdict))
        activation = self.invoke('shadow','activate',self.shadow)
        self.assertEqual(len(activation['candidate']),64)
        self.assertFalse((self.root/'shadow/signing-key').exists())
        status = dict(state='degraded',feeds={},heartbeat=int(time.time()),shadow=True)
        Path(self.shadow['status']).write_text(json.dumps(status))
        time.sleep(1.05)
        outcome = self.invoke('shadow','tick',self.shadow)
        self.assertEqual(outcome['canary']['state'],'feed_rollback')
        self.assertEqual(outcome['canary']['stage'],0)
        self.assertIsNone(outcome['velocity']['paired_usd_per_decision_per_day'])
        self.shadow['head'] = outcome['canary']['head']
        self.assertEqual(self.invoke('shadow','verify',self.shadow),self.shadow['head'])

    def test_missing_feed_does_not_mint_improvement(self):
        db = sqlite3.connect(self.lab['journal'])
        self.addCleanup(db.close)
        with db:
            db.execute('DELETE FROM tape')
        result = self.invoke('lab','discover',self.lab)
        self.assertIsNone(result['packet'])
        self.assertEqual(result['diagnostics']['coverage'][0],{'missing_quote':9})

    def test_changed_journal_after_pin(self):
        self.discover()
        db = sqlite3.connect(self.judge['journal'])
        self.addCleanup(db.close)
        with db:
            db.execute("UPDATE tape SET ask='101'")
        error = self.invoke('judge','custody',self.judge,False)
        self.assertIn(b'partition mismatch',error)

    def test_writable_lab_cannot_authorize_canary(self):
        report = self.discover()
        Path(self.shadow['inbox']).write_text(json.dumps(report['packet']))
        error = self.invoke('shadow','activate',self.shadow,False)
        self.assertIn(b'InvalidSignature',error)

    def test_past_cutoff_enforced(self):
        self.discover()
        self.judge['start'] = 18*WEEK
        self.judge['partition_pin'] = self.invoke('judge','pin',self.judge)
        error = self.invoke('judge','custody',self.judge,False)
        self.assertIn(b'future proposal',error)
