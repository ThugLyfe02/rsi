import copy
import datetime
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import campaign
import research
from trust import authenticate, fingerprint, seal


WEEK = 7*86400
NOW = 20*WEEK
MODEL = dict(sip_size_unit=1,opra_size_unit=1,slippage_bps=1,
             latency_ms=100,fee_micros=1000)


def case(index, start, net='-5', spread=300):
    return dict(proof=fingerprint(index),start=start*1000000,end=(start+60)*1000000,
                net=net,spread=spread,take=True)


def fold():
    rows = [case(i,i*WEEK+60) for i in range(20)]
    return dict(strategy='A',model=fingerprint(MODEL),coverage=dict(priced=len(rows)),
                begin=0,until=NOW,rows=rows)


def proposal(**changes):
    return dict(dict(strategy='A',model=fingerprint(MODEL),cap=100,
                     cutoff=0,source='mff',rollback=10000),**changes)


def connection(test):
    db = sqlite3.connect(':memory:')
    test.addCleanup(db.close)
    research.ledger(db)
    return db


class Statistics(unittest.TestCase):
    def test_holm_step_down(self):
        result = research.holm({'z':.04,'a':.01,'b':.011})
        self.assertEqual(result,{'a':.03,'b':.03,'z':.04})
        for bad in ({},{'n':float('nan')},{'x':1.1},{'x':-.001}):
            with self.assertRaises(ValueError):
                research.holm(bad)

    def test_binomial_tails(self):
        self.assertEqual(research.sign_test(3,1),5/16)
        self.assertEqual(research.sign_test(0,0),1)
        self.assertEqual(research.sign_test(8,0),1/256)
        with self.assertRaises(ValueError):
            research.sign_test(4097,0)

    def test_segments(self):
        self.assertEqual([research.regime(n) for n in (0,50,51,200,201,900)],
                         ['tight','tight','normal','normal','wide','wide'])

    def test_no_independent_evidence(self):
        data = fold()
        data['rows'] = [case(i,100+i) for i in range(2000)]
        data['coverage']['priced'] = 2000
        result = research.qualify(data,{'donor':proposal()})
        self.assertEqual(result['eligible'],[])
        self.assertEqual(result['cards']['donor/all']['wins'],1)

    def test_losing_subgroup(self):
        data = fold()
        data['rows'][0].update(spread=150,net='1')
        result = research.qualify(data,{'donor':proposal()})
        self.assertTrue(result['cards']['donor/all']['supported'])
        self.assertEqual(result['eligible'],[])

    def test_missing_coverage(self):
        data = fold()
        data['coverage']['unpriced_inventory'] = 2
        self.assertFalse(research.qualify(data,{'donor':proposal()})['eligible'])

    def test_ties_and_negative_transfer(self):
        result = research.qualify(fold(),{'avoid':proposal(),'noop':proposal(cap=10000)})
        self.assertEqual(result['eligible'],['avoid'])
        self.assertEqual(result['cards']['noop/all']['probability'],1)
        self.assertEqual(result['cards']['avoid/all']['robust'],'95')

    def test_family_corruption(self):
        for row in (proposal(model='x'),proposal(cutoff=1),proposal(strategy='B')):
            with self.assertRaises(ValueError):
                research.qualify(fold(),{'bad':row})
        for change in [dict(end=NOW*1000000),dict(proof=fingerprint(0)),
                       dict(net='NaN'),dict(spread=-1)]:
            data = fold()
            data['rows'][-1].update(change)
            with self.assertRaises(ValueError):
                research.qualify(data,{'bad':proposal()})

    def test_delta_debugging(self):
        result = research.minimize(range(1000),lambda rows: 10 in rows and 890 in rows)
        self.assertEqual(result['trace'],[10,890])
        self.assertLessEqual(result['calls'],128)
        bounded = research.minimize(range(32),lambda r: 15 in r,4)
        self.assertIn(15,bounded['trace'])
        self.assertLessEqual(bounded['calls'],4)
        with self.assertRaises(ValueError):
            research.minimize(range(10),lambda r: False)

    def test_regression_trace(self):
        data = fold()
        data['rows'][5]['net'] = '999'
        trace = research.regression(data,proposal())
        self.assertEqual(trace['trace'],[data['rows'][5]])

    def test_discovery_reduces_counterexample(self):
        training = fold()
        validation = fold()
        validation.update(begin=NOW,until=2*NOW)
        for row in validation['rows']:
            row['start'] += NOW*1000000
            row['end'] += NOW*1000000
            row['net'] = '1'
        candidates, failures = campaign.roster(training,validation,{})
        self.assertEqual(candidates,{})
        self.assertEqual(len(failures),1)
        self.assertEqual(len(failures[0]['evidence']),1)


class Custody(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for role in ('research','judge'):
            key = Ed25519PrivateKey.generate()
            (self.root/role).write_bytes(key.private_bytes_raw())
            (self.root/(role+'.pub')).write_bytes(key.public_key().public_bytes_raw())
        self.judge = connection(self)
        self.client = connection(self)
        self.fold = fold()
        self.pin = fingerprint(self.fold)
        self.packet = seal('rsi-family-v1',{'candidate':proposal()},self.root/'research')

    def evaluate(self):
        return research.adjudicate(self.judge,self.fold,self.packet,self.root/'research.pub',
                                   self.root/'judge',self.pin,NOW)

    def start(self):
        packet = self.evaluate()
        return research.activate(self.client,packet,self.root/'judge.pub','A',
                                 fingerprint(MODEL),NOW)

    def observations(self, candidate, n, net, start=NOW):
        rows = []
        for index in range(50000):
            item = case(index,start,net)
            if research.assigned(candidate,item['proof'],1):
                rows.append(item)
            if len(rows)==n:
                break
        self.assertEqual(len(rows),n)
        return dict(fold(),rows=rows)

    def test_no_holdout_data_in_receipt(self):
        verdict = self.evaluate()
        body = authenticate('rsi-shadow-canary-v1',verdict,self.root/'judge.pub')
        self.assertEqual(body['policy'],proposal())
        self.assertNotIn('cards',body)
        self.assertNotIn('rows',body)
        self.assertEqual(research.verify(self.judge,body['head']),body['head'])
        with self.assertRaises(sqlite3.IntegrityError):
            self.evaluate()

    def test_recover_without_reevaluation(self):
        original = self.evaluate()
        self.assertEqual(research.recover_verdict(self.judge,self.pin,self.root/'judge.pub'),
                         original)
        self.judge.execute("UPDATE trials SET proof='corrupt'")
        with self.assertRaises(ValueError):
            research.recover_verdict(self.judge,self.pin,self.root/'judge.pub')

    def test_failed_signature_does_not_spend_partition(self):
        original = copy.deepcopy(self.packet)
        self.packet['body']['candidate']['cap'] = 0
        with self.assertRaises(InvalidSignature):
            self.evaluate()
        self.packet = original
        self.assertTrue(self.evaluate())

    def test_tamper_before_assessment(self):
        self.fold['rows'][0]['net']='99'
        with self.assertRaises(ValueError):
            self.evaluate()
        self.assertEqual(self.judge.execute('SELECT count(*) FROM trials').fetchone()[0],0)

    def test_verdict_scope(self):
        packet = self.evaluate()
        for target,now in [('other',NOW),('A',NOW-1),('A',NOW+86400)]:
            with self.assertRaises(ValueError):
                research.activate(self.client,packet,self.root/'judge.pub',target,
                                  fingerprint(MODEL),now)

    def test_no_reuse_after_rollback(self):
        packet = self.evaluate()
        args = (self.client,packet,self.root/'judge.pub','A',fingerprint(MODEL),NOW)
        research.activate(*args)
        research.observe(self.client,dict(fold(),rows=[]),False,NOW,5)
        with self.assertRaises(sqlite3.IntegrityError):
            research.activate(*args)

    def test_skip_failed_trial(self):
        self.packet = seal('rsi-family-v1',{'inactive':proposal(cap=10000)},self.root/'research')
        packet = self.evaluate()
        with self.assertRaises(ValueError):
            research.activate(self.client,packet,self.root/'judge.pub','A',fingerprint(MODEL),NOW)

    def test_loss_rollback(self):
        candidate = self.start()
        data = self.observations(candidate,10,'1')
        result = research.observe(self.client,data,True,NOW+120,10)
        self.assertEqual(result['state'],'loss_rollback')
        self.assertEqual(result['stage'],0)
        self.assertEqual(research.observe(self.client,data,True,NOW+240,10)['state'],'inactive')

    def test_stale_rolls_back(self):
        self.start()
        result = research.observe(self.client,dict(fold(),rows=[]),True,NOW+901,1)
        self.assertEqual(result['state'],'feed_rollback')

    def test_dedupe_and_changed_outcomes(self):
        candidate = self.start()
        data = self.observations(candidate,3,'-2')
        for offset in (90,180):
            result = research.observe(self.client,data,True,NOW+offset,10)
            self.assertEqual(result['paired'],3)
            self.assertEqual(result['improvement'],'6')
        data['rows'][0]['net'] = '1'
        with self.assertRaises(ValueError):
            research.observe(self.client,data,True,NOW+270,10)

    def test_expand_after_dwell_and_sample(self):
        candidate = self.start()
        data = self.observations(candidate,100,'-1')
        result = research.observe(self.client,data,True,NOW+600,5)
        self.assertEqual(result['stage'],1)
        for offset in range(1200,86401,600):
            result = research.observe(self.client,dict(data,rows=[]),True,NOW+offset,5)
        self.assertEqual(result['stage'],2)
        self.assertEqual(result['state'],'expand')
        self.assertEqual(result['paired'],100)

    def test_stable_nested_cohorts(self):
        cohorts = [{i for i in range(2000) if research.assigned('abc',str(i),stage)}
                   for stage in range(4)]
        self.assertEqual(cohorts[0],set())
        self.assertEqual(len(cohorts[3]),2000)
        self.assertTrue(cohorts[0]<cohorts[1]<cohorts[2]<cohorts[3])

    def test_clock_and_lineage(self):
        self.start()
        with self.assertRaises(ValueError):
            research.observe(self.client,fold(),True,NOW-1,10)
        result = research.observe(self.client,dict(fold(),rows=[]),True,NOW+60,5)
        self.assertEqual(research.verify(self.client,result['head']),result['head'])
        self.client.execute('DELETE FROM lineage WHERE seq=1')
        with self.assertRaises(ValueError):
            research.verify(self.client,result['head'])

    def test_publish_private(self):
        path = self.root/'report'
        research.publish(path,{'v':1})
        research.publish(path,{'v':2})
        self.assertEqual(json.loads(path.read_bytes()),{'v':2})
        self.assertEqual(path.stat().st_mode&0o777,0o600)


class Operations(unittest.TestCase):
    def setUp(self):
        self.db = connection(self)
        self.db.execute('CREATE TABLE tape(symbol,received,source,bs,offers)')
        self.status = dict(heartbeat=NOW,state='polling',shadow=True,
                           feeds={'stocks':dict(last_ok=NOW)})
        self.quote(NOW,NOW)

    def quote(self, received, source, bid=1):
        timestamp = datetime.datetime.fromtimestamp(source,datetime.timezone.utc).isoformat()
        self.db.execute('INSERT INTO tape VALUES(?,?,?,?,?)',
                        ('ABC',received*1000000,timestamp,bid,2))

    def test_freshness(self):
        result = campaign.health(self.db,self.status,['ABC'],NOW)
        self.assertTrue(result['ok'])
        self.assertEqual(result['checked'],1)
        result = campaign.health(self.db,self.status,['ABC'],NOW+100)
        self.assertIn('worker_heartbeat',result['reasons'])
        self.assertIn('stale_symbol',result['reasons'])

    def test_delayed_and_reversed(self):
        self.quote(NOW+1,NOW-10)
        result = campaign.health(self.db,self.status,['ABC'],NOW+2)
        self.assertIn('source_reversal',result['reasons'])
        self.assertIn('stale_source',result['reasons'])
        self.assertEqual(result['worst_lag_us'],11000000)

    def test_future_source_and_liquidity(self):
        self.quote(NOW+1,NOW+2,0)
        result = campaign.health(self.db,self.status,['ABC'],NOW+2)
        self.assertIn('future_source',result['reasons'])
        self.assertIn('missing_liquidity',result['reasons'])

    def test_no_data_no_rate(self):
        result = campaign.velocity(self.db,NOW)
        self.assertIsNone(result['paired_usd_per_decision_per_day'])

    def test_velocity_requires_same_policy(self):
        for index in range(60):
            first = index<30
            start = NOW-(WEEK+1 if first else 1)
            self.db.execute('INSERT INTO observations VALUES(?,?,?,?)',
                            ('a',str(index),start*1000000,'1' if first else '8'))
        result = campaign.velocity(self.db,NOW)
        self.assertEqual(result['paired_usd_per_decision_per_day'],'1')
        self.db.execute("UPDATE observations SET candidate='b' WHERE proof='40'")
        changed = campaign.velocity(self.db,NOW)
        self.assertIsNone(changed['paired_usd_per_decision_per_day'])
