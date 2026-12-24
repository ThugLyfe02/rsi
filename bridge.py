"""Single Redis Streams shadow consumer. Run with a dedicated, scoped Redis account."""
import json
import os
import sqlite3
import subprocess
import time
from monitor import circuit
from pathlib import Path

HOST = Path(__file__).resolve().parent/'target/debug/rsi-host'
GUEST = Path(__file__).resolve().parent/'target/wasm32-wasip2/release/router.wasm'


def route(policy, bucket):
    frame = dict(version=1, policy=policy, bucket=bucket)
    raw = subprocess.check_output([HOST, GUEST], input=json.dumps(frame).encode(), timeout=5)
    result = json.loads(raw)
    if result != dict(version=1, shadow=True, secondary=bool(policy & (1 << bucket))):
        raise ValueError('component contract')
    return result['secondary']


def respond(db, payload, runner=route):
    if len(payload) > 1024:
        raise ValueError('request size')
    obj = json.loads(payload)
    if type(obj) is not dict or set(obj) != {'version','id','bucket','legacy','type'}:
        raise ValueError('schema')
    key = obj['id']
    if (type(key) is not str or not key.isascii() or not 1 <= len(key) <= 100
            or type(obj['version']) is not int or obj['version'] != 1
            or obj['type'] not in ('TaskRequest','AnomalyEvent')
            or type(obj['bucket']) is not int or not 0 <= obj['bucket'] < 16
            or type(obj['legacy']) is not bool):
        raise ValueError('request')
    canonical = json.dumps(obj, sort_keys=True)
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS replies(key TEXT PRIMARY KEY, request TEXT, response TEXT, generation INTEGER, agree INTEGER)')
        cached = db.execute('SELECT request,response FROM replies WHERE key=?',(key,)).fetchone()
        if cached:
            if cached[0] != canonical:
                raise ValueError('id conflict')
            return cached[1]
        generation, receipt = db.execute('SELECT id,receipt FROM history ORDER BY id DESC LIMIT 1').fetchone()
        policy = json.loads(receipt)['active']
        secondary = runner(policy,obj['bucket'])
        agree = secondary == obj['legacy']
        paused = circuit(db,generation)
        response = json.dumps(dict(version=1, type='ActionResult', id=key, shadow=True,
                                   generation=generation, secondary=obj["legacy"] if paused else secondary, agree=agree, fallback=paused, observed=secondary))
        db.execute('INSERT INTO replies VALUES(?,?,?,?,?)',(key,canonical,response,generation,agree))
        circuit(db,generation)
        return response


def readiness(db, generation):
    count, matches = db.execute('SELECT count(*),sum(agree) FROM replies WHERE generation=?',
                                (generation,)).fetchone()
    return count >= 10000 and matches * 10000 >= count * 9999


def supervise(worker, transient, sleep=time.sleep):
    delay = 1
    while True:
        try:
            return worker()
        except transient:
            sleep(delay)
            delay = min(60,delay*2)


def consume(client, db):
    cursor = client.get('rsi:cursor') or '0-0'
    failures = 0
    while True:
        batches = client.xread({'rsi:requests':cursor}, count=1, block=5000)
        if not batches:
            continue
        index, fields = batches[0][1][0]
        try:
            response = respond(db,fields.get(b'json', b''))
        except ValueError:
            response = json.dumps(dict(version=1, type='Rejected', shadow=True))
        except (OSError, subprocess.SubprocessError):
            failures += 1
            time.sleep(60 if failures >= 3 else 2)
            continue
        failures = 0
        with client.pipeline(transaction=True) as tx:
            tx.xadd('rsi:results', {'json':response, 'source':index})
            tx.set('rsi:cursor',index)
            tx.execute()
        cursor = index
        time.sleep(.05)


if __name__ == '__main__':
    import redis
    path = Path(os.environ['RSI_DB']).resolve(strict=True)
    client = redis.Redis.from_url(os.environ['REDIS_URL'],socket_timeout=10,
                                  socket_connect_timeout=3)
    db = sqlite3.connect(path)
    supervise(lambda: consume(client,db), (redis.ConnectionError,redis.TimeoutError))
