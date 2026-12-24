"""Exercise installed worker against a closed offline provider fixture."""
import json
import sys
import tempfile
from pathlib import Path
sys.path.insert(0,'/opt/scorpion/current')
from shadow_worker import Worker, parser
from paper_shadow import CHAT, PAPER, DATA


def verify():
    read,channel=parser(Path('/opt/scorpion/current/mff'))
    start='2026-01-01T15:00:00Z'
    config=dict(channel=channel,author='1',after_message='2',start=start,
                account='fixture',options=[],stocks=['QQQ'])
    def fetch(url,params):
        if url.startswith(CHAT):
            return [] if params['after']=='3' else [dict(id='3',channel_id=channel,
                timestamp=start,author={'id':'1'},content='CALL TICKER QQQ STRIKE $500 Exp 2026-12-31 Current BID Price $1.00')]
        if url==PAPER+'positions':
            return []
        if url==PAPER+'account':
            return {'id':'fixture'}
        if url==PAPER+'account/activities/FILL':
            if 'page_token' in params:
                return []
            return [dict(id=str(i),order_id=str(i),activity_type='FILL',price=price,
                         side=side,qty='1',symbol='QQQ261231C00500000',
                         transaction_time=f'2026-01-01T15:0{i}:00Z')
                    for i,(side,price) in enumerate([('buy','1'),('sell','2')])]
        if url==DATA+'v2/stocks/quotes/latest':
            import datetime as dt
            return dict(quotes=dict(QQQ=dict(bp=499,ap=500,t=dt.datetime.now(dt.timezone.utc).isoformat())))
        raise AssertionError('unexpected request')
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        book=folder/'book.json'
        orders={str(i):dict(signal='3',strategy='fixture',symbol='QQQ261231C00500000',
                   underlying='QQQ',multiplier=100,side=side) for i,side in enumerate(('buy','sell'))}
        book.write_text(json.dumps(dict(orders=orders,flat_at_start=True,complete=True,
                                       fees_by_activity={'0':'0.50','1':'0.50'})))
        for now in (100,200):
            worker=Worker(folder,config,read,book,fetch)
            try:
                status=worker.tick(now)
                if status['state']!='polling' or float(status['report']['strategies']['fixture']['realized_usd'])!=99:
                    raise RuntimeError('offline qualification failed')
            finally:
                worker.close()


if __name__=='__main__':
    verify()
