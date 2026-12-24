"""Resume a bounded benchmark series from the previous successful main run."""
import datetime as dt
import hashlib
import io
import json
import os
import statistics
import subprocess
import zipfile
from pathlib import Path


def read_metric(read):
    tree = read('tree.json')
    if tree['failed'] or not tree['shadow']:
        raise ValueError('unqualified run')
    metrics = dict(manifest_saved_ms=tree['median_saved_ms'])
    source = tree['system']
    if source == 'hive':
        results = read('read-isolation.json')['results']
        if len(results)!=12 or any(not r['contract_passed'] or r['duplicate_xp'] or
                                   r['journeys']!=64 or r['workers']!=4 for r in results):
            raise ValueError('read isolation contract failure')
        for stress in (True,False):
            for mode in ('snapshot','writer-reserved'):
                cases = [r for r in results if r['read_mode']==mode and r['diagnostic_contention']==stress]
                if sorted(c['repeat'] for c in cases)!=[1,2,3]:
                    raise ValueError('unmatched HIVE repeats')
                name = mode+('_busy' if stress else '_quiet')
                for key in ('journeys_per_second','journey_p95_ms'):
                    metrics[name+'_'+key] = statistics.median(c[key] for c in cases)
    if source=='mff':
        alerts = read('alerts.json')
        metrics.update(exact_fraction=alerts['exact']/alerts['alerts'],
                       parse_us=alerts['median_parse_us'],corpus_size=alerts['alerts'])
    return dict(system=source,revision=tree['source'],metrics=metrics)


def trend(rows):
    # One point per UTC day. Re-running today cannot manufacture more days.
    by_day = {dt.date.fromisoformat(row['day']):row['metrics'] for row in rows}
    dates = sorted(by_day)
    if len(dates)<3:
        return dict(days=len(dates),per_day=None)
    dates = dates[-30:]
    slopes = {}
    for key in by_day[dates[-1]]:
        if key=='corpus_size':
            continue
        pairs = [(by_day[b][key]-by_day[a][key])/(b-a).days
                 for i,a in enumerate(dates) for b in dates[i+1:]
                 if by_day[a].get(key) is not None and by_day[b].get(key) is not None]
        if len(pairs)>=3:
            slopes[key]=statistics.median(pairs)
    return dict(days=len(dates),per_day=slopes)


def api(path):
    return subprocess.check_output(['gh','api',path],timeout=45)


def previous(repo):
    base = 'repos/'+repo+'/actions/'
    runs = json.loads(api(base+'workflows/rsi-shadow.yml/runs?branch=main&status=success&per_page=10'))
    for run in runs['workflow_runs']:
        artifacts = json.loads(api(base+'runs/'+str(run['id'])+'/artifacts'))['artifacts']
        for a in artifacts:
            if a['name']!='rsi-shadow-evidence' or a['expired']:
                continue
            if a['size_in_bytes']>4000000:
                raise ValueError('archive size limit')
            raw = api(base+'artifacts/'+str(a['id'])+'/zip')
            if a['digest'] != 'sha256:'+hashlib.sha256(raw).hexdigest():
                raise ValueError('archive integrity')
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                def read(name):
                    if z.getinfo(name).file_size>4000000:
                        raise ValueError('member size limit')
                    return json.loads(z.read(name))
                if 'history.json' in z.namelist():
                    return read('history.json')['rows'],run['id']
                first = read_metric(read)
                return [dict(first,day=run['created_at'][:10],run=run['id'])],run['id']
    if runs['workflow_runs']:
        raise ValueError('history unavailable, restore before continuing')
    return [],None


if __name__=='__main__':
    folder = Path('evidence')
    current = read_metric(lambda name:json.loads((folder/name).read_bytes()))
    rows, prior = previous(os.environ['GITHUB_REPOSITORY'])
    if any(row['system']!=current['system'] for row in rows):
        raise ValueError('system mismatch')
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    run = int(os.environ['GITHUB_RUN_ID'])
    rows = [r for r in rows if r['run']!=run]
    rows.append(dict(current,day=today,run=run))
    rows = rows[-365:]
    result = dict(schema=1,prior_run=prior,rows=rows,trend=trend(rows),
                  distinct_heads=len({r['revision'] for r in rows}))
    (folder/'history.json').write_text(json.dumps(result,indent=2,allow_nan=False))
    print(json.dumps(result['trend']))
