"""Unprivileged proposal generator and separate pinned-key shadow importer."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from factory import validate
from trust import authenticate, fingerprint


def tip(db):
    db.execute('CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, receipt TEXT)')
    row = db.execute('SELECT receipt FROM history ORDER BY id DESC LIMIT 1').fetchone()
    if not row:
        return 0,0,fingerprint({})
    record = json.loads(row[0])
    return record['active'],record['seq'],fingerprint(record['packet'])


def propose(db, rows):
    validate(rows)
    parent,_,head = tip(db)
    payload = str(parent)+'\n'+''.join(' '.join(map(str,r[1:]))+'\n' for r in rows)
    raw = subprocess.check_output([str(Path(__file__).resolve().parent/'engine/target/release/rsi-evolve')],input=payload.encode(),
                                  timeout=10,env={})
    result = json.loads(raw)
    if result['version'] != 1:
        raise ValueError('protocol')
    return dict(head=head,parent=parent,candidate=result['candidate'],train=fingerprint(rows))


def apply(db, packet, public):
    body = authenticate('policy',packet,public)
    with db:
        db.execute('BEGIN IMMEDIATE')
        parent,seq,head = tip(db)
        if fingerprint(packet) == head:
            return parent
        if body['head'] != head or body['seq'] != seq+1 or body['parent'] != parent:
            raise ValueError('fork or gap')
        active = body['candidate'] if body['reason'] == 'accept' else parent
        if active != body['active'] or type(active) is not int or not 0 <= active <= 65535:
            raise ValueError('bad transition')
        record = dict(active=active,seq=seq+1,packet=packet)
        db.execute('INSERT INTO history VALUES(?,?)',(seq+1,json.dumps(record)))
    return active


if __name__ == '__main__':
    op, database, source, *extra = sys.argv[1:]
    data = json.loads(Path(source).read_bytes())
    conn = sqlite3.connect(database)
    if op == 'propose':
        print(json.dumps(propose(conn,data)))
    elif op == 'apply':
        print(apply(conn,data,*extra))
    else:
        raise ValueError('operation')
