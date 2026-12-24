import json
import sqlite3
import subprocess
import sys
import unittest
from live import step
from telemetry import snapshot


class Tests(unittest.TestCase):
    def test_filter(self):
        subprocess.run([sys.executable, '-c', """
from isolation import confine
import socket
confine()
try:
    socket.socket()
except PermissionError:
    pass
else:
    raise RuntimeError('network enabled')
"""],check=True)

    def test_restart(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        event = dict(id='a',route='primary',bucket=1,success=0,ms=7,tokens=80)
        frames = [event,event,dict(event,ms=5),dict(event,route='secondary',success=1)]
        class Feed:
            def xread(self, streams, **kwargs):
                index = int(streams['train'].split('-')[0])
                if index == len(frames):
                    return []
                return [('train',[(str(index+1)+'-0',{b'json':json.dumps(frames[index])})])]
        for _ in frames:
            self.assertEqual(step(Feed(),db,'train'),1)
        self.assertEqual(step(Feed(),db,'train'),0)
        self.assertEqual(snapshot(db),[['a',1,0,80,7,1,80,7]])
        self.assertEqual(db.execute('SELECT * FROM quarantine').fetchall(),[('train','3-0')])

    def test_reconnect(self):
        from bridge import supervise
        waits = []
        def worker():
            if len(waits) < 8:
                raise ConnectionError()
            return 'recovered'
        self.assertEqual(supervise(worker,(ConnectionError,),waits.append),'recovered')
        self.assertEqual(waits,[1,2,4,8,16,32,60,60])
        with self.assertRaises(ValueError):
            supervise(lambda: int('invalid'),(ConnectionError,),waits.append)
