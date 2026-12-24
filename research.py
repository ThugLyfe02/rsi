"""Precommitted paired trials, family-wise screening and reversible shadow routing."""
import math
import os
import sqlite3
import json
import tempfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from arena import integer
from depth import label
from trust import authenticate, canonical, fingerprint, seal


def sign_test(wins, losses):
    """One-sided exact binomial tail under exchangeable non-tied block signs."""
    total = wins + losses
    if total == 0:
        return 1.0
    if total > 4096:
        raise ValueError('aggregate into larger independent blocks')
    numerator = sum(math.comb(total, i) for i in range(wins, total+1))
    return numerator / (1 << total)


def holm(pvalues):
    if not 1 <= len(pvalues) <= 256:
        raise ValueError('invalid family')
    ordered = sorted(pvalues, key=lambda k:(pvalues[k], k))
    adjusted = {}
    previous = 0.0
    for rank, name in enumerate(ordered):
        p = pvalues[name]
        if not 0 <= p <= 1:
            raise ValueError('invalid probability')
        previous = max(previous, min(1., p*(len(ordered)-rank)))
        adjusted[name] = previous
    return adjusted


def regime(spread):
    integer(spread, 10000)
    if spread <= 50:
        return 'tight'
    if spread <= 200:
        return 'normal'
    return 'wide'


def score_blocks(rows, cap, segment, block_days):
    by_block = defaultdict(Decimal)
    changed = 0
    downside = Decimal(0)
    for row in rows:
        if segment != 'all' and regime(row['spread']) != segment:
            continue
        block = row['start']//(86400000000*block_days)
        by_block[block] += Decimal(0)
        if not row['take'] or row['spread'] <= cap:
            continue
        value = Decimal(row['net'])
        if not value.is_finite() or abs(value) > 10**18:
            raise ValueError('invalid economic value')
        changed += 1
        by_block[block] -= value
        downside += max(value, Decimal(0))
    gains = list(by_block.values())
    wins = sum(v>0 for v in gains)
    losses = sum(v<0 for v in gains)
    total = sum(gains, Decimal(0))
    robust = total-max(gains, default=Decimal(0))
    return dict(blocks=len(gains),
                wins=wins,
                losses=losses,
                changed=changed,
                improvement=str(total),
                forgone_gains=str(downside),
                worst_block=str(min(gains, default=Decimal(0))),
                robust=str(robust),
                probability=sign_test(wins, losses))


def qualify(data, roster, block_days=7):
    integer(block_days, 30, 1)
    if not 1 <= len(roster) <= 64:
        raise ValueError('family size')
    seen = set()
    for row in data['rows']:
        if row['proof'] in seen:
            raise ValueError('duplicate case')
        seen.add(row['proof'])
        if not data['begin']*10**6 <= row['start'] < row['end'] < data['until']*10**6:
            raise ValueError('leaking window')
        if type(row['take']) is not bool:
            raise ValueError('bad action')
        regime(row['spread'])
    expected = sum(integer(n,10**9) for n in data['coverage'].values())
    if len(seen) != data['coverage'].get('priced',0):
        raise ValueError('coverage inconsistent')
    cards = {}
    for name, proposal in sorted(roster.items()):
        label(name)
        if proposal['model'] != data['model'] or proposal['strategy'] != data['strategy']:
            raise ValueError('target mismatch')
        if integer(proposal['cutoff'], 10**11) > data['begin']:
            raise ValueError('future proposal')
        cap = integer(proposal['cap'], 10000)
        for segment in ('all','tight','normal','wide'):
            key = name + '/' + segment
            cards[key] = score_blocks(data['rows'], cap, segment, block_days)
    adjusted = holm({key:card['probability'] for key,card in cards.items()})
    for key, card in cards.items():
        card['adjusted'] = adjusted[key]
        card['supported'] = (
            expected > 0 and len(seen)*100 >= expected*95
            and adjusted[key] <= 0.05
            and card['wins']+card['losses'] >= 12
            and Decimal(card['robust']) > 0
        )
    eligible = []
    for name in roster:
        overall = cards[name+'/all']
        # No accepting a global transfer with an observed losing stratum.
        if overall['supported'] and all(
            Decimal(cards[name+'/'+s]['improvement']) >= 0
            for s in ('tight','normal','wide')
        ):
            eligible.append(name)
    eligible.sort(key=lambda n:(-Decimal(cards[n+'/all']['robust']), n))
    return dict(cards=cards, eligible=eligible, family=fingerprint(roster),
                partition=fingerprint(data), block_days=block_days)


def minimize(items, fails, budget=128):
    """Bounded, deterministic delta debugging for a locally defined failure predicate."""
    integer(budget, 4096, 2)
    sample = list(items)
    if not sample or len(sample)>100000:
        raise ValueError('invalid trace length')
    if not fails(sample):
        raise ValueError('not reproducible')
    calls = 1
    parts = 2
    while len(sample)>1 and calls < budget-1:
        step = (len(sample)+parts-1)//parts
        for i in range(0, len(sample), step):
            if calls >= budget-1:
                break
            trial = sample[:i]+sample[i+step:]
            calls += 1
            if trial and fails(trial):
                sample = trial
                parts = max(2,parts-1)
                break
        else:
            if parts >= len(sample):
                break
            parts = min(len(sample),parts*2)
    if not fails(sample):
        raise ValueError('unstable predicate')
    return dict(trace=sample, calls=calls+1, proof=fingerprint(sample))


def regression(data, proposal):
    def loses(rows):
        return Decimal(score_blocks(rows, proposal['cap'], 'all', 1)['improvement']) < 0
    return minimize(data['rows'], loses)


def ledger(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS lineage(
      seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, parent TEXT,
      kind TEXT NOT NULL, recorded INTEGER NOT NULL, payload TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS outbox(
      partition TEXT PRIMARY KEY, packet TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS trials(
      partition TEXT PRIMARY KEY, family TEXT NOT NULL, proof TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS observations(
      candidate TEXT, proof TEXT, start INTEGER, outcome TEXT,
      PRIMARY KEY(candidate,proof)
    );
    CREATE TABLE IF NOT EXISTS rollout(
      slot INTEGER PRIMARY KEY CHECK(slot=1), candidate TEXT, stage INTEGER,
      started INTEGER, last_seen INTEGER, policy TEXT
    );
    """)


def record(db, kind, body, now):
    row = db.execute('SELECT seq,id,recorded FROM lineage ORDER BY seq DESC LIMIT 1').fetchone()
    if row and row[2] > now:
        raise ValueError('clock regression')
    seq = row[0]+1 if row else 1
    parent = row[1] if row else None
    proof = fingerprint([seq,parent,kind,now,body])
    db.execute('INSERT INTO lineage VALUES(?,?,?,?,?,?)',
               (seq, proof, parent, kind, now, canonical(body).decode()))
    return proof


def verify(db, trusted):
    head = None
    for index, row in enumerate(db.execute('SELECT * FROM lineage ORDER BY seq'),1):
        seq, proof, parent, kind, now, raw = row
        if seq!=index or head!=parent:
            raise ValueError('discontinuous evidence')
        head = fingerprint([seq,parent,kind,now,json.loads(raw)])
        if head!=proof:
            raise ValueError('changed evidence')
    if not head or head!=trusted:
        raise ValueError('unexpected checkpoint')
    return head


def adjudicate(db, fold, envelope, public, private, pin, now):
    """Custodian owns the pin, ledger, verdict key and fixed assessment parameters."""
    family = authenticate('rsi-family-v1', envelope, public)
    if fingerprint(fold) != pin:
        raise ValueError('partition mismatch')
    if fold['until'] > now:
        raise ValueError('incomplete partition')
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT INTO trials VALUES(?,?,?)', (pin,fingerprint(family),'pending'))
        result = qualify(fold, family)
        decision = result['eligible'][0] if result['eligible'] else None
        selected = family[decision] if decision else None
        head = record(db,'adjudication',result,now)
        db.execute('UPDATE trials SET proof=? WHERE partition=?',(head,pin))
        packet = seal('rsi-shadow-canary-v1', dict(
            policy=selected,
            target=fold['strategy'],
            model=fold['model'],
            partition=pin,
            family=fingerprint(family),
            issued=now,
            expires=now+86400,
            head=head,
        ), private)
        db.execute('INSERT INTO outbox VALUES(?,?)',(pin,canonical(packet).decode()))
        return packet


def recover_verdict(db, pin, public):
    row = db.execute('SELECT packet,proof,family FROM outbox JOIN trials USING(partition) '
                     'WHERE partition=?',(pin,)).fetchone()
    if row is None:
        raise ValueError('missing receipt')
    packet = json.loads(row[0])
    body = authenticate('rsi-shadow-canary-v1',packet,public)
    if (body['head'],body['family'],body['partition']) != (row[1],row[2],pin):
        raise ValueError('receipt mismatch')
    return packet


def activate(db, envelope, public, target, model, now):
    verdict = authenticate('rsi-shadow-canary-v1',envelope,public)
    if verdict['target'] != target or verdict['model'] != model:
        raise ValueError('wrong target')
    if not verdict['issued'] <= now < verdict['expires']:
        raise ValueError('expired verdict')
    policy = verdict['policy']
    if not policy:
        raise ValueError('no eligible candidate')
    integer(policy['cap'],10000)
    candidate = fingerprint(verdict)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM rollout WHERE stage>0').fetchone():
            raise ValueError('active canary')
        db.execute('INSERT INTO trials VALUES(?,?,?)',
                   (verdict['partition'],verdict['family'],candidate))
        db.execute('INSERT OR REPLACE INTO rollout VALUES(1,?,?,?,?,?)',
                   (candidate,1,now,now,canonical(policy).decode()))
        record(db,'canary_started',dict(candidate=candidate,verdict=verdict),now)
    return candidate


def assigned(candidate, proof, stage):
    fraction = (0,5,25,100)[integer(stage,3)]
    return int(fingerprint([candidate,proof])[:16],16)%100 < fraction


def observe(db, data, healthy, now, loss_limit):
    """Evaluate only completed paired shadow outcomes. No order or broker path."""
    integer(loss_limit, 1000000000, 1)
    with db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT candidate,stage,started,last_seen,policy FROM rollout').fetchone()
        if not row or row[1]==0:
            return {'stage':0,'state':'inactive'}
        candidate, stage, started, last_seen, raw = row
        policy = json.loads(raw)
        if data['model'] != policy['model'] or data['strategy'] != policy['strategy']:
            raise ValueError('target mismatch')
        if now < last_seen:
            raise ValueError('time reversal')
        reason = 'observe'
        if healthy is not True or now-last_seen>900:
            reason = 'feed_rollback'
        for case in data['rows']:
            if not started*1000000 <= case['start'] < case['end'] <= now*1000000:
                continue
            if not assigned(candidate,case['proof'],stage):
                continue
            skip = case['take'] and case['spread']>policy['cap']
            value = -Decimal(case['net']) if skip else Decimal(0)
            if not value.is_finite():
                raise ValueError('invalid delta')
            db.execute('INSERT OR IGNORE INTO observations VALUES(?,?,?,?)',
                       (candidate,case['proof'],case['start'],str(value)))
            stored = db.execute('SELECT start,outcome FROM observations WHERE candidate=? AND proof=?',
                                (candidate,case['proof'])).fetchone()
            if stored != (case['start'],str(value)):
                raise ValueError('changed observation')
        paired = db.execute('SELECT start,outcome FROM observations WHERE candidate=? AND start>=?',
                            (candidate,started*1000000)).fetchall()
        gains = [Decimal(value) for _,value in paired]
        total = sum(gains,Decimal(0))
        if total <= -loss_limit:
            reason = 'loss_rollback'
        if reason.endswith('rollback'):
            stage = 0
        elif stage<3 and len(gains)>=100 and total-max(gains)>0 and now-started>=86400:
            stage += 1
            started = now
            reason = 'expand'
        db.execute('UPDATE rollout SET stage=?,started=?,last_seen=? WHERE slot=1',
                   (stage,started,now))
        report = dict(candidate=candidate,stage=stage,state=reason,paired=len(gains),
                      improvement=str(total),shadow=True)
        report['head'] = record(db,'canary_observation',report,now)
        return report


def publish(path, body):
    path = Path(path)
    handle, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle,'wb') as stream:
            stream.write(canonical(body))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp,path)
        directory = os.open(path.parent,os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)
