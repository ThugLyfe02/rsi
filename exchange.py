"""Local, pinned, revocable policy directory. No code, credentials or raw telemetry exchanged."""
import json
import re
import sqlite3
import sys
from pathlib import Path
from portfolio import remap, plan
from trust import fingerprint


def rank(registry, train, reference, parent, memory=None):
    if not 1<=len(registry)<=32:
        raise ValueError('registry size')
    cards=[]
    for name,entry in sorted(registry.items()):
        if not re.fullmatch('[a-z0-9_-]{1,48}',name):
            raise ValueError('name')
        if entry.get('enabled') is not True:
            continue
        packet=json.loads(Path(entry['packet']).read_bytes())
        candidate=remap(packet,entry['public'],entry['checkpoint'],entry['mapping'],parent)
        result=plan(train,reference,parent,[candidate],memory=memory)
        cards.append(dict(name=name,donor=entry['checkpoint'],candidate=candidate,
                          supported=result['candidate'],reason=result['reason'],
                          impact=result['impact'],retention=result['retention']))
    cards.sort(key=lambda c:(-c['impact']['net'],-c['impact']['tokens_saved'],c['name']))
    return cards


def record(db,registry,train,reference,parent,memory=None):
    cards=rank(registry,train,reference,parent,memory)
    result=plan(train,reference,parent,[c['supported'] for c in cards] or [parent],memory=memory)
    report=dict(cards=cards,local=result,shadow=True)
    digest=fingerprint(report)
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS assessments(digest TEXT PRIMARY KEY, result TEXT)')
        db.execute('INSERT OR IGNORE INTO assessments VALUES(?,?)',(digest,json.dumps(report)))
    return dict(digest=digest,**report)


if __name__=='__main__':
    db,registry,train,reference,parent,*memory=sys.argv[1:]
    def read(path):
        return json.loads(Path(path).read_bytes())
    print(json.dumps(record(sqlite3.connect(db),read(registry),read(train),read(reference),
                            int(parent),read(memory[0]) if memory else None)))
