"""Read-only Git history replay. No repository code executed by the common probe."""
import argparse
import hashlib
import json
import sqlite3
import statistics
import subprocess
import time
from pathlib import Path

from benchmark import ingest


def git(root,*args):
    return subprocess.check_output(['git','-C',str(root),*args],timeout=30)


def full(root,rev):
    tree = {}
    for entry in git(root,'ls-tree','-rz',rev).split(b'\0')[:-1]:
        meta,path = entry.split(b'\t',1)
        mode,_,oid = meta.split()
        tree[path] = mode,oid
    return tree


def incremental(root,prev,rev,tree):
    entries = git(root,'diff-tree','-r','--no-commit-id','--no-renames','--no-abbrev',
                  '--raw','-z',prev,rev).split(b'\0')[:-1]
    if len(entries)%2:
        raise ValueError('truncated change set')
    result = tree.copy()
    for header,path in zip(entries[::2],entries[1::2]):
        old,new,old_oid,new_oid,kind = header.split()
        if kind == b'D':
            del result[path]
        else:
            result[path] = new,new_oid
    return result


def timed(fn):
    start = time.perf_counter_ns()
    result = fn()
    return result,time.perf_counter_ns()-start


def measure(root,prev,rev,tree,repeat=3):
    cold,delta = [],[]
    exact = True
    for k in range(repeat):
        if (int(rev[-1],16)+k)%2:
            rebuilt,a = timed(lambda: full(root,rev))
        try:
            updated,b = timed(lambda: incremental(root,prev,rev,tree))
        except (KeyError,ValueError,subprocess.SubprocessError):
            updated,b = None,None
        if not (int(rev[-1],16)+k)%2:
            rebuilt,a = timed(lambda: full(root,rev))
        exact &= updated==rebuilt
        cold.append(a)
        if b is not None:
            delta.append(b)
    return rebuilt,exact,int(statistics.median(cold)),int(statistics.median(delta)) if delta else None


def velocity(samples):
    # Change in paired savings across consecutive, equally sized revision windows.
    if len(samples)<16:
        return None
    n = min(32,len(samples)//2)
    early,late = samples[-2*n:-n],samples[-n:]
    return dict(window=n,early_ms=statistics.median(early)/1e6,
                late_ms=statistics.median(late)/1e6,
                ms_per_revision=(statistics.median(late)-statistics.median(early))/n/1e6)


def replay(root,ref,system,repeat=3):
    if ref.startswith('-') or repeat not in (1,3,5):
        raise ValueError('invalid replay configuration')
    # Anchor epoch boundaries to the root. Process at most four completed batches.
    history = git(root,'rev-list','--first-parent','--reverse',ref).decode().splitlines()
    if not history:
        raise ValueError('no revisions')
    offset = max(0,((len(history)-1)//64-4)*64)
    revs = history[offset:]
    tree = full(root,revs[0])
    db = sqlite3.connect(':memory:')
    savings,rows,epochs = [],[],[]
    failures,skipped,repairs = 0,0,0
    for prev,rev in zip(revs,revs[1:]):
        bucket = min(15,len(tree).bit_length())
        # Always seed the next step from the authoritative rebuild, even on mismatch.
        tree,exact,cold,delta = measure(root,prev,rev,tree,repeat)
        if not exact:
            failures += 1
            repairs += 1
        if delta is None:
            skipped += 1
            continue
        if exact:
            savings.append(cold-delta)
        rows.append([hashlib.sha256((system+prev+rev).encode()).hexdigest(),bucket,
                     1,0,round(cold/1e6),int(exact),0,round(delta/1e6)])
        if len(rows)==64:
            result = ingest(db,system,'tree_v1',len(epochs)+1,rows)
            epochs.append(dict(number=len(epochs)+1+offset//64,reason=result['reason'],
                               champion=result['champion'],next=result['next']))
            rows = []
    db.close()
    return dict(schema=1,shadow=True,system=system,contract='tree_v1',source=revs[-1],
                transitions=len(revs)-1,history_offset=offset,valid_pairs=len(savings),
                failed=failures,repairs=repairs,missing_timing=skipped,epochs=epochs,
                pending=len(rows),median_saved_ms=statistics.median(savings)/1e6 if savings else None,
                velocity=velocity(savings) if not failures else None)


if __name__=='__main__':
    p = argparse.ArgumentParser()
    p.add_argument('root',type=Path)
    p.add_argument('ref')
    p.add_argument('system')
    p.add_argument('output',type=Path)
    args = p.parse_args()
    report = replay(args.root,args.ref,args.system)
    args.output.write_text(json.dumps(report,indent=2))
    print(json.dumps(report))
    if report['failed']:
        raise SystemExit('incremental parity failed, rebuilt from reference')
