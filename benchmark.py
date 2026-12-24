"""Prequential local benchmark and signed aggregate-only federation."""
import argparse
import json
import math
import re
import sqlite3
import time
from pathlib import Path

from factory import validate
from portfolio import effect, mask, plan, groups, remap
from retention import priority
from trust import authenticate, fingerprint, seal


def label(value):
    if not isinstance(value,str) or not re.fullmatch('[a-z0-9_-]{1,48}',value):
        raise ValueError('opaque system or contract label required')
    return value


def sample(history):
    # Mergeable reservoir. Retain representative and high-disagreement cases separately.
    result = []
    for bucket in groups(history):
        stable = sorted(bucket,key=lambda r:fingerprint(r[0]))[:128]
        difficult = sorted(bucket,key=priority,reverse=True)[:128]
        result.extend({r[0]:r for r in stable+difficult}.values())
    return result


def interval(wins, losses, n, seq):
    # Paired differences lie in [-1,1]. Spend alpha across the sequence.
    margin = math.sqrt(2*math.log(40*seq*(seq+1))/n)
    gain = (wins-losses)/n
    return [max(-1,gain-margin), min(1,gain+margin)]


def ingest(db, system, contract, epoch, rows, initial=0, donor=None):
    """Score the last frozen proposal before using this batch for future planning."""
    label(system)
    label(contract)
    mask(initial)
    if type(epoch) is not int or epoch < 1:
        raise ValueError('epoch')
    ids = validate(rows)
    if len(rows)<64:
        raise ValueError('minimum batch 64')
    donor_id = None if donor is None else [donor[2],donor[3]]
    identity = fingerprint([system,contract,epoch,rows,initial,donor_id])
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE IF NOT EXISTS rounds(epoch INTEGER PRIMARY KEY, identity TEXT, report TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS state(slot INTEGER PRIMARY KEY, data TEXT)')
        existing = db.execute('SELECT identity,report FROM rounds WHERE epoch=?',(epoch,)).fetchone()
        if existing:
            if existing[0]!=identity:
                raise ValueError('conflicting epoch')
            return json.loads(existing[1])
        count = db.execute('SELECT count(*) FROM rounds').fetchone()[0]
        if epoch != count+1:
            raise ValueError('nonconsecutive epoch')
        state = db.execute('SELECT data FROM state WHERE slot=1').fetchone()
        last = json.loads(state[0]) if state else dict(system=system,contract=contract,
                initial=initial,champion=initial,next=initial,memory=[],head=fingerprint({}))
        if (last['system'],last['contract'],last['initial']) != (system,contract,initial):
            raise ValueError('contract mismatch')
        if state:
            report = json.loads(db.execute('SELECT report FROM rounds WHERE epoch=?',(count,)).fetchone()[0])
            if fingerprint(report)!=last['head'] or report['state']!=fingerprint(
                    {k:v for k,v in last.items() if k!='head'}):
                raise ValueError('checkpoint corruption')
        db.executemany('INSERT INTO seen VALUES(?)',((fingerprint(k),) for k in ids))
        parent,challenger = last['champion'],last['next']
        observed = effect(rows,parent,challenger)
        ci = interval(observed['wins'],observed['losses'],len(rows),epoch)
        historic = last['memory']
        loss = bool(historic and effect(historic,parent,challenger)['regressions'])
        accepted = ci[0]>0 and not observed['regressions'] and not loss
        champion = challenger if accepted else parent
        # Quarantine newly observed cohort regressions back to the fixed baseline.
        repaired = []
        for i,bucket in enumerate(groups(rows)):
            if bucket and effect(bucket,initial,champion)['regressions']:
                champion ^= (champion^initial)&(1<<i)
                repaired.append(i)
        # Evaluate the prior donor-only plan separately from the local search.
        transfer = None
        if last.get('donor_plan') is not None:
            transferred = last['donor_plan']
            transfer = dict(source=last['donor_id'],policy=transferred,
                            versus_parent=effect(rows,parent,transferred),
                            versus_local=effect(rows,challenger,transferred))
        proposals = [champion^65535]
        donor_plan = None
        if donor is not None:
            translated = remap(*donor,champion)
            if state:
                donor_plan = plan(rows,last['previous'],champion,[translated],
                                  memory=historic)['candidate']
        # The independent prior epoch supplies mixture and gain baselines.
        decision = plan(rows,last['previous'],champion,proposals,memory=historic) if state else None
        candidate = decision['candidate'] if decision else champion
        updated = dict(system=system,contract=contract,initial=initial,champion=champion,
                       next=candidate,donor_plan=donor_plan,donor_id=donor_id,memory=sample(historic+rows),previous=rows)
        # Measure champion BEFORE this epoch's repair/selection against the frozen baseline.
        baseline = effect(rows,initial,parent)
        report = dict(system=system,contract=contract,epoch=epoch,previous=last['head'],
                      input_digest=identity,transfer=transfer,state=fingerprint(updated),parent=parent,
                      challenger=challenger,observed=observed,interval=ci,accepted=accepted,
                      repaired=repaired,champion=champion,baseline=baseline,
                      next=candidate,reason=decision['reason'] if decision else 'warmup',
                      samples=decision['next_samples'] if decision else [32]*16)
        updated['head'] = fingerprint(report)
        db.execute('INSERT OR REPLACE INTO state VALUES(1,?)',(json.dumps(updated),))
        db.execute('INSERT INTO rounds VALUES(?,?,?)',(epoch,identity,json.dumps(report)))
    return report


def export(db, epoch, key):
    row = db.execute('SELECT report FROM rounds WHERE epoch=?',(epoch,)).fetchone()
    if not row:
        raise ValueError('unknown epoch')
    r = json.loads(row[0])
    stats = r['baseline']
    body = {k:r[k] for k in ('system','contract','epoch','previous')}
    body.update(head=fingerprint(r), **{k:stats[k] for k in
                ('n','wins','losses','tokens_saved','ms_saved','regressions')})
    return seal('benchmark-v1',body,key)


def collect(db, packet, registry):
    source = label(packet['body']['system'])
    entry = registry[source]
    b = authenticate('benchmark-v1',packet,entry['public'])
    if set(b) != set('system contract epoch previous head n wins losses tokens_saved ms_saved regressions'.split()):
        raise ValueError('unexpected fields')
    if label(b['contract']) != entry['contract']:
        raise ValueError('contract mismatch')
    if any(not isinstance(b[k],str) or not re.fullmatch('[0-9a-f]{64}',b[k]) for k in ('head','previous')):
        raise ValueError('digest')
    if any(type(b[k]) is not int for k in ('epoch','n','wins','losses','tokens_saved','ms_saved','regressions')):
        raise ValueError('metric')
    n = b['n']
    if not (64<=n<=100000 and 0<=b['wins']<=n-b['losses']<=n and
            b['losses']<=b['regressions']<=n and 0<b['epoch']<2**63 and
            max(abs(b['tokens_saved']),abs(b['ms_saved']))<=10**9*n):
        raise ValueError('range')
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS feed(source TEXT, epoch INTEGER, packet TEXT, PRIMARY KEY(source,epoch))')
        prior = db.execute('SELECT packet FROM feed WHERE source=? AND epoch=?',(source,b['epoch'])).fetchone()
        if prior:
            if json.loads(prior[0]) != packet:
                raise ValueError('fork')
            return False
        last = db.execute('SELECT packet FROM feed WHERE source=? ORDER BY epoch DESC LIMIT 1',(source,)).fetchone()
        prev = json.loads(last[0])['body'] if last else dict(head=fingerprint({}),epoch=0,contract=b['contract'])
        if (prev['head'],prev['epoch']+1,prev['contract']) != (b['previous'],b['epoch'],b['contract']):
            raise ValueError('gap or contract change')
        db.execute('INSERT INTO feed VALUES(?,?,?)',(source,b['epoch'],json.dumps(packet)))
    return True


def summary(db):
    result = {}
    for source,raw in db.execute('SELECT source,packet FROM feed ORDER BY source,epoch'):
        b = json.loads(raw)['body']
        item = result.setdefault(source,dict(contract=b['contract'],n=0,wins=0,losses=0,
                                tokens_saved=0,ms_saved=0,regressions=0))
        for k in ('n','wins','losses','tokens_saved','ms_saved','regressions'):
            item[k] += b[k]
        item['epochs'] = b['epoch']
        item['net_per_1000'] = 1000*(item['wins']-item['losses'])/item['n']
        item['latest_net_per_1000'] = 1000*(b['wins']-b['losses'])/b['n']
    return result


def tick(db, folder, system, contract, donor=None):
    next_epoch = 1
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='rounds'").fetchone():
        next_epoch += db.execute('SELECT count(*) FROM rounds').fetchone()[0]
    path = Path(folder)/f'{next_epoch}.json'
    if not path.exists():
        return None
    return ingest(db,system,contract,next_epoch,json.loads(path.read_bytes()),donor=donor)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('database')
    parser.add_argument('action',choices=['watch','export','collect','summary'])
    parser.add_argument('args',nargs='*')
    parser.add_argument('--donor',nargs=4)
    opts = parser.parse_args()
    conn = sqlite3.connect(opts.database)
    if opts.action=='watch':
        folder,system,contract = opts.args
        donor = None
        if opts.donor:
            file,key,digest,mapping = opts.donor
            donor = (json.loads(Path(file).read_bytes()),key,digest,json.loads(Path(mapping).read_bytes()))
        while True:
            result = tick(conn,folder,system,contract,donor)
            if result is None:
                time.sleep(5)
            else:
                print(json.dumps(result),flush=True)
    elif opts.action=='export':
        epoch,key = opts.args
        print(json.dumps(export(conn,int(epoch),key)))
    elif opts.action=='collect':
        registry,*files = opts.args
        keys = json.loads(Path(registry).read_bytes())
        for file in files:
            collect(conn,json.loads(Path(file).read_bytes()),keys)
        print(json.dumps(summary(conn)))
    else:
        print(json.dumps(summary(conn)))
