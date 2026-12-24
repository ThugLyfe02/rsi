"""Private scheduled research and independent custody entry points."""
import argparse
import json
import os
import sqlite3
import time
from decimal import Decimal
from pathlib import Path

import arena
from paper_shadow import stamp
from research import (activate, adjudicate, ledger, observe, publish, record,
                      regression, verify, recover_verdict)
from trust import fingerprint, seal


def read(path):
    return json.loads(Path(path).read_bytes())


def readonly(path):
    db = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)
    db.execute('PRAGMA query_only=ON')
    db.execute('BEGIN')
    return db


def health(db, status, symbols, now):
    reasons = []
    if not 0 <= now-status['heartbeat'] <= 90:
        reasons.append('worker_heartbeat')
    if status['state']!='polling' or status['shadow'] is not True:
        reasons.append('worker_degraded')
    if not symbols or len(symbols)>200:
        raise ValueError('feed scope')
    for name, feed in status['feeds'].items():
        if feed.get('error') or not 0 <= now-feed.get('last_ok',0) <= 90:
            reasons.append('feed_'+name)
    worst = 0
    samples = 0
    for symbol in sorted(set(symbols)):
        rows = db.execute(
            'SELECT received,source,bs,offers FROM tape WHERE symbol=? '
            'ORDER BY received DESC LIMIT 32', (symbol,)).fetchall()
        if not rows or not 0 <= now-rows[0][0]/10**6 <= 60:
            reasons.append('stale_symbol')
            continue
        previous = None
        for received, source, bid_size, ask_size in rows:
            exchange = round(stamp(source).timestamp()*10**6)
            lag = received-exchange
            if lag<0:
                reasons.append('future_source')
            if lag>5000000:
                reasons.append('stale_source')
            if previous is not None and exchange>previous:
                reasons.append('source_reversal')
            if not bid_size or not ask_size:
                reasons.append('missing_liquidity')
            previous = exchange
            worst = max(worst,lag)
            samples += 1
    return dict(ok=not reasons, reasons=sorted(set(reasons)),
                checked=samples, worst_lag_us=worst)


def velocity(db, now, window=7*86400):
    """Changes in evidence and net shadow delta per elapsed day, never annualized."""
    buckets = []
    for stop in (now-window,now):
        start = stop-window
        rows = db.execute('SELECT candidate,outcome FROM observations WHERE start>=? AND start<?',
                          (start*10**6,stop*10**6)).fetchall()
        total = sum((Decimal(r[1]) for r in rows),Decimal(0))
        buckets.append(dict(start=start,stop=stop,n=len(rows),total=str(total),
                            candidates=sorted({r[0] for r in rows}),
                            mean=str(total/len(rows)) if rows else None))
    a,b = buckets
    comparable = (len(a['candidates'])==1 and a['candidates']==b['candidates']
                  and min(a['n'],b['n'])>=30)
    rate = None
    if comparable:
        rate = str((Decimal(b['mean'])-Decimal(a['mean']))*86400/window)
    return dict(windows=buckets,paired_usd_per_decision_per_day=rate)


def roster(train, validation, config):
    result = arena.tournament(train,validation,config.get('donors',{}))
    accepted = {}
    failures = []
    for card in result['board']:
        proposal = dict(model=train['model'],strategy=train['strategy'],
                        cutoff=validation['until'],cap=card['train']['cap'],
                        source=card['name'],rollback=10000,
                        lineage=fingerprint([train,validation]))
        if card['passed']:
            if card['name'].startswith('donor-') and Decimal(card['versus_local'])<=0:
                continue
            accepted[card['name']] = proposal
        elif card['train']['eligible'] and Decimal(card['validation']['delta'])<0:
            reduced = regression(validation,proposal)
            failures.append(dict(candidate=card['name'],calls=reduced['calls'],
                                 evidence=[r['proof'] for r in reduced['trace']]))
    return accepted, failures


def discover(source, db, cfg, now, key):
    start, split, stop = cfg['start'],cfg['split'],cfg['end']
    if not start < split < stop <= now:
        raise ValueError('invalid discovery period')
    train = arena.snapshot(source,cfg['model'],start,split,cfg['strategy'])
    valid = arena.snapshot(source,cfg['model'],split,stop,cfg['strategy'])
    family, failures = roster(train,valid,cfg)
    body = dict(train=fingerprint(train),validation=fingerprint(valid),
                coverage=[train['coverage'],valid['coverage']],
                failures=failures, family=fingerprint(family))
    with db:
        db.execute('BEGIN IMMEDIATE')
        head = record(db,'discovery',body,now)
    return dict(head=head,diagnostics=body,
                packet=seal('rsi-family-v1',family,key) if family else None)


def tick(source, db, cfg, now):
    status = read(cfg['status'])
    quality = health(source,status,cfg['symbols'],now)
    row = db.execute('SELECT started,last_seen FROM rollout WHERE stage>0').fetchone()
    if not row:
        return dict(quality=quality,canary={'state':'inactive'},velocity=velocity(db,now))
    # Include enough history to settle any pending 900s decision after a poll.
    start = max(row[0], row[1]-1200)
    if start>=now:
        return dict(quality=quality,canary={'state':'awaiting_window'},velocity=velocity(db,now))
    data = arena.snapshot(source,cfg['model'],start,now,cfg['strategy'])
    if any(data['coverage'].get(k) for k in ('unknown_size','unpriced_inventory','missing_quote')):
        quality['ok'] = False
        quality['reasons'].append('unpriced')
    result = observe(db,data,quality['ok'],now,cfg['loss_limit_usd'])
    return dict(quality=quality,canary=result,velocity=velocity(db,now))


def custody(source, db, cfg, now, key):
    partition = arena.snapshot(source,cfg['model'],cfg['start'],cfg['end'],cfg['strategy'])
    return adjudicate(db,partition,read(cfg['inbox']),cfg['research_public'],key,
                      cfg['partition_pin'],now)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=['discover','custody','activate','tick','verify','pin','recover'])
    parser.add_argument('config',type=Path)
    args = parser.parse_args()
    cfg = read(args.config)
    now = int(time.time())
    if args.mode=='verify':
        print(verify(readonly(cfg['ledger']),cfg['head']))
        return
    if args.mode=='pin':
        if cfg['end']>now:
            raise ValueError('future holdout')
        source = readonly(cfg['journal'])
        partition = arena.snapshot(source,cfg['model'],cfg['start'],cfg['end'],cfg['strategy'])
        print(fingerprint(partition))
        return
    db = sqlite3.connect(cfg['ledger'])
    ledger(db)
    if args.mode=='recover':
        result = recover_verdict(db,cfg['partition_pin'],cfg['verifier_public'])
    elif args.mode=='activate':
        result = dict(candidate=activate(db,read(cfg['inbox']),cfg['verifier_public'],
                                         cfg['strategy'],fingerprint(cfg['model']),now))
    else:
        source = readonly(cfg['journal'])
        if args.mode=='tick':
            result = tick(source,db,cfg,now)
        else:
            key = Path(os.environ['CREDENTIALS_DIRECTORY'])/'signing-key'
            if args.mode=='discover':
                result = discover(source,db,cfg,now,key)
            else:
                result = custody(source,db,cfg,now,key)
    publish(cfg['output'],result)


if __name__ == '__main__':
    main()
