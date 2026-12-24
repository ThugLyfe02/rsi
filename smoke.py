import json
import subprocess

cmd = ['target/debug/rsi-host', 'target/wasm32-wasip2/release/router.wasm']
frames = [dict(version=1, policy=p, bucket=b)
          for p in (0, 65535, 21845, 32768) for b in range(16)]
data = ''.join(json.dumps(f)+'\n' for f in frames)
out = subprocess.check_output(cmd, input=data.encode(), timeout=30)
assert list(map(json.loads, out.splitlines())) == [
    dict(version=1, shadow=True, secondary=bool(f['policy'] & (1 << f['bucket'])))
    for f in frames]
for bad in [b'\xff', b'{}', b'x'*513, data.splitlines()[0].replace('"bucket": 0','"bucket": 16').encode()]:
    assert subprocess.run(cmd, input=bad, timeout=10).returncode != 0

# Exercise the production subprocess boundary, including policy lookup.
import sqlite3
from bridge import respond
from factory import demo, evolve

db = sqlite3.connect(':memory:')
evolve(db, demo('train',255), demo('hold',255))
for bucket in (0, 7, 8, 15):
    payload = json.dumps(dict(version=1, type='TaskRequest', id=str(bucket),
                              bucket=bucket, legacy=False))
    answer = json.loads(respond(db, payload))
    assert answer['secondary'] == (bucket < 8)
db.close()
