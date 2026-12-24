"""Recoverable file exchange between private benchmark nodes. Never copies raw rows."""
import argparse
import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from cryptography.exceptions import InvalidSignature

from benchmark import collect, export, label, summary
from trust import canonical


def publish(db, directory, key):
    # Recover from interruption by filling missing files, without overwriting a fork.
    count = 0
    for epoch, in db.execute('SELECT epoch FROM rounds ORDER BY epoch'):
        packet = export(db,epoch,key)
        folder = Path(directory)/label(packet['body']['system'])
        folder.mkdir(parents=True,exist_ok=True)
        path = folder/f'{epoch}.json'
        data = canonical(packet)
        if path.exists():
            if path.read_bytes()!=data:
                raise ValueError('outbox conflict')
            continue
        with tempfile.NamedTemporaryFile(dir=folder) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name,path)
        count += 1
    return count


def sync(db, directory, registry):
    """Contiguous per-system cursors. An invalid feed cannot stall the other feeds."""
    errors = {}
    db.execute('CREATE TABLE IF NOT EXISTS feed(source TEXT, epoch INTEGER, packet TEXT, PRIMARY KEY(source,epoch))')
    for name in registry:
        folder = Path(directory)/label(name)
        epoch = db.execute('SELECT coalesce(max(epoch),0)+1 FROM feed WHERE source=?',(name,)).fetchone()[0]
        for i in range(epoch,epoch+128):
            path = folder/f'{i}.json'
            if not path.exists():
                if (folder/f'{i+1}.json').exists():
                    errors[name] = dict(epoch=i,error='gap')
                break
            try:
                with path.open('rb') as stream:
                    data = stream.read(8193)
                if len(data)>8192:
                    raise ValueError('oversize')
                packet = json.loads(data)
                if packet['body']['system'] != name or packet['body']['epoch'] != i:
                    raise ValueError('address mismatch')
                collect(db,packet,registry)
            except (OSError,ValueError,TypeError,KeyError,IndexError,RecursionError,InvalidSignature) as exc:
                errors[name] = dict(epoch=i,error=type(exc).__name__)
                break
    return dict(systems=summary(db),blocked=errors)



if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=['publish','sync'])
    parser.add_argument('database')
    parser.add_argument('folder')
    parser.add_argument('key_or_registry')
    parser.add_argument('--watch',action='store_true')
    args = parser.parse_args()
    db = sqlite3.connect(args.database)
    while True:
        if args.mode == 'publish':
            result = publish(db,args.folder,args.key_or_registry)
        else:
            result = sync(db,args.folder,json.loads(Path(args.key_or_registry).read_bytes()))
        print(json.dumps(result),flush=True)
        if not args.watch:
            break
        time.sleep(30)
