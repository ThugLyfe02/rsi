"""Offline shadow policy evolution. Standard library only."""
import argparse
import hashlib
import json
import math
import random
import sqlite3
from collections import Counter
from pathlib import Path


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def validate(rows):
    if type(rows) is not list or not 1 <= len(rows) <= 100000:
        raise ValueError('batch size')
    ids = set()
    for row in rows:
        if type(row) is not list or len(row) != 8:
            raise ValueError('row shape')
        key, bucket, *metrics = row
        if type(key) is not str or not 1 <= len(key) <= 128 or key in ids:
            raise ValueError('duplicate or invalid id')
        ids.add(key)
        if type(bucket) is not int or not 0 <= bucket < 16:
            raise ValueError('bucket')
        for i, x in enumerate(metrics):
            if type(x) is not int or not 0 <= x <= (1 if i % 3 == 0 else 10**9):
                raise ValueError('metric')
    return ids


def metrics(row, mask):
    offset = 2 + 3 * ((mask >> row[1]) & 1)
    return row[offset:offset+3]


def energy_table(rows):
    # Energy difference from selecting the secondary route in each bucket.
    delta = [0.002] * 16
    for row in rows:
        a, b, c = row[2:5]
        x, y, z = row[5:]
        delta[row[1]] += (a-x + .01*math.log((1+y)/(1+b))
                          + .01*math.log((1+z)/(1+c))) / len(rows)
    return delta


def search(rows, parent, seed):
    rng = random.Random(seed)
    delta = energy_table(rows)
    replicas = [parent] * 8
    archive = {}

    def record(mask):
        cell = (mask.bit_count(), (parent ^ mask).bit_count())
        score = sum(d for i, d in enumerate(delta) if mask >> i & 1)
        archive[cell] = min(archive.get(cell, (math.inf, 0)), (score, mask))

    record(parent)
    for step in range(100):
        beta = 4 * 64**(step/99)
        field = 2 * .0001**(step/99)
        coupling = -.5 * math.log(math.tanh(beta * field / len(replicas)))
        for j, mask in enumerate(replicas):
            i = rng.randrange(16)
            bit = 1 << i
            spin = 1 if mask & bit else -1
            neighbors = sum(1 if replicas[k % 8] & bit else -1 for k in (j-1, j+1))
            change = -spin * beta * delta[i] / 8 + 2 * coupling * spin * neighbors
            if change <= 0 or rng.random() < math.exp(-change):
                replicas[j] ^= bit
            record(replicas[j])
    # Exact baseline for this separable objective. No quantum advantage assumed.
    optimum = sum(1 << i for i, d in enumerate(delta) if d < 0)
    sampled = min(archive.values())[1]
    record(optimum)
    return min(archive.values())[1], sampled, len(archive)


def verify(rows, parent, candidate, attempt):
    counts = Counter()
    wins = 0
    for row in rows:
        old = metrics(row, parent)
        new = metrics(row, candidate)
        counts[row[1]] += 1
        if new[0] < old[0] or new[1] > old[1] or new[2] > old[2]:
            return dict(pass_gate=False, reason='regression', counterexample=row)
        wins += new[0] - old[0]
    # One-sided Hoeffding for paired differences in [-1,1], alpha spending.
    radius = math.sqrt(2 * math.log(100 * attempt * (attempt+1)) / len(rows))
    covered = all(counts[i] >= 30 for i in range(16) if (candidate ^ parent) >> i & 1)
    passed = covered and wins / len(rows) > radius
    return dict(pass_gate=passed, wins=wins, n=len(rows), radius=radius,
                reason='gain' if passed else 'insufficient coverage or gain')


def evolve(db, train=None, hold=None, rollback=False):
    db.execute('CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, receipt TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY)')
    with db:
        db.execute('BEGIN IMMEDIATE')
        last = db.execute('SELECT id, receipt FROM history ORDER BY id DESC LIMIT 1').fetchone()
        prior = json.loads(last[1]) if last else {}
        parent = prior.get('active', 0)
        attempt = last[0]+1 if last else 1
        event = dict(id=attempt, previous=digest(prior), parent=parent)
        if rollback:
            if prior.get('action') != 'accept':
                raise ValueError('only latest acceptance can be undone')
            event.update(action='rollback', active=prior['parent'])
        else:
            ids = validate(train)
            hidden = validate(hold)
            if ids & hidden:
                raise ValueError('split overlap')
            db.executemany('INSERT INTO seen VALUES(?)', ((digest(k),) for k in ids | hidden))
            seed = int(digest(train)[:16], 16)
            candidate, sampled, cells = search(train, parent, seed)
            verdict = verify(hold, parent, candidate, attempt)
            passed = verdict['pass_gate']
            event.update(train=digest(train), hold=digest(hold), candidate=candidate,
                         sampled=sampled, cells=cells, verdict=verdict,
                         action='accept' if passed else 'reject',
                         active=candidate if passed else parent)
        db.execute('INSERT INTO history VALUES(?,?)', (attempt, json.dumps(event)))
    return event


def demo(prefix, mask):
    return [[f'{prefix}-{i}', i%16, 0, 100, 20, mask >> (i%16) & 1, 80, 15]
            for i in range(4096)]


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('database')
    parser.add_argument('mode', choices=['demo','run','rollback','status'])
    parser.add_argument('files', nargs='*')
    args = parser.parse_args()
    conn = sqlite3.connect(args.database)
    if args.mode == 'demo':
        if args.database != ':memory:':
            parser.error('demo requires :memory:')
        for j, m in enumerate([255,65535]):
            print(json.dumps(evolve(conn, demo(f't{j}',m), demo(f'h{j}',m))))
    elif args.mode == 'run' and len(args.files) == 2:
        print(json.dumps(evolve(conn, *(json.loads(Path(p).read_bytes()) for p in args.files))))
    elif args.mode == 'rollback':
        print(json.dumps(evolve(conn, rollback=True)))
    elif args.mode == 'status':
        for receipt, in conn.execute('SELECT receipt FROM history ORDER BY id'):
            print(receipt)
    else:
        parser.error('run requires train.json hold.json')
