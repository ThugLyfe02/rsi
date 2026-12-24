"""Venue-normalized market-by-price capture. Prices are integer USD micros."""
import argparse
import json
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from arena import integer
from trust import fingerprint

BINARY = Path(__file__).resolve().parent / 'engine/target/release/depth'
MAX_LEVELS = 4096
MAX_TIME = 2**63 - 1
MAX_PRICE = 10**15


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', value):
        raise ValueError('invalid stream name')
    return value


def levels(rows, update=False):
    if not isinstance(rows, list) or len(rows) > MAX_LEVELS:
        raise ValueError('ladder bounds')
    out = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError('bad price level')
        price, size = row
        integer(price, MAX_PRICE, 1)
        integer(size, 10**9, 0 if update else 1)
        if price in out:
            raise ValueError('duplicate price')
        out[price] = size
    return out


def merge(previous, changes, snapshot):
    result = {} if snapshot else dict(previous)
    for price, size in changes.items():
        if size:
            result[price] = size
        elif price in result:
            del result[price]
        else:
            raise ValueError('deleting unknown level')
    if not 1 <= len(result) <= MAX_LEVELS:
        raise ValueError('invalid depth')
    return result


def validate(event):
    required = {'venue', 'symbol', 'session', 'sequence', 'exchange_us',
                'received_us', 'snapshot', 'bids', 'asks'}
    if set(event) != required or type(event['snapshot']) is not bool:
        raise ValueError('event schema')
    for key in ('venue', 'symbol', 'session'):
        label(event[key])
    for key in ('sequence', 'exchange_us', 'received_us'):
        integer(event[key], MAX_TIME, 1)
    if not event['bids'] and not event['asks']:
        raise ValueError('empty update')
    return tuple(levels(event[key], not event['snapshot']) for key in ('bids', 'asks'))


def schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS frames(
      venue TEXT, symbol TEXT, session TEXT, seq INTEGER, received INTEGER,
      exchange INTEGER, evidence TEXT, state TEXT, digest TEXT,
      PRIMARY KEY(venue,symbol,session,seq)
    ) WITHOUT ROWID;
    CREATE INDEX IF NOT EXISTS receive_index
      ON frames(venue,symbol,session,received,seq);
    CREATE TABLE IF NOT EXISTS incidents(
      venue TEXT, symbol TEXT, session TEXT, seq INTEGER,
      received INTEGER, reason TEXT, proof TEXT,
      PRIMARY KEY(venue,symbol,session,seq,proof)
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS suspended(
      venue TEXT, symbol TEXT, session TEXT, high INTEGER, received INTEGER,
      PRIMARY KEY(venue,symbol,session)
    ) WITHOUT ROWID;
    """)


def append(db, event):
    """One transaction per normalized update, including quarantine transitions."""
    key = tuple(label(event[k]) for k in ('venue','symbol','session'))
    seq = integer(event['sequence'], MAX_TIME, 1)
    now = integer(event['received_us'], MAX_TIME, 1)
    proof = fingerprint(event)
    with db:
        db.execute('BEGIN IMMEDIATE')
        last = db.execute(
            'SELECT seq,received,state,digest FROM frames WHERE venue=? AND symbol=? '
            'AND session=? ORDER BY seq DESC LIMIT 1', key).fetchone()
        block = db.execute(
            'SELECT high,received FROM suspended WHERE venue=? AND symbol=? AND session=?',
            key).fetchone()
        if last and seq <= last[0]:
            prior = db.execute(
                'SELECT evidence FROM frames WHERE venue=? AND symbol=? AND session=? AND seq=?',
                (*key, seq)).fetchone()
            if prior and prior[0] == proof:
                return 'duplicate'
        try:
            bid, ask = validate(event)
            if block and (not event['snapshot'] or seq <= block[0] or now < block[1]):
                raise ValueError('snapshot required')
            if last and (seq <= last[0] or now < last[1]):
                raise ValueError('out of order')
            if not event['snapshot'] and (not last or seq != last[0]+1):
                raise ValueError('sequence gap')
            if not 0 <= now-event['exchange_us'] <= 5_000_000:
                raise ValueError('invalid clock')
            old = json.loads(last[2]) if last else {'bids': [], 'asks': []}
            bids = merge(old['bids'], bid, event['snapshot'])
            asks = merge(old['asks'], ask, event['snapshot'])
            if max(bids) >= min(asks):
                raise ValueError('locked or crossed')
        except (TypeError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else 'schema'
            db.execute('INSERT OR IGNORE INTO incidents VALUES(?,?,?,?,?,?,?)',
                       (*key, seq, now, reason, proof))
            db.execute('''INSERT INTO suspended VALUES(?,?,?,?,?)
                       ON CONFLICT(venue,symbol,session) DO UPDATE SET
                       high=max(high,excluded.high), received=max(received,excluded.received)''',
                       (*key, seq, now))
            return 'quarantined'
        state = dict(bids=sorted(bids.items(), reverse=True), asks=sorted(asks.items()))
        parent = last[3] if last else None
        digest = fingerprint([parent, proof, state, now, event['exchange_us'], seq, key])
        db.execute('INSERT INTO frames VALUES(?,?,?,?,?,?,?,?,?)',
                   (*key, seq, now, event['exchange_us'], proof, json.dumps(state), digest))
        db.execute('DELETE FROM suspended WHERE venue=? AND symbol=? AND session=?', key)
    return 'accepted'


def audit(db, key, expected):
    head = None
    rows = db.execute(
        'SELECT seq,received,exchange,evidence,state,digest FROM frames '
        'WHERE venue=? AND symbol=? AND session=? ORDER BY seq', key)
    for seq, received, exchange, proof, state, digest in rows:
        head = fingerprint([head, proof, json.loads(state), received, exchange, seq, key])
        if head != digest:
            raise ValueError('frame chain')
    if not head or head != expected:
        raise ValueError('untrusted head')
    return head


def at(db, key, arrival, age):
    """Last observed state at arrival. No looking ahead to the next book."""
    row = db.execute(
        'SELECT received,exchange,state,digest FROM frames WHERE venue=? AND symbol=? '
        'AND session=? AND received<=? ORDER BY received DESC,seq DESC LIMIT 1',
        (*key, arrival)).fetchone()
    if not row or arrival-row[1] > age:
        raise ValueError('stale or absent')
    bad = db.execute(
        'SELECT 1 FROM incidents WHERE venue=? AND symbol=? AND session=? '
        'AND received BETWEEN ? AND ? LIMIT 1', (*key, row[0], arrival)).fetchone()
    if bad:
        raise ValueError('quarantined interval')
    return json.loads(row[2]), row[3]


def trial(db, request):
    key = tuple(label(request[k]) for k in ('venue','symbol','session'))
    start = integer(request['start_us'], MAX_TIME, 1)
    delay = integer(request['delay_us'], 30_000_000)
    duration = integer(request['duration_us'], 86_400_000_000, 1)
    age = integer(request['max_age_us'], 5_000_000, 1)
    integer(start+duration+delay, MAX_TIME)
    entry, first = at(db, key, start+delay, age)
    exit_book, last = at(db, key, start+duration+delay, age)
    unit = integer(request['multiplier'], 100, 1)
    if unit not in (1, 100):
        raise ValueError('multiplier')
    return dict(size=integer(request['size'], 10**6, 1),
                unit=unit,
                fee=integer(request['fee_micros'], 10**9),
                slip=integer(request['slippage_bps'], 1000),
                asks=entry['asks'],
                bids=exit_book['bids'],
                evidence=fingerprint([request, first, last]))


def reference(row):
    def sweep(book, amount):
        cost = filled = touched = 0
        for price, available in book:
            taken = min(available, amount-filled)
            cost += price*taken
            filled += taken
            touched += 1
            if filled == amount:
                break
        return filled, cost, touched
    qty, buy, a = sweep(row['asks'], row['size'])
    sold, sale, b = sweep(row['bids'], qty)
    if sold < qty:
        return ['open', qty, qty-sold]
    gross = (sale-buy)*row['unit']
    ideal = (row['bids'][0][0]-row['asks'][0][0])*qty*row['unit']
    variable = (sale+buy)*row['unit']*row['slip']
    fees = 2*qty*row['fee'] - (-variable//10000)
    return ['closed', qty, a, b, gross, fees, gross-fees, ideal-gross]


def encode(row):
    fields = [row[name] for name in ('size','unit','fee','slip')]
    for side in ('asks','bids'):
        fields.append(len(row[side]))
        for pair in row[side]:
            fields.extend(pair)
    return ' '.join(map(str, fields))


def replay(rows, verify=False):
    if not 0 < len(rows) <= 100000:
        raise ValueError('batch size')
    raw = '\n'.join(map(encode, rows)).encode()
    if len(raw) > 64*1024**2:
        raise ValueError('split batch')
    result = subprocess.run([str(BINARY)], input=raw, capture_output=True,
                            check=True, timeout=60, env={})
    output = []
    for row, line in zip(rows, result.stdout.decode().splitlines(), strict=True):
        state, *numbers = line.split()
        values = [state, *map(int, numbers)]
        if (state, len(values)) not in (('open',3), ('closed',8)):
            raise ValueError('invalid response')
        if verify and reference(row) != values:
            raise ValueError('native parity')
        output.append(dict(evidence=row['evidence'], settlement=values))
    return output


def ingest(db, source, live=False):
    while True:
        line = source.readline(1024*1024+1)
        if not line:
            return
        if len(line) > 1024*1024 or not line.endswith(b'\n'):
            raise ValueError('framing error')
        event = json.loads(line)
        if live:
            event['received_us'] = time.time_ns()//1000
        yield append(db, event)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['capture','import','replay','audit'])
    parser.add_argument('database', type=Path)
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    if args.command in ('capture','import'):
        db = sqlite3.connect(args.database)
        db.execute('PRAGMA journal_mode=WAL')
        schema(db)
        for status in ingest(db, sys.stdin.buffer, args.command=='capture'):
            print(status, flush=True)
        return
    db = sqlite3.connect(args.database.resolve().as_uri()+'?mode=ro', uri=True)
    db.execute('BEGIN')
    if args.command == 'audit':
        request = json.load(sys.stdin)
        print(audit(db, request['key'], request['expected']))
        return
    batch = []
    for line in sys.stdin:
        batch.append(trial(db, json.loads(line)))
        if len(batch) == 256:
            print(json.dumps(replay(batch, args.verify)))
            batch.clear()
    if batch:
        print(json.dumps(replay(batch, args.verify)))


if __name__ == '__main__':
    main()
