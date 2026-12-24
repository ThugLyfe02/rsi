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
