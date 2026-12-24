"""Join paired JSONL observations from independent shadow workers."""
import json
import sys
from factory import validate


def join(lines):
    pairs = {}
    for line in lines:
        if len(line) > 4096:
            raise ValueError('oversized observation')
        event = json.loads(line)
        if type(event) is not dict or set(event) != {'id','bucket','route','success','tokens','ms'}:
            raise ValueError('schema')
        key, bucket, route = event['id'],event['bucket'],event['route']
        values = [event[k] for k in ('success','tokens','ms')]
        validate([[key,bucket,*values,*values]])
        if route not in ('primary','secondary'):
            raise ValueError('route')
        pair = pairs.setdefault(key,{'bucket':bucket})
        if len(pairs) > 100000 or pair['bucket'] != bucket or pair.get(route,values) != values:
            raise ValueError('conflict or limit')
        pair[route] = values
    if not pairs or any(len(p) != 3 for p in pairs.values()):
        raise ValueError('incomplete pairs')
    return [[k,p['bucket'],*p['primary'],*p['secondary']] for k,p in sorted(pairs.items())]


if __name__ == '__main__':
    print(json.dumps(join(sys.stdin)))


def record(db, payload):
    """Persist one observation. Exact redelivery is safe after a lost acknowledgement."""
    if len(payload) > 4096:
        raise ValueError('size')
    event = json.loads(payload)
    if type(event) is not dict or set(event) != {'id','bucket','route','success','tokens','ms'}:
        raise ValueError('schema')
    key,bucket,route = event['id'],event['bucket'],event['route']
    values = [event[k] for k in ('success','tokens','ms')]
    validate([[key,bucket,*values,*values]])
    if route not in ('primary','secondary'):
        raise ValueError('route')
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS observations(id TEXT PRIMARY KEY, bucket INTEGER, primary_metrics TEXT, secondary_metrics TEXT)')
        db.execute('INSERT OR IGNORE INTO observations(id,bucket) VALUES (?,?)',(key,bucket))
        b,left,right = db.execute('SELECT bucket,primary_metrics,secondary_metrics FROM observations WHERE id=?',(key,)).fetchone()
        encoded = json.dumps(values)
        primary = route == 'primary'
        existing = left if primary else right
        if b != bucket or existing not in (None,encoded):
            raise ValueError('conflicting observation')
        left,right = (encoded,right) if primary else (left,encoded)
        db.execute('UPDATE observations SET primary_metrics=?,secondary_metrics=? WHERE id=?',(left,right,key))
    return bool(left and right)


def snapshot(db):
    rows = db.execute('SELECT id,bucket,primary_metrics,secondary_metrics FROM observations WHERE primary_metrics IS NOT NULL AND secondary_metrics IS NOT NULL ORDER BY id LIMIT 100001')
    paired = [[key,b,*json.loads(left),*json.loads(right)] for key,b,left,right in rows]
    validate(paired)
    return paired
