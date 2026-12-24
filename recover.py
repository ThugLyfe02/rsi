"""Restore a fresh policy DB from a signed JSONL archive and an external checkpoint."""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from native import apply, tip


def restore(archive, public, checkpoint, destination):
    destination = Path(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        staging = Path(directory)/'policies.db'
        db = sqlite3.connect(staging)
        try:
            with Path(archive).open() as lines:
                for seq, line in enumerate(lines,1):
                    packet = json.loads(line)
                    if packet['body']['seq'] != seq:
                        raise ValueError('missing or duplicated receipt')
                    apply(db,packet,public)
            _, count, digest = tip(db)
            if count == 0 or digest != checkpoint:
                raise ValueError('checkpoint mismatch')
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('integrity failure')
        finally:
            db.close()
        os.link(staging,destination)


if __name__ == '__main__':
    restore(*sys.argv[1:])
