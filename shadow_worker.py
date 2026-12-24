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
        except BaseException:
            if hasattr(self,'db'):
                self.db.close()
            self.lock.close()
            raise
        self.jobs={'fills':lambda:poll_fills(self.db,cfg,fetch),
                   'chat':lambda:poll_chat(self.db,cfg,parse,fetch)}
        for kind in ('stocks','options'):
            if cfg[kind]:
                self.jobs[kind]=lambda kind=kind:quotes(self.db,cfg,kind,fetch)
        self.health={k:dict(next_due=0,failures=0,error='starting') for k in self.jobs}
        self.last_book=None
        self.last_report=None

    def close(self):
        self.db.close()
        self.lock.close()

    def tick(self,now):
        changed=False
        for name,job in self.jobs.items():
            h=self.health[name]
            if now<h['next_due']:
                continue
            try:
                count=job()
                changed |= name in ('fills','chat') and count>0
                backlog=count==100 and name in ('fills','chat')
                h.update(last_ok=now,error='backlog' if backlog else None,failures=0,
                         next_due=now+(2 if backlog else 15),records=count)
            except (sqlite3.DatabaseError,MemoryError):
                raise
            except Exception as exc:
                h['failures']+=1
                wait=min(300,5*2**min(h['failures'],6))
                if getattr(exc,'code',None)==429:
                    try:
                        wait=max(wait,float(exc.headers.get('Retry-After',60)))
                    except (TypeError,ValueError,AttributeError):
                        wait=max(wait,60)
                h.update(error=type(exc).__name__,next_due=now+wait)
        if changed:
            self.last_report=None
        blocked=any(self.health[k]['error'] or now-self.health[k].get('last_ok',0)>60
                    for k in ('chat','fills'))
        report={'status':'pending','strategies':{}}
        if not blocked:
            try:
                book=self.book.read_bytes()
                if self.last_report is None or book!=self.last_book:
                    self.last_report=accounting(self.db,json.loads(book))
                    self.last_book=book
                report=self.last_report
            except (ValueError,KeyError,OSError,ArithmeticError,TypeError):
                report={'status':'journal_invalid','strategies':{}}
        degraded=any(h['error'] for h in self.health.values()) or report['status'] not in ('paper_only','no_fills')
        result=dict(heartbeat=now,shadow=True,feeds=self.health,report=report,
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
            status=worker.tick(int(time.time()))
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
