"""Cross-system shadow research. No holdout access, signing key or activation API."""
import argparse
import json
import math
import sqlite3
from pathlib import Path

from factory import metrics, validate
from native import propose
from trust import authenticate, fingerprint


def mask(value):
    if type(value) is not int or not 0 <= value < 65536:
        raise ValueError('invalid policy')
    return value


def verified_tip(db, public, checkpoint):
    """Reconstruct the chain independently of the cached active column."""
    head, active, seq = fingerprint({}), 0, 0
    for index, raw in db.execute('SELECT id,receipt FROM history ORDER BY id'):
        record = json.loads(raw)
        packet = record['packet']
        body = authenticate('policy',packet,public)
        seq += 1
        if (index != seq or record['seq'] != seq or body['seq'] != seq
                or body['head'] != head or body['parent'] != active):
            raise ValueError('broken chain')
        if body['reason'] not in ('accept','coverage','regression','weak'):
            raise ValueError('unknown verdict')
        candidate = mask(body['candidate'])
        if body['reason'] == 'accept':
            active = candidate
        if mask(body['active']) != active or mask(record['active']) != active:
            raise ValueError('state mismatch')
        head = fingerprint(packet)
    if head != checkpoint:
        raise ValueError('stale or unexpected checkpoint')
    return active,head


def remap(packet, public, checkpoint, mapping, parent):
    """Translate a pinned donor decision through an explicit source to target map."""
    body = authenticate('policy',packet,public)
    if (fingerprint(packet) != checkpoint or body['reason'] != 'accept'
            or body['active'] != body['candidate']):
        raise ValueError('unapproved donor')
    donor, result = mask(body['active']), mask(parent)
    if type(mapping) is not list or not 1 <= len(mapping) <= 16:
        raise ValueError('mapping')
    sources, targets = set(),set()
    for src,dst in mapping:
        if any(type(v) is not int or not 0 <= v < 16 for v in (src,dst)):
            raise ValueError('bucket')
        if src in sources or dst in targets:
            raise ValueError('ambiguous mapping')
        sources.add(src)
        targets.add(dst)
        result = (result & ~(1 << dst)) | (((donor >> src) & 1) << dst)
    return result


def p95(values):
    return sorted(values)[math.ceil(.95*len(values))-1]


def effect(rows, base, policy):
    before = [metrics(row,base) for row in rows]
    after = [metrics(row,policy) for row in rows]
    gains = [y[0]-x[0] for x,y in zip(before,after)]
    delays = [y[2]-x[2] for x,y in zip(before,after)]
    return dict(n=len(rows),wins=gains.count(1),losses=gains.count(-1),
                net=sum(gains),tokens_saved=sum(x[1]-y[1] for x,y in zip(before,after)),
                ms_saved=-sum(delays),p95_delta_ms=p95(delays),
                regressions=sum(any((y[0]<x[0],y[1]>x[1],y[2]>x[2]))
                                for x,y in zip(before,after)))


def groups(rows):
    result = [[] for _ in range(16)]
    for row in rows:
        result[row[1]].append(row)
    return result


def allocate(weights, budget):
    """Largest-remainder allocation. Deterministic ties, integer conservation."""
    if type(budget) is not int or not 0 <= budget <= 1000000:
        raise ValueError('budget')
    quotas = [budget*w/sum(weights) for w in weights]
    counts = [math.floor(q) for q in quotas]
    ranking = sorted(range(16),key=lambda i:counts[i]-quotas[i])
    for i in ranking[:budget-sum(counts)]:
        counts[i] += 1
    return counts


def dominates(left,right):
    return all(a>=b for a,b in zip(left,right)) and left != right


def plan(train, reference, parent, proposals, budget=512, changes=4, memory=None):
    if validate(train) & validate(reference):
        raise ValueError('reused reference')
    mask(parent)
    if type(changes) is not int or not 1 <= changes <= 16:
        raise ValueError('change limit')
    if not 1 <= len(proposals) <= 32:
        raise ValueError('proposal count')
    if memory is not None and validate(memory) & validate(train):
        raise ValueError('overlapping training memory')
    retained = groups(memory or [])
    current, prior = groups(train), groups(reference)
    shifts = [len(a)/len(train)-len(b)/len(reference) for a,b in zip(current,prior)]
    tv = sum(map(abs,shifts))/2
    slices, eligible, weights = [],[],[]
    offered = 0
    for proposal in proposals:
        offered |= mask(proposal)^parent
    for i,(now,old) in enumerate(zip(current,prior)):
        flip = parent ^ (1 << i)
        result = effect(now,parent,flip) if now else None
        history = effect(old,parent,flip) if old else None
        alerts = []
        if retained[i] and effect(retained[i],parent,flip)['regressions']:
            alerts.append('memory_regression')
        if min(len(now),len(old)) < 30:
            alerts.append('undersampled')
        if result and result['regressions']:
            alerts.append('current_regression')
        if history and history['regressions']:
            alerts.append('forgetting')
        # One-sided paired Hoeffding margin for 16 fixed bucket flips.
        lower = (result['net']/len(now)-math.sqrt(2*math.log(16/.05)/len(now))
                 if now else None)
        if lower is None or lower <= 0:
            alerts.append('uncertain')
        change = 0
        if now and old:
            change = result['net']/len(now)-history['net']/len(old)
            if change < -.2:
                alerts.append('deteriorating')
        if offered & (1<<i) and not alerts:
            eligible.append((lower*len(now),i))
        weights.append(1/math.sqrt(len(now)+1)+abs(shifts[i])+abs(change))
        slices.append(dict(bucket=i,current=result,reference=history,lower=lower,
                           mix_shift=shifts[i],gain_shift=change,alerts=alerts))
    ranked = [i for _,i in sorted(eligible, key=lambda pair:(-pair[0],pair[1]))]
    # Restrict proposals to their strongest locally supported flips.
    options = {parent}
    for p in [*proposals,parent^offered]:
        bits = [i for i in ranked if (p^parent) & (1<<i)][:changes]
        options.add(parent ^ sum(1<<i for i in bits))
    outcomes = {p:effect(train,parent,p) for p in sorted(options)}
    vectors = {p:(v['net'],v['tokens_saved'],v['ms_saved'],-(parent^p).bit_count())
               for p,v in outcomes.items()}
    frontier = [p for p,v in vectors.items() if not any(dominates(w,v) for w in vectors.values())]
    candidate = max(frontier,key=lambda p:vectors[p])
    reason = 'propose' if candidate != parent else 'abstain'
    if tv > .25:
        candidate,reason = parent,'distribution_shift'
    return dict(version=1,parent=parent,candidate=candidate,reason=reason,
                train=fingerprint(train),reference=fingerprint(reference),
                memory=fingerprint(memory),proposals=proposals,frontier=frontier,outcomes=outcomes,
                impact=outcomes[candidate],retention=effect(reference,parent,candidate),
                mixture_distance=tv,slices=slices,next_samples=allocate(weights,budget))


def campaign(db, train, reference, public, checkpoint, budget, changes, donor=None, memory=None):
    with db:
        db.execute('BEGIN')
        parent,head = verified_tip(db,public,checkpoint)
        native = propose(db,train)
        proposals = [native['candidate']]
        if donor:
            proposals.append(remap(*donor,parent))
        report = plan(train,reference,parent,proposals,budget,changes,memory)
        report['head'] = head
        if donor:
            report['donor'] = dict(checkpoint=donor[2],mapping=donor[3])
        request = dict(native,candidate=report['candidate']) if report['reason']=='propose' else None
        return dict(report=report,digest=fingerprint(report),request=request)


def read(path):
    return json.loads(Path(path).read_bytes())


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for name in ('database','train','reference','public','checkpoint'):
        parser.add_argument(name)
    parser.add_argument('--budget',type=int,default=512)
    parser.add_argument('--changes',type=int,default=4)
    parser.add_argument('--memory')
    parser.add_argument('--donor',nargs=4,metavar=('PACKET','PUBLIC','DIGEST','MAP'))
    args = parser.parse_args()
    donor = None
    if args.donor:
        packet,key,digest,mapping = args.donor
        donor = (read(packet),key,digest,read(mapping))
    conn = sqlite3.connect(Path(args.database).resolve(strict=True).as_uri()+'?mode=ro',uri=True)
    print(json.dumps(campaign(conn,read(args.train),read(args.reference),args.public,
                              args.checkpoint,args.budget,args.changes,donor,read(args.memory) if args.memory else None),sort_keys=True))
