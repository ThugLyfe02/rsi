"""One independent SQLite database per training epoch. Never ingest holdout here."""
import json
import os
import sqlite3
import sys
import time
from telemetry import record, snapshot


def step(client, db, stream):
    db.execute('CREATE TABLE IF NOT EXISTS offsets(stream TEXT PRIMARY KEY, cursor TEXT)')
    cursor = db.execute('SELECT cursor FROM offsets WHERE stream=?',(stream,)).fetchone()
    batches = client.xread({stream: cursor[0] if cursor else '0-0'},count=64,block=2000)
    if not batches:
        return 0
    for index, fields in batches[0][1]:
        try:
            record(db,fields.get(b'json',b''))
        except (ValueError,RecursionError):
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS quarantine(stream TEXT, cursor TEXT, PRIMARY KEY(stream,cursor))')
                db.execute('INSERT OR IGNORE INTO quarantine VALUES(?,?)',(stream,index))
        with db:
            db.execute('INSERT OR REPLACE INTO offsets VALUES(?,?)',(stream,index))
    return len(batches[0][1])


if __name__ == '__main__':
    mode, path = sys.argv[1:]
    db = sqlite3.connect(path)
    if mode == 'snapshot':
        print(json.dumps(snapshot(db)))
    elif mode == 'listen':
        import redis
        client = redis.Redis.from_url(os.environ['REDIS_URL'],socket_timeout=8,socket_connect_timeout=3)
        delay = 1
        while True:
            try:
                step(client,db,'rsi:training')
                delay = 1
            except (redis.ConnectionError,redis.TimeoutError):
                time.sleep(delay)
                delay = min(60,delay*2)
    else:
        raise ValueError('mode')
