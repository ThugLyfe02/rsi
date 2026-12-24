import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from paper_shadow import CHAT, PAPER, events
from shadow_worker import Worker, backup


class Lifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.book=self.folder/'book.json'
        self.book.write_text('{}')
        self.cfg=dict(account='paper',channel='1',author='2',after_message='3',
                      start='2026-01-01T00:00:00Z',stocks=[],options=[])
        self.fail=True

    def fetch(self,url,params):
        if url.startswith(CHAT):
            if self.fail:
                raise TimeoutError('private message')
            if params['after']=='3':
                return [dict(id='4',channel_id='1',author={'id':'2'},timestamp=self.cfg['start'],content='private message')]
            return []
        if url==PAPER+'positions':
            return []
        if url==PAPER+'account':
            return {'id':'paper'}
        if url==PAPER+'account/activities/FILL':
            return []
        raise AssertionError(url)

    def start(self):
        return Worker(self.folder,self.cfg,lambda _:dict(ticker='XYZ'),self.book,self.fetch)

    def test_retry_isolated_and_resume(self):
        w=self.start()
        try:
            with self.assertRaises(BlockingIOError):
                self.start()
            out=w.tick(100)
            self.assertEqual(out['state'],'degraded')
            self.assertEqual(out['feeds']['fills']['last_ok'],100)
            self.assertNotIn('private message',json.dumps(out))
            self.fail=False
            self.assertEqual(w.tick(105)['state'],'degraded')
            self.assertEqual(w.tick(111)['state'],'polling')
            self.assertEqual(w.tick(116)['feeds']['fills']['last_ok'],116)
            self.assertEqual(len(events(w.db,'signal')),1)
            for day in range(1,10):
                backup(w.db,self.folder,f'202601{day:02d}')
            self.assertEqual(len(list(self.folder.glob('ledger-*.sqlite'))),7)
            db=sqlite3.connect(self.folder/'ledger-20260109.sqlite')
            self.assertEqual(events(w.db,'signal'),events(db,'signal'))
            db.close()
        finally:
            w.close()
        recovered=self.start()
        self.addCleanup(recovered.close)
        recovered.tick(201)
        self.assertEqual(len(events(recovered.db,'signal')),1)

    def test_bad_journal(self):
        self.fail=False
        w=self.start()
        self.addCleanup(w.close)
        self.book.write_text('broken')
        self.assertEqual(w.tick(1)['report']['status'],'journal_invalid')
        self.book.write_text('{}')
        self.assertEqual(w.tick(2)['report']['status'],'no_fills')

    def test_quarantine_requires_three_good_polls(self):
        worker=self.start()
        self.addCleanup(worker.close)
        for t in [100,110,130]:
            worker.tick(t)
        self.fail=False
        for t in [170,185]:
            self.assertEqual(worker.tick(t)['report']['status'],'pending')
        result=worker.tick(200)
        self.assertEqual(result['state'],'polling')
        self.assertFalse(result['feeds']['chat']['quarantine'])

    def test_unexplained_inventory_blocks_report(self):
        self.fail=False
        def fetch(url,params):
            if url==PAPER+'positions':
                return [dict(symbol='XYZ',qty=1,side='long')]
            return self.fetch(url,params)
        worker=Worker(self.folder,self.cfg,lambda _:dict(ticker='XYZ'),self.book,fetch)
        self.addCleanup(worker.close)
        result=worker.tick(100)
        self.assertEqual(result['report']['status'],'pending')
        self.assertEqual(result['feeds']['positions']['error'],'ValueError')

    def test_quarantine_survives_restart(self):
        worker=self.start()
        for now in (100,110,130):
            worker.tick(now)
        worker.close()
        self.fail=False
        other=self.start()
        self.addCleanup(other.close)
        self.assertEqual(other.tick(170)['feeds']['chat']['error'],'recovering')
        self.assertEqual(other.tick(185)['report']['status'],'pending')
        self.assertEqual(other.tick(200)['state'],'polling')

    def test_register_after_polling(self):
        self.fail=False
        self.book.write_text(json.dumps(dict(decisions={'4':dict(strategy='v1',symbol='XYZ',
             action='skip',reason='review',quantity=1,horizon=60)})))
        worker=self.start()
        self.addCleanup(worker.close)
        worker.tick(1800000000,clock=lambda:1800000013.4)
        self.assertEqual(events(worker.db,'decision')['4']['registered'],1800000013.4)
