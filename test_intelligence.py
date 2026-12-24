import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from exchange import record
from factory import demo
from intelligence import allocate, decay, evaluate, monitor, reconcile, summarize
from paper_shadow import events, initialize, put
from trust import fingerprint, seal


def iso(t):
    return dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()


class Evidence(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        initialize(self.db,dict(account='paper',start=iso(1),channel='1',author='2',after_message='3'))
        put(self.db,'signal','4',dict(timestamp=iso(80),ticker='XYZ'))
        self.plan=dict(strategy='alpha',symbol='XYZ',action='skip',reason='spread',quantity=3,horizon=60)
        self.book=dict(decisions={'4':self.plan},orders={})

    def quote(self,t,bid,ask):
        put(self.db,'quote',str(t),dict(time=iso(t),symbol='XYZ',bid=bid,ask=ask))

    def test_freeze_and_maturity(self):
        self.quote(99,1,2)
        evaluate(self.db,self.book,100)
        self.quote(101,9,10)
        self.quote(159,400,401)
        self.quote(160,12,13)
        evaluate(self.db,self.book,189)
        self.assertFalse(events(self.db,'scenario'))
        evaluate(self.db,self.book,190)
        row=events(self.db,'scenario')['4']
        self.assertEqual(row['alternative_minus_chosen_usd'],'6')
        self.assertEqual(row['chosen_gross_usd'],'0')
        self.assertEqual(row['regime'],'wide')
        from intelligence import audit_cases
        self.assertEqual(audit_cases(self.db),1)
        self.assertEqual(sum(summarize(self.db)['research_samples'].values()),128)
        self.plan['action']='take'
        with self.assertRaises(ValueError):
            evaluate(self.db,self.book,200)

    def test_missing_no_imputation(self):
        evaluate(self.db,self.book,100)
        self.quote(116,1,2)
        self.quote(161,100,101)
        evaluate(self.db,self.book,200)
        self.assertEqual(summarize(self.db)['missing'],{'alpha':1})
        self.assertFalse(summarize(self.db)['cells'])

    def test_partial_attribution(self):
        self.plan['action']='take'
        evaluate(self.db,self.book,100)
        self.quote(100,9,10)
        self.quote(160,12,13)
        put(self.db,'fill','a',dict(transaction_time=iso(104),symbol='XYZ',qty=2,price=11,
                                   order_id='o',side='buy'))
        self.book['orders']['o']=dict(strategy='alpha',signal='4',side='buy',symbol='XYZ')
        evaluate(self.db,self.book,190)
        row=events(self.db,'scenario')['4']
        self.assertEqual((row['target_gross_usd'],row['size_effect_usd'],
                          row['entry_price_effect_usd'],row['fill_mark_gross_usd']),('6','-2','-2','2'))
        self.assertEqual(row['timing_effect_usd'],'0')
        self.assertEqual(row['execution_residual_usd'],'-2')
        with self.assertRaises(ValueError):
            reconcile(self.db,lambda *_:[])
        self.assertEqual(reconcile(self.db,lambda *_:[dict(symbol='XYZ',qty=2,side='long')]),1)

    def test_decay(self):
        points=[(str(i),1 if i<5 else -1) for i in range(10)]
        self.assertEqual(decay(points[:9])['state'],'insufficient')
        self.assertEqual(decay(points)['state'],'decay')
        self.assertEqual(sum(allocate({'a':2,'b':1},101).values()),101)

    def test_fault_dedup(self):
        fault=dict(error='TimeoutError',failures=3,attempt=12)
        for t in (12,12,13):
            self.assertEqual(monitor(self.db,dict(chat=fault),t)[0]['count'],1)

    def test_exchange(self):
        with tempfile.TemporaryDirectory() as root:
            folder=Path(root)
            key=Ed25519PrivateKey.generate()
            private,public,source=folder/'secret',folder/'pub',folder/'packet'
            private.write_bytes(key.private_bytes_raw())
            public.write_bytes(key.public_key().public_bytes_raw())
            packet=seal('policy',dict(reason='accept',active=1,candidate=1),private)
            source.write_text(json.dumps(packet))
            donor=dict(enabled=True,packet=source,public=public,checkpoint=fingerprint(packet),mapping=[[0,0]])
            registry=dict(a=donor,b=dict(enabled=False))
            rows,prior=demo('t',1),demo('r',1)
            for _ in range(2):
                result=record(self.db,registry,rows,prior,0)
                self.assertEqual(result['local']['candidate'],1)
                self.assertEqual(len(result['cards']),1)
            self.assertEqual(self.db.execute('SELECT COUNT(*) FROM assessments').fetchone()[0],1)
            donor['checkpoint']='bad'
            with self.assertRaises(ValueError):
                record(self.db,registry,rows,prior,0)

    def test_economics(self):
        from intelligence import economic_checkpoint,verify_economics
        data=dict(status='paper_only',strategies={'one':dict(realized_usd='8')})
        head=economic_checkpoint(self.db,data,{},1)
        self.assertEqual(economic_checkpoint(self.db,data,{},2),head)
        self.assertEqual(verify_economics(self.db,head),head)
        self.db.execute('UPDATE economics SET observed=12')
        with self.assertRaises(ValueError):
            verify_economics(self.db,head)

    def test_early_fill_excluded(self):
        self.plan['action']='take'
        evaluate(self.db,self.book,100)
        self.quote(103,9,10)
        self.quote(160,12,13)
        put(self.db,'fill','a',dict(transaction_time=iso(102),symbol='XYZ',qty=2,price=11,
                                   order_id='o',side='buy'))
        self.book['orders']['o']=dict(strategy='alpha',signal='4',side='buy',symbol='XYZ')
        evaluate(self.db,self.book,190)
        self.assertEqual(events(self.db,'scenario')['4']['status'],'fill_before_quote')

    def test_replay_damage(self):
        from intelligence import audit_cases
        evaluate(self.db,self.book,100)
        self.quote(101,9,10)
        self.quote(160,12,13)
        evaluate(self.db,self.book,190)
        self.db.execute("UPDATE events SET payload='{}' WHERE kind='replay_case'")
        with self.assertRaises(ValueError):
            audit_cases(self.db)
