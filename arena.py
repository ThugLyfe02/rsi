"""Private offline research. No routing, raw data export or execution privileges."""
import argparse
import json
import sqlite3
from decimal import Decimal as D
from pathlib import Path
from collections import defaultdict, Counter

from paper_shadow import stamp, number
from trust import fingerprint, authenticate, seal


def integer(x, maximum, minimum=0):
    if type(x) is not int or not minimum <= x <= maximum:
        raise ValueError('integer outside bounds')
    return x


def sample(db, symbol, target, feed, window=15000000):
    # Use the primary key range scan. A provider timestamp alone is not availability.
    for received, source, bid, ask, bs, offers, venue in db.execute(
            """SELECT received,source,bid,ask,bs,offers,feed FROM tape
               WHERE symbol=? AND received BETWEEN ? AND ? ORDER BY received,source""",
            (symbol, target, target+window)):
        event = round(stamp(source).timestamp()*1000000)
        if venue != feed or not target <= event <= received <= event+5000000:
            continue
        if number(bid) > number(ask):
            raise ValueError('crossed market')
        return [received,source,bid,ask,bs,offers,venue]


def simulate(db, decision, model):
    spec = decision['plan']
    start = round(decision['registered']*1000000)
    horizon = integer(spec['horizon'],900,60)
    qty = integer(spec['quantity'],10000,1)
    unit = decision['multiplier']
    if unit not in (1,100) or spec['action'] not in ('take','skip'):
        raise ValueError('contract')
    feed = 'sip' if unit == 1 else 'opra'
    lot = integer(model[feed+'_size_unit'],10000,1)
    lag = integer(model['latency_ms'],30000)*1000
    slip = D(integer(model['slippage_bps'],1000))/10000
    fee = D(integer(model['fee_micros'],10**9))/1000000
    end = start+horizon*1000000
    entry = sample(db,spec['symbol'],start+lag,feed)
    exit_book = sample(db,spec['symbol'],end+lag,feed)
    if not entry or not exit_book:
        return {'status':'missing_quote'}
    if entry[5] is None or exit_book[4] is None:
        return {'status':'unknown_size'}
    filled = min(qty,integer(entry[5],10**9)*lot)
    closed = min(filled,integer(exit_book[4],10**9)*lot)
    if not filled or closed != filled:
        return dict(status='unpriced_inventory',remaining=filled-closed)
    bid, ask = map(number,entry[2:4])
    sale = number(exit_book[2])
    gross = (sale-ask)*unit*filled
    costs = (ask+sale)*unit*filled*slip+2*fee*filled
    return dict(status='priced',start=start,end=exit_book[0],filled=filled,requested=qty,
                spread=int(((ask-bid)*10000/ask).to_integral_value(rounding='ROUND_CEILING')),
                take=spec['action']=='take',net=str(gross-costs),gross=str(gross),
                cost=str(costs),proof=fingerprint([decision,model,entry,exit_book]))


def snapshot(db, model, begin, until, strategy):
    if begin >= until:
        raise ValueError('interval')
    rows, counts = [], Counter()
    for raw, in db.execute(
            """SELECT payload FROM events WHERE kind='decision'
               AND json_extract(payload,'$.registered') >= ?
               AND json_extract(payload,'$.registered') < ?
               ORDER BY id""", (begin,until)):
        decision = json.loads(raw)
        if decision['plan']['strategy'] != strategy or not begin <= decision['registered'] < until:
            continue
        row = simulate(db,decision,model)
        if row['status']=='priced' and row['end'] >= until*1000000:
            row = dict(status='embargo')
        counts[row['status']] += 1
        if row['status']=='priced':
            rows.append(row)
    rows.sort(key=lambda r:(r['start'],r['proof']))
    return dict(rows=rows,coverage=dict(counts),begin=begin,until=until,
                strategy=strategy,model=fingerprint(model))


def score(data, cap):
    # A repair can only abstain on an existing take. No new trades or size increases.
    integer(cap,10000)
    days = defaultdict(D)
    seen = set()
    changed = 0
    for row in data['rows']:
        if row['proof'] in seen:
            raise ValueError('duplicate evidence')
        seen.add(row['proof'])
        day = row['start']//86400000000
        skip = row['take'] and row['spread']>cap
        days[day] += -D(row['net']) if skip else D(0)
        changed += int(skip)
    gains = list(days.values())
    total = sum(gains,D(0))
    robust = total-max(gains,default=D(0))
    n = sum(data['coverage'].values())
    return dict(cap=cap,delta=str(total),without_best_day=str(robust),days=len(days),
                changed=changed,eligible=len(days)>=5 and changed>=3 and robust>0
                and sum(v>0 for v in gains)>sum(v<0 for v in gains)
                and len(data['rows'])*10>=9*n)


def packet(source, cutoff, cap, key):
    return seal('shadow-spread-v1',dict(source=source,cutoff=cutoff,
                                       cap=integer(cap,10000)),key)


def tournament(train, validation, donors):
    if (train['until']>validation['begin'] or train['model']!=validation['model']
            or train['strategy']!=validation['strategy'] or len(donors)>16):
        raise ValueError('incompatible folds')
    candidates = {'incumbent':10000}
    # Derive the tightest local change that removes a historical loss at each threshold.
    losses = Counter(r['spread'] for r in train['rows'] if r['take'] and D(r['net'])<0)
    for spread,_ in losses.most_common(32):
        if spread:
            candidates['repair-'+str(spread)] = spread-1
    for name,entry in donors.items():
        if entry['enabled'] is not True:
            continue
        body = authenticate('shadow-spread-v1',entry['packet'],entry['public'])
        if (fingerprint(body)!=entry['pin'] or body['source']!=name
                or integer(body['cutoff'],10**11)>train['until']):
            raise ValueError('donor identity or future data')
        candidates['donor-'+name] = integer(body['cap'],10000)
    board = []
    cache = {}
    for name,cap in candidates.items():
        if cap not in cache:
            cache[cap] = score(train,cap), score(validation,cap)
        fit, check = cache[cap]
        board.append(dict(name=name,train=fit,validation=check,
                          passed=fit['eligible'] and check['eligible']))
    board.sort(key=lambda c:(c['passed'],D(c['validation']['without_best_day']),
                             c['validation']['cap']),reverse=True)
    choice = board[0]
    patch = None
    # A donor must beat the best eligible local repair on both robustness and net.
    if choice['name'].startswith('donor-'):
        local = [c for c in board if c['name'].startswith('repair-') and c['passed']]
        if local and (D(choice['validation']['delta']) <= max(D(c['validation']['delta']) for c in local)
                      or D(choice['validation']['without_best_day']) <= D(local[0]['validation']['without_best_day'])):
            choice = local[0]
    if choice['passed']:
        patch = dict(strategy=train['strategy'],model=train['model'],cutoff=validation['until'],
                     cap=choice['validation']['cap'],source=choice['name'],
                     rollback=10000,history=fingerprint([train,validation]))
    local = max(D(c['validation']['delta']) for c in board
                if c['name']=='incumbent' or (c['name'].startswith('repair-') and c['passed']))
    for card in board:
        if card['name'].startswith('donor-'):
            card['versus_local'] = str(D(card['validation']['delta'])-local)
    return dict(shadow=True,board=board,proposal=patch)


def custody(db, holdout, pinned, envelope, public):
    # Run only on the custodian host. Pin the evidence partition independently.
    proposal = authenticate('arena-final-v1',envelope,public)
    if (fingerprint(holdout)!=pinned or proposal['cutoff']>holdout['begin']
            or proposal['model']!=holdout['model'] or proposal['strategy']!=holdout['strategy']):
        raise ValueError('custody mismatch')
    db.execute('CREATE TABLE IF NOT EXISTS spent(partition TEXT PRIMARY KEY, candidate TEXT, verdict TEXT)')
    with db:
        db.execute('INSERT INTO spent VALUES(?,?,NULL)',(pinned,fingerprint(proposal)))
        result = score(holdout,proposal['cap'])
        verdict = dict(review=result['eligible'],shadow=True,candidate=fingerprint(proposal))
        db.execute('UPDATE spent SET verdict=? WHERE partition=?',(json.dumps(verdict),pinned))
    return verdict


def fund(receipts, cents):
    """Water-fill discrete trials by conservative validated gain per measured cent."""
    integer(cents,10**9)
    if len(receipts)>64:
        raise ValueError('too many programs')
    ranked = []
    for name,r in receipts.items():
        cost = integer(r['cents'],10**9,1)
        limit = integer(r['limit'],1000)
        value = D(r['validation']['without_best_day'])
        if r['validation']['eligible'] and value.is_finite() and value>0:
            ranked.append((value/cost,name,cost,limit))
    awards = Counter()
    while True:
        possible = [(gain/(1+awards[name]),name,cost) for gain,name,cost,limit in ranked
                    if cost<=cents and awards[name]<limit]
        if not possible:
            return dict(trials=dict(awards),unspent=cents)
        _,name,cost = max(possible)
        awards[name]+=1
        cents-=cost


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('journal',type=Path)
    parser.add_argument('config',type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_bytes())
    db = sqlite3.connect(args.journal.resolve().as_uri()+'?mode=ro',uri=True)
    db.execute('BEGIN')
    def fold(a,b):
        return snapshot(db,cfg['model'],cfg[a],cfg[b],cfg['strategy'])
    if 'export' in cfg:
        request = cfg['export']
        proposal = authenticate('arena-final-v1',request['proposal'],request['public'])
        if proposal['source'].startswith('donor-'):
            raise ValueError('no retransmission')
        result = packet(request['source'],proposal['cutoff'],proposal['cap'],cfg['key'])
    elif cfg.get('pin_only'):
        result = dict(pin=fingerprint(fold('start','end')))
    elif 'custody' in cfg:
        c = cfg['custody']
        result = custody(sqlite3.connect(c['ledger']),fold('start','end'),c['pin'],
                         c['proposal'],c['public'])
    else:
        train, valid = fold('start','split'), fold('split','end')
        result = tournament(train,valid,cfg.get('donors',{}))
        result['coverage'] = [train['coverage'],valid['coverage']]
        if result['proposal'] and cfg.get('key'):
            result['signed'] = seal('arena-final-v1',result['proposal'],cfg['key'])
        if 'budget' in cfg:
            result['allocation'] = fund(cfg['receipts'],cfg['budget'])
    print(json.dumps(result,sort_keys=True,allow_nan=False))


if __name__=='__main__':
    main()
