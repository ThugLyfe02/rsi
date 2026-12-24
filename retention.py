"""Bounded, local training memory. Only accept disjoint epochs from a single domain."""
import json
import sqlite3
import sys
from pathlib import Path
from factory import validate
from trust import fingerprint


def priority(row):
    _,_,a,t,m,b,u,n = row
    return (abs(a-b),abs(m-n),abs(t-u),fingerprint(row))


def remember(db, rows, domain):
    validate(rows)
    if not domain or len(domain)>128:
        raise ValueError('domain')
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS epochs(domain TEXT, digest TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE IF NOT EXISTS seen_ids(digest TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE IF NOT EXISTS cases(bucket INTEGER, sample TEXT)')
        if db.execute('SELECT 1 FROM epochs WHERE domain<>?',(domain,)).fetchone():
            raise ValueError('domain mismatch')
        digest = fingerprint(rows)
        if db.execute('SELECT 1 FROM epochs WHERE digest=?',(digest,)).fetchone():
            return digest
        db.executemany('INSERT INTO seen_ids VALUES (?)',((fingerprint(r[0]),) for r in rows))
        buckets = [[] for _ in range(16)]
        for raw, in db.execute('SELECT sample FROM cases'):
            row = json.loads(raw)
            buckets[row[1]].append(row)
        for row in rows:
            buckets[row[1]].append(row)
        db.execute('DELETE FROM cases')
        for i,group in enumerate(buckets):
            # Preserve a deterministic bottom-hash sample plus high-disagreement examples.
            random_half = sorted(group,key=lambda row:fingerprint(row[0]))[:128]
            hard_half = sorted(group,key=priority,reverse=True)[:128]
            unique = {row[0]:row for row in random_half+hard_half}
            db.executemany('INSERT INTO cases VALUES (?,?)',
                           ((i,json.dumps(unique[k])) for k in sorted(unique)))
        db.execute('INSERT INTO epochs VALUES (?,?)',(domain,digest))
    return digest


def export(db, domain):
    if not db.execute('SELECT 1 FROM epochs WHERE domain=?',(domain,)).fetchone():
        raise ValueError('unknown domain')
    rows = [json.loads(r[0]) for r in db.execute('SELECT sample FROM cases ORDER BY bucket,sample')]
    validate(rows)
    return rows


if __name__ == '__main__':
    path,domain,*files = sys.argv[1:]
    conn = sqlite3.connect(path)
    for file in files:
        remember(conn,json.loads(Path(file).read_bytes()),domain)
    print(json.dumps(export(conn,domain)))
