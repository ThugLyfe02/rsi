"""Run on a verifier machine with its own state and independently collected paired rows."""
import argparse
import json
import math
import sqlite3
from pathlib import Path
from trust import fingerprint, seal


def inspect(rows):
    if type(rows) is not list or not 1 <= len(rows) <= 100000:
        raise ValueError('size')
    ids = set()
    for row in rows:
        if type(row) is not list or len(row) != 8:
            raise ValueError('row')
        key, *values = row
        if type(key) is not str or not 1 <= len(key) <= 128 or key in ids:
            raise ValueError('identity')
        ids.add(key)
        for x, limit in zip(values, (15,1,10**9,10**9,1,10**9,10**9)):
            if type(x) is not int or not 0 <= x <= limit:
                raise ValueError('domain')
    return {fingerprint(k) for k in ids}


def gate(rows, parent, candidate, attempt):
    support = [0]*16
    wins = 0
    for _, i, a, t, m, b, u, n in rows:
        if not ((parent ^ candidate) >> i & 1):
            continue
        support[i] += 1
        if parent >> i & 1:
            a,t,m,b,u,n = b,u,n,a,t,m
        if b < a or u > t or n > m:
            return 'regression'
        wins += b-a
    if any((parent ^ candidate) >> i & 1 and support[i] < 30 for i in range(16)):
        return 'coverage'
    if wins <= math.sqrt(2*len(rows)*math.log(100*attempt*(attempt+1))):
        return 'weak'
    return 'accept'


def adjudicate(db, request, train, hidden, signer):
    if set(request) != {'parent','candidate','train','head'}:
        raise ValueError('schema')
    parent, candidate = request['parent'], request['candidate']
    if any(type(v) is not int or not 0 <= v <= 65535 for v in (parent,candidate)):
        raise ValueError('mask')
    ids, sealed = inspect(train), inspect(hidden)
    if ids & sealed or fingerprint(train) != request['train']:
        raise ValueError('contaminated split')
    db.execute('CREATE TABLE IF NOT EXISTS ledger(seq INTEGER PRIMARY KEY, packet TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS used(id TEXT PRIMARY KEY)')
    with db:
        db.execute('BEGIN IMMEDIATE')
        last = db.execute('SELECT packet FROM ledger ORDER BY seq DESC LIMIT 1').fetchone()
        prior = json.loads(last[0]) if last else {}
        if request['head'] != fingerprint(prior) or parent != prior.get('body',{}).get('active',0):
            raise ValueError('stale proposal')
        seq = prior.get('body',{}).get('seq',0)+1
        db.executemany('INSERT INTO used VALUES(?)', ((i,) for i in ids | sealed))
        reason = gate(hidden,parent,candidate,seq)
        body = dict(request, seq=seq, reason=reason, hold=fingerprint(hidden),
                    active=candidate if reason == 'accept' else parent)
        packet = seal('policy',body,signer)
        db.execute('INSERT INTO ledger VALUES(?,?)',(seq,json.dumps(packet)))
    return packet


if __name__ == '__main__':
    from isolation import confine
    confine()
    parser = argparse.ArgumentParser()
    for arg in ('database','request','train','hold','key'):
        parser.add_argument(arg)
    args = parser.parse_args()
    data = []
    for path, limit in zip((args.request,args.train,args.hold),(4096,32 << 20,32 << 20)):
        with Path(path).open("rb") as stream:
            raw = stream.read(limit+1)
        if len(raw) > limit:
            raise ValueError("input limit")
        data.append(json.loads(raw))
    print(json.dumps(adjudicate(sqlite3.connect(args.database),*data,args.key)))
