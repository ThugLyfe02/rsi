"""Run only against the fresh ephemeral CI Redis service."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
import redis
from factory import demo, evolve


def smoke():
    url = 'redis://localhost:6379/15'
    client = redis.Redis.from_url(url,socket_timeout=15)
    if client.dbsize():
        raise RuntimeError('expected empty test database')
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/'shadow.db'
        db = sqlite3.connect(path)
        evolve(db,demo('train',255),demo('hold',255))
        db.close()
        from live import step
        from telemetry import snapshot
        obs = sqlite3.connect(":memory:")
        for route in ("primary","secondary"):
            client.xadd("rsi:training", {"json":json.dumps(dict(id="x",bucket=1,route=route,success=1,tokens=4,ms=3))})
        if step(client,obs,"rsi:training") != 2 or snapshot(obs) != [["x",1,1,4,3,1,4,3]]:
            raise RuntimeError("training ingestion")
        obs.close()
        env = dict(os.environ,REDIS_URL=url,RSI_DB=str(path))
        worker = subprocess.Popen([sys.executable,'bridge.py'],env=env)
        try:
            request = dict(version=1,type='TaskRequest',id='one',bucket=0,legacy=False)
            cursor = '0-0'
            for event, kind in [(request,'ActionResult'),(request,'ActionResult'),
                                (dict(request,bucket=9),'Rejected')]:
                source = client.xadd('rsi:requests',{'json':json.dumps(event)})
                batches = client.xread({'rsi:results':cursor},count=1,block=10000)
                if not batches:
                    raise TimeoutError('worker unavailable')
                cursor, fields = batches[0][1][0]
                result = json.loads(fields[b'json'])
                if result['type'] != kind or fields[b'source'] != source or not result['shadow']:
                    raise ValueError('response mismatch')
                if kind == 'ActionResult' and not result['secondary']:
                    raise ValueError('wrong route')
            if sqlite3.connect(path).execute('SELECT count(*) FROM replies').fetchone() != (1,):
                raise ValueError('duplicate observation')
        finally:
            worker.terminate()
            worker.wait(timeout=10)


if __name__ == '__main__':
    smoke()
