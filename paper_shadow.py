"""Private GET-only observation. No order or message submission surface."""
import argparse
from bisect import bisect_right
import datetime as dt
import json
import os
import re
import sqlite3
import statistics
import time
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

PAPER = 'https://paper-api.alpaca.markets/v2/'
DATA = 'https://data.alpaca.markets/'
CHAT = 'https://discord.com/api/v10/channels/'
NY = ZoneInfo('America/New_York')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def get(url, params):
    if url.startswith(CHAT):
        headers = {'Authorization':'Bot '+os.environ['SCORPION_DISCORD_BOT_TOKEN']}
    elif url.startswith((PAPER,DATA)):
        headers = {'APCA-API-KEY-ID':os.environ['APCA_API_KEY_ID'],
                   'APCA-API-SECRET-KEY':os.environ['APCA_API_SECRET_KEY']}
    else:
        raise ValueError('provider')
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(url+('?'+query if query else ''),headers=headers,method='GET')
    with urllib.request.build_opener(NoRedirect()).open(request,timeout=12) as response:
        data = response.read(4000001)
        if len(data)>4000000:
            raise ValueError('oversize')
        return json.loads(data)


def stamp(value):
    t = dt.datetime.fromisoformat(value.replace('Z','+00:00'))
    if not t.tzinfo:
        raise ValueError('timezone')
    return t.astimezone(dt.timezone.utc)


def number(value, allow_zero=False):
    x = D(str(value))
    if not x.is_finite() or x<0 or (not x and not allow_zero) or x>10**12:
        raise ValueError('amount')
    return x


def initialize(db, cfg):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS events(kind TEXT, id TEXT, payload TEXT, PRIMARY KEY(kind,id));
    CREATE INDEX IF NOT EXISTS decision_range ON events(json_extract(payload,'$.registered'))
        WHERE kind='decision';
    CREATE TABLE IF NOT EXISTS cursors(kind TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS health(kind TEXT PRIMARY KEY, seen INTEGER, error TEXT);
    """)
    with db:
        put(db,'scope','v1',{k:cfg[k] for k in ('account','channel','author','start','after_message')})
    stamp(cfg['start'])
    for k in ('channel','author','after_message'):
        if not re.fullmatch('[0-9]{1,22}',cfg[k]):
            raise ValueError('snowflake')


def put(db,kind,key,body):
    if not isinstance(key,str) or not key:
        raise ValueError('identity')
    encoded = json.dumps(body,sort_keys=True,allow_nan=False)
    db.execute('INSERT OR IGNORE INTO events VALUES(?,?,?)',(kind,key,encoded))
    if db.execute('SELECT payload FROM events WHERE kind=? AND id=?',(kind,key)).fetchone()[0]!=encoded:
        raise ValueError('conflicting event')


def cursor(db,kind,default=None):
    row = db.execute('SELECT value FROM cursors WHERE kind=?',(kind,)).fetchone()
    return row[0] if row else default


def poll_fills(db,cfg,fetch=get):
    if fetch(PAPER+'account',{})['id']!=cfg['account']:
        raise ValueError('paper account mismatch')
    token = cursor(db,'fills')
    params = dict(direction='asc',page_size=100)
    if token:
        params['page_token']=token
    else:
        params['after']=cfg['start']
    rows = fetch(PAPER+'account/activities/FILL',params)
    if not isinstance(rows,list):
        raise ValueError('fill page')
    with db:
        for row in rows:
            if row['activity_type']!='FILL' or row['side'] not in ('buy','sell'):
                raise ValueError('unsupported activity')
            number(row['qty'])
            number(row['price'])
            if stamp(row['transaction_time'])<stamp(cfg['start']):
                raise ValueError('outside scope')
            put(db,'fill',row['id'],{k:row[k] for k in
                ('order_id','symbol','side','qty','price','transaction_time')})
        if rows:
            db.execute("INSERT OR REPLACE INTO cursors VALUES('fills',?)",(rows[-1]['id'],))
    return len(rows)


def poll_chat(db,cfg,parse,fetch=get):
    after = cursor(db,'chat',cfg['after_message'])
    rows = fetch(CHAT+cfg['channel']+'/messages',dict(after=after,limit=100))
    if not isinstance(rows,list):
        raise ValueError('channel page')
    with db:
        for row in sorted(rows,key=lambda r:int(r['id'])):
            if row['channel_id']!=cfg['channel'] or int(row['id'])<=int(after):
                raise ValueError('channel cursor')
            after = row['id']
            if row['author']['id']!=cfg['author'] or row.get('type',0) not in (0,19):
                continue
            if not row.get('content'):
                raise ValueError('message content unavailable')
            stamp(row['timestamp'])
            signal = parse(row['content'])
            if signal is not None:
                put(db,'signal',after,dict(timestamp=row['timestamp'],**signal))
        db.execute("INSERT OR REPLACE INTO cursors VALUES('chat',?)",(after,))
    return len(rows)


def quotes(db,cfg,kind,fetch=get):
    symbols = sorted(set(cfg[kind]))
    if not symbols:
        return 0
    if len(symbols)>100 or any(not re.fullmatch('[A-Z0-9.]{1,32}',s) for s in symbols):
        raise ValueError('symbols')
    path,feed = ('v2/stocks','sip') if kind=='stocks' else ('v1beta1/options','opra')
    data = fetch(DATA+path+'/quotes/latest',dict(symbols=','.join(symbols),feed=feed))['quotes']
    now = dt.datetime.now(dt.timezone.utc)
    db.execute('''CREATE TABLE IF NOT EXISTS tape(
        symbol TEXT, received INTEGER, source TEXT, bid TEXT, ask TEXT,
        bs INTEGER, offers INTEGER, feed TEXT, PRIMARY KEY(symbol,received,source)) WITHOUT ROWID''')
    with db:
        for symbol in symbols:
            q=data[symbol]
            if number(q['bp'])>number(q['ap']) or not -2<=(now-stamp(q['t'])).total_seconds()<=60:
                raise ValueError('crossed or stale market')
            sizes = [q.get(k) for k in ('bs','as')]
            if any(x is not None and (type(x) is not int or not 0 <= x <= 10**9) for x in sizes):
                raise ValueError('invalid displayed size')
            db.execute('INSERT INTO tape VALUES(?,?,?,?,?,?,?,?)',
                       (symbol,round(now.timestamp()*1000000),q['t'],str(q['bp']),str(q['ap']),*sizes,feed))
            put(db,'quote',symbol+'@'+q['t'],dict(symbol=symbol,feed=feed,
                                                  time=q['t'],bid=q['bp'],ask=q['ap']))
    return len(symbols)


def events(db,kind):
    return {k:json.loads(raw) for k,raw in db.execute(
        'SELECT id,payload FROM events WHERE kind=? ORDER BY rowid',(kind,))}


def accounting(db,book):
    """USD long-only FIFO. One broker account, complete flat-start inventory."""
    fills = events(db,'fill')
    signals = events(db,'signal')
    if not fills:
        return dict(status='no_fills',strategies={})
    if book.get('flat_at_start') is not True or book.get('complete') is not True:
        return dict(status='reconciliation_required',strategies={})
    history = defaultdict(list)
    for q in events(db,'quote').values():
        history[q['symbol']].append((stamp(q['time']),number(q['bid']),number(q['ask'])))
    for series in history.values():
        series.sort()
    benchmarked = defaultdict(int)
    slippage = defaultdict(D)
    inventory = defaultdict(deque)
    daily = defaultdict(lambda:defaultdict(D))
    missing = set()
    lots = defaultdict(int)
    for fid,f in sorted(fills.items(),key=lambda x:stamp(x[1]['transaction_time'])):
        meta = book['orders'].get(f['order_id'])
        if not meta or meta['symbol']!=f['symbol'] or meta['side']!=f['side']:
            return dict(status='unattributed_fill',strategies={})
        strategy = meta['strategy']
        signal = signals.get(meta['signal'])
        t = stamp(f['transaction_time'])
        if not signal or stamp(signal['timestamp'])>t or signal['ticker']!=meta['underlying']:
            return dict(status='signal_mismatch',strategies={})
        mult = meta['multiplier']
        if type(mult) is not int or mult not in (1,100):
            raise ValueError('unsupported instrument')
        if mult==1 and f['symbol']!=meta['underlying']:
            raise ValueError('underlying')
        if mult==100 and not re.fullmatch(re.escape(meta['underlying'])+r'\d{6}[CP]\d{8}',f['symbol']):
            raise ValueError('option contract')
        qty,unit = number(f['qty']),number(f['price'])*mult
        if mult==100:
            contract = f['symbol'][len(meta['underlying']):]
            if (signal.get('side') != ('CALL' if contract[6]=='C' else 'PUT')
                or number(signal['strike'])*1000 != D(contract[7:])):
                return dict(status='contract_mismatch',strategies={})
        series = history[f['symbol']]
        index = bisect_right(series,(t,D('Infinity')))-1
        if index>=0 and (t-series[index][0]).total_seconds()<=5:
            _,bid,ask = series[index]
            sign = 1 if f['side']=='buy' else -1
            slippage[strategy] += sign*qty*(unit-mult*(bid+ask)/2)
            benchmarked[strategy] += 1
        fee = book.get('fees_by_activity',{}).get(fid)
        if fee is None:
            missing.add(strategy)
        charge = number(fee if fee is not None else 0,True)/qty
        queue = inventory[strategy,f['symbol'],mult]
        if f['side']=='buy':
            queue.append([qty,unit+charge])
            continue
        while qty:
            if not queue:
                return dict(status='missing_basis_or_short',strategies={})
            amount = min(queue[0][0],qty)
            daily[strategy][t.astimezone(NY).date()] += amount*(unit-charge-queue[0][1])
            lots[strategy]+=1
            qty -= amount
            queue[0][0]-=amount
            if not queue[0][0]:
                queue.popleft()
    results = {}
    for name in sorted({k[0] for k in inventory}):
        values = daily[name]
        dates = sorted(values)[-30:]
        slopes = [(values[b]-values[a])/(b-a).days for i,a in enumerate(dates) for b in dates[i+1:]]
        net = name not in missing
        results[name] = dict(realized_usd=str(sum(values.values(),D(0))) if values and net else None,
              fills_with_recent_quote=benchmarked[name],
              midpoint_cost_usd=str(slippage[name]) if benchmarked[name] else None,
              basis='net_of_supplied_fees' if net else 'incomplete_fees',
              closed_lot_matches=lots[name],exit_days=len(values),
              open_instruments=sum(bool(v) for k,v in inventory.items() if k[0]==name),
              daily_pnl_slope_usd_per_day=str(statistics.median(slopes)) if len(dates)>=3 and net else None)
    return dict(status='paper_only',strategies=results)


def cycle(db,cfg,parse,fetch=get):
    jobs={'fills':lambda:poll_fills(db,cfg,fetch),'chat':lambda:poll_chat(db,cfg,parse,fetch),
          'stocks':lambda:quotes(db,cfg,'stocks',fetch),'options':lambda:quotes(db,cfg,'options',fetch)}
    for name,run in jobs.items():
        try:
            count=run()
            error='backlog' if name in ('fills','chat') and count==100 else None
        except Exception as exc:
            error=type(exc).__name__
        with db:
            db.execute('INSERT OR REPLACE INTO health VALUES(?,?,?)',(name,int(time.time()),error))
    errors={k:v for k,v in db.execute('SELECT kind,error FROM health WHERE error IS NOT NULL')}
    return errors


def main(parse):
    parser=argparse.ArgumentParser()
    for name in ('config','database','book'):
        parser.add_argument(name)
    parser.add_argument('--watch',action='store_true')
    args=parser.parse_args()
    os.umask(0o077)
    cfg=json.loads(Path(args.config).read_bytes())
    db=sqlite3.connect(args.database)
    initialize(db,cfg)
    delay=15
    while True:
        errors=cycle(db,cfg,parse)
        result = (dict(status='pending',strategies={}) if {'fills','chat'}&errors.keys()
                  else accounting(db,json.loads(Path(args.book).read_bytes())))
        counts=dict(db.execute('SELECT kind,count(*) FROM events GROUP BY kind'))
        print(json.dumps(dict(errors=errors,shadow=True,report=result,counts=counts)),flush=True)
        if not args.watch:
            break
        time.sleep(delay)
        delay=min(120,delay*2) if errors else 15
