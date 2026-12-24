import datetime as dt
import sqlite3
import unittest
from paper_shadow import accounting, initialize, cycle, put, events, cursor, poll_fills, poll_chat, PAPER, CHAT


class Ledger(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.cfg=dict(account='paper',channel='1',author='3',after_message='5',
                      start='2026-01-01T00:00:00Z',stocks=['XYZ'],options=[])
        initialize(self.db,self.cfg)
        self.book=dict(flat_at_start=True,complete=True,orders={},fees_by_activity={})
        self.rows=[]
        self.msg=dict(channel_id='1',author={'id':'3'},id='6',content='fixture',timestamp=self.cfg['start'])

    def add(self,qty,price,side,day=2):
        idx=str(len(self.rows)+1)
        self.rows.append(dict(activity_type='FILL',order_id=idx,id=idx,qty=str(qty),price=str(price),
                              side=side,symbol='XYZ',transaction_time=f'2026-01-{day:02d}T15:00:00Z'))
        self.book['orders'][idx]=dict(strategy='test',signal='6',multiplier=1,underlying='XYZ',
                                       symbol='XYZ',side=side)
        self.book['fees_by_activity'][idx]='0.1'

    def fetch(self,url,params):
        if url.startswith(CHAT):
            return [self.msg] if params['after']=='5' else []
        if url==PAPER+'account':
            return {'id':'paper'}
        if url==PAPER+'account/activities/FILL':
            return self.rows[int(params.get('page_token',0)):]
        if url.endswith('/quotes/latest'):
            return {'quotes':{'XYZ':dict(bp=9,ap=11,t=dt.datetime.now(dt.timezone.utc).isoformat())}}
        raise AssertionError(url)

    def run_poll(self):
        return cycle(self.db,self.cfg,lambda _:dict(ticker='XYZ'),self.fetch)

    def test_replay_and_fees(self):
        self.add(3,10,'buy')
        for day in (3,4,5):
            self.add(1,10+day,'sell',day)
        self.assertFalse(self.run_poll())
        self.assertFalse(self.run_poll())
        self.assertEqual(len(events(self.db,'fill')),4)
        self.assertNotIn('fixture',str(events(self.db,'signal')))
        summary=accounting(self.db,self.book)['strategies']['test']
        self.assertAlmostEqual(float(summary['realized_usd']),11.6)
        self.assertAlmostEqual(float(summary['daily_pnl_slope_usd_per_day']),1)
        self.assertEqual(summary['fills_with_recent_quote'],0)
        self.book['fees_by_activity'].clear()
        self.assertIsNone(accounting(self.db,self.book)['strategies']['test']['realized_usd'])

    def test_no_basis(self):
        self.add(1,8,'sell')
        self.run_poll()
        self.assertEqual(accounting(self.db,self.book)['status'],'missing_basis_or_short')
        self.book['orders'].clear()
        self.assertEqual(accounting(self.db,self.book)['status'],'unattributed_fill')

    def test_repair_page(self):
        self.add(1,10,'buy')
        self.add(1,11,'sell')
        self.rows[-1]['price']='NaN'
        self.assertIn('fills',self.run_poll())
        self.assertIsNone(cursor(self.db,'fills'))
        self.assertFalse(events(self.db,'fill'))
        self.assertTrue(events(self.db,'signal'))
        self.rows[-1]['price']='11'
        self.assertFalse(self.run_poll())
        self.assertEqual(cursor(self.db,'fills'),'2')

    def test_bad_account(self):
        with self.assertRaises(ValueError):
            poll_fills(self.db,dict(self.cfg,account='other'),self.fetch)
        self.msg['content']=''
        with self.assertRaises(ValueError):
            poll_chat(self.db,self.cfg,None,self.fetch)
        self.assertIsNone(cursor(self.db,'chat'))

    def test_option(self):
        self.add(1,2,'buy')
        self.add(1,1,'sell',3)
        symbol='XYZ260116C00100000'
        for f in self.rows:
            f['symbol']=symbol
            self.book['orders'][f['order_id']].update(symbol=symbol,multiplier=100)
        cycle(self.db,self.cfg,lambda _:dict(ticker='XYZ',strike=100,side='CALL'),self.fetch)
        put(self.db,'quote','test',dict(symbol=symbol,bid=1.8,ask=2,time='2026-01-02T14:59:59Z'))
        report=accounting(self.db,self.book)['strategies']['test']
        self.assertEqual(float(report['realized_usd']),-100.2)
        self.assertEqual(float(report['midpoint_cost_usd']),10)
        self.assertEqual(report['fills_with_recent_quote'],1)
