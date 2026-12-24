"""Run with only the installed package on the application search path."""
import sqlite3
from pathlib import Path
import sys
sys.path.insert(0,str(Path(sys.prefix)/'share/rsi'))
from factory import demo
from benchmark import ingest
from native import tip
from portfolio import campaign
from bridge import route
from trust import fingerprint

db = sqlite3.connect(':memory:')
tip(db)
decision = campaign(db,demo('train',255),demo('ref',255),None,fingerprint({}),512,4)
if decision['request']['candidate']!=15 or not route(15,0) or route(15,4):
    raise RuntimeError('installed native optimizer or component mismatch')
for epoch in range(1,4):
    report = ingest(db,'fixture','v1',epoch,demo(str(epoch),255))
if report['champion']!=15:
    raise RuntimeError('installed benchmark did not advance')
