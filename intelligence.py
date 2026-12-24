"""Private evidence for long-only paper strategies. Never imports an execution client."""
from collections import Counter, defaultdict
from decimal import Decimal as D
import csv
import datetime as dt
import hashlib
import json
import math
import re
import statistics

from paper_shadow import PAPER, NY, events, get, number, put, stamp


def digest(body):
    return hashlib.sha256(json.dumps(body,sort_keys=True,allow_nan=False).encode()).hexdigest()


def reconcile(db,fetch=get):
    """Require agreement between the complete activity ledger and the paper account."""
    actual = fetch(PAPER+'positions',{})
    if not isinstance(actual,list):
        raise ValueError('positions response')
    broker = {}
    for position in actual:
        symbol = position['symbol']
        if position['side']!='long' or symbol in broker:
            raise ValueError('unsupported position')
        broker[symbol]=number(position['qty'])
    ledger=defaultdict(D)
    for f in events(db,'fill').values():
        ledger[f['symbol']] += number(f['qty'])*(1 if f['side']=='buy' else -1)
    if any(ledger[s]!=broker.get(s,0) for s in set(ledger)|set(broker)):
        raise ValueError('inventory mismatch')
    return len(broker)


def freeze(db,book,now):
    signals=events(db,'signal')
    previous=events(db,'decision')
    with db:
        for key,item in book.get('decisions',{}).items():
            if key not in signals:
                continue
            if key in previous:
                if previous[key]['plan']!=item:
                    raise ValueError('frozen decision changed')
                continue
            if set(item)!=set('strategy symbol action reason quantity horizon'.split()):
                raise ValueError('decision schema')
            if (item['action'] not in ('take','skip') or type(item['quantity']) is not int
                or not 1<=item['quantity']<=10000 or item['horizon'] not in (60,300,900)
                or type(item['horizon']) is not int or
                any(not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',item[k]) for k in ('strategy','reason'))):
                raise ValueError('decision values')
            signal=signals[key]
            name=signal['ticker']
            if item['symbol']!=name:
                expiry=dt.date.fromisoformat(signal['expiry'])
                strike=number(signal['strike'])*1000
                if strike!=int(strike) or signal['side'] not in ('CALL','PUT'):
                    raise ValueError('contract')
                expected=name+expiry.strftime('%y%m%d')+signal['side'][0]+f'{int(strike):08d}'
                if item['symbol']!=expected:
                    raise ValueError('instrument mismatch')
            t=stamp(signal['timestamp']).timestamp()
            if t>now:
                raise ValueError('future signal')
            put(db,'decision',key,dict(plan=item,registered=now,signal_time=t,
                                       multiplier=1 if item['symbol']==name else 100))


def allocate(weights,budget):
    if type(budget) is not int or not 0<=budget<=1000000:
        raise ValueError('budget')
    if not weights:
        return {}
    total=sum(weights.values())
    quotas={k:v*budget/total for k,v in weights.items()}
    out={k:math.floor(q) for k,q in quotas.items()}
    for k in sorted(out,key=lambda k:(out[k]-quotas[k],k))[:budget-sum(out.values())]:
        out[k]+=1
    return out


def decay(points):
    # Independent dates, not fill counts. Monitoring heuristic, not a significance test.
    days=defaultdict(list)
    for day,gain in points:
        days[day].append(gain)
    daily=[statistics.mean(days[k]) for k in sorted(days)]
    if len(daily)<10:
        return dict(days=len(daily),state='insufficient')
    past=statistics.mean(daily[-10:-5])
    recent=statistics.mean(daily[-5:])
    return dict(days=len(daily),state='decay' if recent<past and recent<0 else 'observe',
                delta_bps=round(float(recent-past),3))


def replay(plan,entry,exit_quote,actual):
    """Fixed horizon, top-of-book proxy. Excludes fees, depth and market impact."""
    spec=plan['plan']
    ask=number(entry['ask'])
    bid=number(entry['bid'])
    end=number(exit_quote['bid'])
    if bid>ask or end>number(exit_quote['ask']):
        raise ValueError('crossed book')
    unit=D(plan['multiplier'])
    size=D(spec['quantity'])
    spread=(ask-bid)/ask
    market='tight' if spread<=D('.005') else 'normal' if spread<=D('.02') else 'wide'
    gross=(end-ask)*size*unit
    chosen=gross if spec['action']=='take' else D(0)
    result=dict(strategy=spec['strategy'],action=spec['action'],regime=market,
                horizon=spec['horizon'],reason=spec['reason'],target_gross_usd=str(gross),
                chosen_gross_usd=str(chosen),alternative_minus_chosen_usd=str(gross-2*chosen),
                day=dt.datetime.fromtimestamp(plan['registered'],NY).date().isoformat(),
                chosen_bps=str(chosen*10000/(size*ask*unit)))
    qty=sum((number(f['qty']) for f in actual),D(0))
    if actual:
        # Exact accounting waterfall. No inference about causality from passive data.
        paid=sum(number(f['price'])*number(f['qty']) for f in actual)
        fill_mark=(qty*end-paid)*unit
        sizing=(qty-size)*(end-ask)*unit
        price=(qty*ask-paid)*unit
        if gross+sizing+price!=fill_mark:
            raise ValueError('attribution residual')
        result.update(size_effect_usd=str(sizing),entry_price_effect_usd=str(price),
                      fill_mark_gross_usd=str(fill_mark))
    return result


def evaluate(db,book,now):
    freeze(db,book,now)
    decisions=events(db,'decision')
    done=events(db,'scenario')
    pending={k:v for k,v in decisions.items() if k not in done}
    if not pending:
        return
    quotes=defaultdict(list)
    earliest=min(d['registered'] for d in pending.values())
    lower=dt.datetime.fromtimestamp(earliest,dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    db.execute("""CREATE INDEX IF NOT EXISTS research_quote_time ON events(json_extract(payload,'$.time')) WHERE kind='quote'""")
    for raw, in db.execute("""SELECT payload FROM events WHERE kind='quote'
                         AND json_extract(payload,'$.time')>=?""",(lower,)):
        q=json.loads(raw)
        quotes[q['symbol']].append((stamp(q['time']).timestamp(),q))
    for series in quotes.values():
        series.sort(key=lambda x:x[0])
    orders=book.get('orders',{})
    fills=defaultdict(list)
    for fill in events(db,'fill').values():
        meta=orders.get(fill['order_id'],{})
        if fill['side']=='buy' and meta.get('side')=='buy' and meta.get('symbol')==fill['symbol']:
            fills[meta['signal'],meta['strategy'],fill['symbol']].append(fill)
    with db:
        for key,d in pending.items():
            spec=d['plan']
            start=d['registered']
            end=start+spec['horizon']
            if now<end+30:
                continue
            series=quotes[spec['symbol']]
            first=next((q for t,q in series if start<=t<=start+15),None)
            last=next((q for t,q in series if end<=t<=end+15),None)
            if not first or not last:
                put(db,'scenario',key,dict(status='missing_quote',strategy=spec['strategy']))
                continue
            actual=[f for f in fills[key,spec['strategy'],spec['symbol']]
                    if start<=stamp(f['transaction_time']).timestamp()<=end]
            # A fill before the first executable quote cannot use a later ask as its benchmark.
            if any(stamp(f['transaction_time'])<stamp(first['time']) for f in actual):
                put(db,'scenario',key,dict(status='fill_before_quote',strategy=spec['strategy']))
                continue
            result=replay(d,first,last,actual)
            if actual:
                # Split the entry gap using the most recent ask known at each fill.
                matched=[]
                for f in actual:
                    when=stamp(f['transaction_time']).timestamp()
                    quote=next((q for t,q in reversed(series) if start<=t<=when and when-t<=5),None)
                    if quote is None:
                        break
                    matched.append((f,quote))
                if len(matched)==len(actual):
                    timing=sum(number(f['qty'])*(number(first['ask'])-number(q['ask']))
                               for f,q in matched)*d['multiplier']
                    result['timing_effect_usd']=str(timing)
                    result['execution_residual_usd']=str(D(result['entry_price_effect_usd'])-timing)
            result['entry_time']=first['time']
            result['exit_time']=last['time']
            evidence=dict(plan=d,entry=first,exit=last,fills=actual)
            if actual and len(matched)==len(actual):
                evidence['fill_quotes']=[q for _,q in matched]
            tag=digest(evidence)
            put(db,'replay_case',tag,evidence)
            put(db,'scenario',key,dict(result,status='proxy',evidence=tag))


def summarize(db,budget=128):
    cells=defaultdict(list)
    missing=Counter()
    ledger=defaultdict(D)
    for r in events(db,'scenario').values():
        if r['status']!='proxy':
            missing[r['strategy']]+=1
            continue
        key=f"{r['strategy']}:{r['regime']}:{r['horizon']}"
        cells[key].append((r['day'],D(r['chosen_bps'])))
        ledger[key]+=D(r['alternative_minus_chosen_usd'])
    stats={k:dict(decay(v),n=len(v),alternative_delta_usd=str(ledger[k])) for k,v in cells.items()}
    weights={k:(3 if r['state']=='decay' else 1)/math.sqrt(r['days']+1) for k,r in stats.items()}
    weights.update({'coverage:'+k:math.sqrt(n) for k,n in missing.items()})
    return dict(cells=stats,missing=dict(missing),research_samples=allocate(weights,budget),
                registered=len(events(db,'decision')),signals=len(events(db,'signal')))


def monitor(db,health,now):
    """Count failed polling attempts once. Keep a bounded fixture per fault class."""
    db.execute('CREATE TABLE IF NOT EXISTS incidents(feed TEXT, reason TEXT, occurrences INTEGER, last INTEGER, fixture TEXT, PRIMARY KEY(feed,reason))')
    with db:
        for name,h in health.items():
            if h.get('error') and h.get('attempt')==now:
                payload=json.dumps(dict(feed=name,reason=h['error'],failures=h['failures']))
                db.execute("""INSERT INTO incidents VALUES(?,?,1,?,?) ON CONFLICT(feed,reason)
                    DO UPDATE SET occurrences=occurrences+1,last=excluded.last,fixture=excluded.fixture
                    WHERE last<excluded.last""",(name,h['error'],now,payload))
    db.execute("""CREATE TABLE IF NOT EXISTS fault_edges(
        feed TEXT, prior TEXT, current TEXT, n INTEGER, PRIMARY KEY(feed,prior,current))""")
    with db:
        for name,h in health.items():
            if h.get('attempt')!=now:
                continue
            current=h.get('error') or 'healthy'
            old=db.execute("SELECT value FROM cursors WHERE kind=?",('fault:'+name,)).fetchone()
            if old and old[0]!=current:
                db.execute("""INSERT INTO fault_edges VALUES(?,?,?,1)
                    ON CONFLICT(feed,prior,current) DO UPDATE SET n=n+1""",(name,old[0],current))
            db.execute('INSERT OR REPLACE INTO cursors VALUES(?,?)',('fault:'+name,current))
    return [dict(feed=f,reason=r,count=n,last=t) for f,r,n,t in
            db.execute('SELECT feed,reason,occurrences,last FROM incidents ORDER BY occurrences DESC LIMIT 16')]


def archive(root):
    def load(name):
        with (root/'mff-backtest/bt_full'/f'trades_sim_{name}.csv').open(newline='') as stream:
            result={}
            for row in csv.DictReader(stream):
                k=(row['idx'],row['date'],row['instrument_id'])
                if k in result:
                    raise ValueError('duplicate archive key')
                result[k]=D(row['pnl'])
            return result
    result={}
    for suffix in ('multi','max2'):
        a,b=load('add15_'+suffix),load('no_add_'+suffix)
        keys=set(a)&set(b)
        diffs=[a[k]-b[k] for k in sorted(keys)]
        if not keys:
            raise ValueError('no common trades')
        result[suffix]=dict(pairs=len(keys),unmatched=len(set(a)^set(b)),
                            positive=sum(v>0 for v in diffs),negative=sum(v<0 for v in diffs),
                            delta=str(round(sum(diffs),2)),
                            excluding_best=str(round(sum(diffs)-max(diffs),2)))
    return dict(scope='historical simulation only, overlapping cohorts, not broker returns',pairs=result)


def economic_checkpoint(db,report,research,now):
    # Snapshots are cumulative. Never sum snapshots or combine proxy with realized dollars.
    realized={k:v.get('realized_usd') for k,v in report['strategies'].items()}
    snapshot=dict(status=report['status'],realized_usd=realized,
                  proxy=research.get('cells',{}),missing=research.get('missing',{}))
    db.execute('CREATE TABLE IF NOT EXISTS economics(id INTEGER PRIMARY KEY, observed INTEGER, digest TEXT, snapshot TEXT)')
    with db:
        prev=db.execute('SELECT digest,snapshot FROM economics ORDER BY id DESC LIMIT 1').fetchone()
        body=json.dumps(snapshot,sort_keys=True,allow_nan=False)
        if prev and prev[1]==body:
            return prev[0]
        head=digest([prev[0] if prev else None,now,body])
        db.execute('INSERT INTO economics(observed,digest,snapshot) VALUES(?,?,?)',(now,head,body))
    return head


def verify_economics(db,checkpoint):
    head=None
    for now,stored,body in db.execute('SELECT observed,digest,snapshot FROM economics ORDER BY id'):
        head=digest([head,now,body])
        if head!=stored:
            raise ValueError('damaged economic history')
    if not head or head!=checkpoint:
        raise ValueError('missing or truncated series')
    return head


def audit_cases(db):
    cases=events(db,'replay_case')
    verified=0
    for row in events(db,'scenario').values():
        if row['status']!='proxy':
            continue
        case=cases[row['evidence']]
        if digest(case)!=row['evidence']:
            raise ValueError('replay evidence modified')
        computed=replay(case['plan'],case['entry'],case['exit'],case['fills'])
        if any(row[k]!=v for k,v in computed.items()):
            raise ValueError('replay divergence')
        verified+=1
    return verified
