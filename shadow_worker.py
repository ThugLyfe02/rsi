"""Single-node private worker. Structured local status only, no network listener."""
import argparse
from contextlib import closing
import fcntl
import json
import os
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

from paper_shadow import accounting, initialize, poll_chat, poll_fills, quotes, get
from scorpion_paper import parser
from intelligence import reconcile, monitor, evaluate, summarize, economic_checkpoint, audit_cases


def replace(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(data,sort_keys=True,allow_nan=False).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name,path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def notify(message):
    address=os.getenv('NOTIFY_SOCKET')
    if address:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as channel:
            channel.sendto(message.encode(),address.replace('@','\0',1) if address.startswith('@') else address)


def backup(db,folder,day):
    target=folder/f'ledger-{day}.sqlite'
    if target.exists():
        return
    stage=folder/'snapshot.partial'
    stage.unlink(missing_ok=True)
    with closing(sqlite3.connect(stage)) as copy:
        db.backup(copy)
        if copy.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
            raise RuntimeError('snapshot integrity')
    os.replace(stage,target)
    for old in sorted(folder.glob('ledger-????????.sqlite'))[:-7]:
        old.unlink()


class Worker:
    def __init__(self,folder,cfg,parse,book,fetch=get):
        self.folder,self.cfg,self.book=folder,cfg,book
        self.lock=(folder/'worker.lock').open('a')
        try:
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.db=sqlite3.connect(folder/'ledger.db')
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            if self.db.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
                raise RuntimeError('ledger integrity')
            initialize(self.db,cfg)
            audit_cases(self.db)
        except BaseException:
            if hasattr(self,'db'):
                self.db.close()
            self.lock.close()
            raise
        self.jobs={'fills':lambda:poll_fills(self.db,cfg,fetch),
                   'positions':lambda:reconcile(self.db,fetch),
                   'chat':lambda:poll_chat(self.db,cfg,parse,fetch)}
        for kind in ('stocks','options'):
            if cfg[kind]:
                self.jobs[kind]=lambda kind=kind:quotes(self.db,cfg,kind,fetch)
        self.health={k:dict(next_due=0,failures=0,error='starting') for k in self.jobs}
        self.db.execute('CREATE TABLE IF NOT EXISTS recovery(feed TEXT PRIMARY KEY, failures INTEGER, quarantine INTEGER, retry INTEGER)')
        for name,failures,quarantine,retry in self.db.execute('SELECT * FROM recovery'):
            if name in self.health and failures:
                self.health[name].update(failures=failures,quarantine=bool(quarantine),
                                         next_due=min(retry,int(time.time())+300))
            elif name in self.health and quarantine:
                self.health[name]['quarantine']=True
        self.research={}
        self.last_evaluation=0
        self.last_book=None
        self.last_report=None

    def close(self):
        self.db.close()
        self.lock.close()

    def tick(self,now,clock=None):
        changed=False
        for name,job in self.jobs.items():
            h=self.health[name]
            if now<h['next_due']:
                continue
            h['attempt']=now
            try:
                count=job()
                h['streak']=h.get('streak',0)+1
                recovering=h.get('quarantine',False) and h['streak']<3
                h['quarantine']=recovering
                changed |= name in ('fills','chat') and count>0
                backlog=count==100 and name in ('fills','chat')
                h.update(last_ok=now,error='backlog' if backlog else ('recovering' if recovering else None),failures=0,
                         next_due=now+(2 if backlog else 15),records=count)
            except (sqlite3.DatabaseError,MemoryError):
                raise
            except Exception as exc:
                h['streak']=0
                h['failures']+=1
                h['quarantine']=h.get('quarantine',False) or h['failures']>=3
                wait=min(300,5*2**min(h['failures'],6))
                if getattr(exc,'code',None)==429:
                    try:
                        wait=max(wait,float(exc.headers.get('Retry-After',60)))
                    except (TypeError,ValueError,AttributeError):
                        wait=max(wait,60)
                h.update(error=type(exc).__name__,next_due=now+wait)
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO recovery VALUES(?,?,?,?)',
                    (name,h['failures'],int(h['quarantine']),h['next_due']))
        if changed:
            self.last_report=None
        incidents=monitor(self.db,self.health,now)
        blocked=any(self.health[k]['error'] or now-self.health[k].get('last_ok',0)>60
                    for k in ('chat','fills','positions')) or (self.health['positions'].get('last_ok',0)<self.health['fills'].get('last_ok',0))
        report={'status':'pending','strategies':{}}
        if not blocked:
            try:
                book=self.book.read_bytes()
                journal=json.loads(book)
                if not isinstance(journal,dict):
                    raise ValueError('invalid journal')
                if changed or book!=self.last_book or now-self.last_evaluation>=30:
                    # Bind to the time after all requests and the book read.
                    registered=max(now,clock()) if clock else now
                    evaluate(self.db,journal,registered)
                    self.research=summarize(self.db)
                    self.last_evaluation=now
                if self.last_report is None or book!=self.last_book:
                    self.last_report=accounting(self.db,journal)
                    self.last_book=book
                report=self.last_report
            except (ValueError,KeyError,OSError,ArithmeticError,TypeError):
                report={'status':'journal_invalid','strategies':{}}
        degraded=any(h['error'] for h in self.health.values()) or report['status'] not in ('paper_only','no_fills')
        usable=self.research if not blocked and report['status']!='journal_invalid' else {}
        head=economic_checkpoint(self.db,report,usable,now)
        result=dict(economic_head=head,heartbeat=now,shadow=True,feeds=self.health,report=report,
                    incidents=incidents,research=usable,
                    state='degraded' if degraded else 'polling')
        replace(self.folder/'status.json',result)
        return result


def main():
    p=argparse.ArgumentParser()
    p.add_argument('mff',type=Path)
    p.add_argument('config',type=Path)
    p.add_argument('book',type=Path)
    p.add_argument('state',type=Path)
    args=p.parse_args()
    os.umask(0o077)
    cfg=json.loads(args.config.read_bytes())
    read,channel=parser(args.mff)
    if cfg['channel']!=channel or not (cfg['stocks'] or cfg['options']):
        raise ValueError('scope')
    for name in ('APCA_API_KEY_ID','APCA_API_SECRET_KEY','SCORPION_DISCORD_BOT_TOKEN'):
        value=(Path(os.environ['CREDENTIALS_DIRECTORY'])/name).read_text().strip()
        if not value:
            raise ValueError('credential unavailable')
        os.environ[name]=value
    worker=Worker(args.state,cfg,read,args.book)
    stop=threading.Event()
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    try:
        notify('READY=1')
        while not stop.is_set():
            status=worker.tick(int(time.time()),clock=time.time)
            notify('WATCHDOG=1\nSTATUS='+status['state'])
            backup(worker.db,args.state,time.strftime('%Y%m%d',time.gmtime()))
            stop.wait(2)
    finally:
        worker.close()


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('Worker stopped: '+type(exc).__name__,file=sys.stderr)
        sys.exit(1)
