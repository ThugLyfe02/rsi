"""Historical MFF parser round-trip. Never builds a broker or sends a request."""
import json
import statistics
import sys
import time
from pathlib import Path


def replay(root):
    sys.path.insert(0,str(root.resolve()))
    from scorpion_mff.historic import entry_message, load_trades
    from scorpion_mff.parser import parse
    trades = load_trades(root/'mff-backtest/bt_full/trades.json')
    if not trades:
        raise ValueError('empty corpus')
    scores,elapsed = [],[]
    for trade in trades:
        msg = entry_message(trade)
        begin = time.perf_counter_ns()
        value = parse(msg)
        elapsed.append(time.perf_counter_ns()-begin)
        scores.append(int(value.ticker==trade.ticker and value.side is not None
                          and value.side.value==trade.side.upper()
                          and value.strike==float(trade.strike)
                          and value.his_bid==round(trade.entry_bid,2)
                          and value.expiry==trade.expiry))
    return dict(contract='reconstructed_entry_fields_v1',shadow=True,alerts=len(scores),
                days=len({t.date for t in trades}),exact=sum(scores),
                median_parse_us=statistics.median(elapsed)/1000,
                qualification='Historical structured fields rendered into canonical messages. No live feed or fills.')


if __name__=='__main__':
    result = replay(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(result,indent=2))
    print(json.dumps(result))
