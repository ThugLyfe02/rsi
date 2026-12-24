"""Run privately next to a trusted Scorpion MFF checkout. No credentials in CI."""
import csv
from decimal import Decimal
import json
from pathlib import Path
import sys


def parser(root):
    sys.path.insert(0,str(root.resolve()))
    from scorpion_mff.parser import parse, CHANNEL_IDS
    def read(text):
        signal=parse(text,channel='options-king')
        if signal.kind.value!='entry' or not signal.ticker or not signal.side or not signal.strike:
            return None
        return dict(ticker=signal.ticker,side=signal.side.value,strike=str(signal.strike),
                    expiry=signal.expiry)
    return read,CHANNEL_IDS['options-king']


def historical(root):
    directory=root/'mff-backtest/bt_full'
    summary=json.loads((directory/'summary.json').read_bytes())
    data = {}
    for name in ('add15_multi','no_add_multi','add15_max2','no_add_max2','hard25_no_add_multi'):
        path = directory/f'trades_sim_{name}.csv'
        if not path.exists():
            continue
        with path.open(newline='') as stream:
            rows=list(csv.DictReader(stream))
        total=sum(Decimal(r['pnl']) for r in rows)
        expected=summary['variants'][name]
        if len(rows)!=expected['n_taken'] or abs(total-Decimal(str(expected['total_pnl'])))>Decimal('0.05'):
            raise ValueError('simulation ledger does not reconcile')
        data[name]=dict(simulated_pnl_usd=str(total),trades=len(rows))
    if not data:
        raise ValueError('no recorded simulations')
    return dict(qualification='Historical simulation only. Not broker fills.',variants=data,
                with_bars=summary['n_with_bars'],signals=summary['n_signals'],
                summary_only={k:v['total_pnl'] for k,v in summary['variants'].items() if k not in data})


if __name__=='__main__':
    mode,root=sys.argv[1:3]
    root=Path(root)
    if mode=='offline':
        read,channel=parser(root)
        value=read('CALL TICKER QQQ STRIKE $500 Exp 2026-12-31 Current BID Price $1.00')
        if value is None or value['side']!='CALL' or value['ticker']!='QQQ':
            raise ValueError('signal parser contract')
        from intelligence import archive
        result=historical(root)
        result['paired_comparison']=archive(root)
        Path(sys.argv[3]).write_text(json.dumps(result,indent=2))
        print(json.dumps(result))
    elif mode=='observe':
        from paper_shadow import main
        read,channel=parser(root)
        del sys.argv[1:3]
        if json.loads(Path(sys.argv[1]).read_bytes())['channel']!=channel:
            raise ValueError('requires authorized Options King channel')
        main(read)
    else:
        raise ValueError('mode')
