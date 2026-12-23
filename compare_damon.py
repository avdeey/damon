#!/usr/bin/env python3
"""Compare three matching policies using existing DAMON traces; no workload launches."""
import csv
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path('/root/damon')
SOURCE = ROOT / 'results/study_accuracy_20261208_063653'

def main():
    modules = sorted(ROOT.rglob('analyze_study.py'))
    if not modules:
        raise SystemExit('analyze_study.py not found')
    sys.path.insert(0, str(modules[0].parent))
    from analyze_study import read, trace, overlap, cls, score, write
    out = SOURCE / 'analysis_compare'
    out.mkdir(exist_ok=True)
    with (SOURCE / 'analysis/region_predictions.csv').open() as f:
        old = {(int(r['run']), r['region']): r for r in csv.DictReader(f)}
    with (SOURCE / 'analysis/run_metrics.csv').open() as f:
        metrics = {int(r['run']): r for r in csv.DictReader(f)}
    plan = read(SOURCE / 'plan.json')
    results = []
    for i, c in enumerate(plan, 1):
        if c['phase'] != 'accuracy':
            continue
        d = SOURCE / f'run_{i:05d}'
        assert (d / 'complete').exists() and (d / 'trace.log').exists(), i
        assert c['pattern'] != 'dynamic', 'Expected main accuracy series only'
        m = read(d / 'metrics.json')
        bounds = read(d / 'workload.json')['regions']
        events, invalid, _, _ = trace(d)
        assert invalid == 0 and int(metrics[i]['trace_lost']) == 0, i
        lo, hi = m['start_ns'] + c['aggr'] * 1000, m['end_ns']
        N, dt = c['aggr'] // c['sample'], c['sample'] / 1e6
        matched, ambiguous = defaultdict(list), defaultdict(list)
        for t, x, y, n in events:
            if not lo <= t <= hi:
                continue
            candidates = [(name, overlap(x,y,r['start'],r['end'])) for name,r in bounds.items()]
            candidates = [(name,w) for name,w in candidates if w > 0]
            if not candidates:
                continue
            assert 0 <= n <= N, (i,n,N)
            for name,w in candidates:
                (matched if len(candidates)==1 else ambiguous)[name].append((w,n))
        for name in bounds:
            a,b = matched[name],ambiguous[name]
            W,V = sum(w for w,n in a),sum(w for w,n in b)
            S,B = sum(w*n/N for w,n in a),sum(w*n/N for w,n in b)
            f1 = S/W if W else None
            p1 = cls(f1/dt) if f1 is not None else 'no_data'
            ref = old[i,name]
            assert p1 == ref['predicted'], (i,name,p1,ref['predicted'])
            if f1 is not None:
                assert math.isclose(f1/dt, float(ref['estimated_hit_rate_hz']), rel_tol=1e-10, abs_tol=1e-10), (i,name,'estimate mismatch')
            f2 = (S+B)/(W+V) if W+V else None
            p2 = cls(f2/dt) if f2 is not None else 'no_data'
            if W+V:
                # Conservative sensitivity bounds, not statistical confidence limits.
                lower = S/(W+V)/dt
                upper = (S+V)/(W+V)/dt
                p3 = cls(lower) if cls(lower)==cls(upper) else 'ambiguous'
            else:
                lower=upper=None
                p3='no_data'
            for method,pred,estimate in [('exclusion',p1,f1/dt if f1 is not None else None),('weighted',p2,f2/dt if f2 is not None else None),('uncertainty',p3,None)]:
                results.append(dict(method=method,run=i,sample=c['sample'],aggr=c['aggr'],pattern=c['pattern'],mib=c['mib'],region=name,true=ref['true'],predicted=pred,estimated_hz=estimate,lower_hz=lower if method=='uncertainty' else None,upper_hz=upper if method=='uncertainty' else None))
        if i % 20 == 0 or i == len(plan):
            print(f'Processed {i}/{len(plan)} runs',flush=True)
    assert len(results)==1980, len(results)
    groups=defaultdict(list)
    for r in results:
        groups[tuple(r[k] for k in ('method','sample','aggr','pattern','mib'))].append(r)
    assert len(groups)==33 and all(len(rs)==60 for rs in groups.values()), 'Unexpected configuration counts'
    def summarize(rs):
        determined=[r for r in rs if r['predicted'] not in ('ambiguous','no_data')]
        return dict(N=len(rs),correct=sum(r['true']==r['predicted'] for r in rs),accuracy_pct=round(100*score(rs,'accuracy'),2),precision_pct=round(100*score(rs,'precision'),2),recall_pct=round(100*score(rs,'recall'),2),macro_F1_pct=round(100*score(rs,'F1'),2),ambiguous=sum(r['predicted']=='ambiguous' for r in rs),no_data=sum(r['predicted']=='no_data' for r in rs),coverage_pct=round(100*len(determined)/len(rs),2),conditional_accuracy_pct=round(100*sum(r['true']==r['predicted'] for r in determined)/len(determined),2) if determined else None)
    summary=[dict(zip(('method','sample','aggr','pattern','mib'),key),**summarize(rs)) for key,rs in sorted(groups.items())]
    overall=[]
    for method in ('exclusion','weighted','uncertainty'):
        rs=[r for r in results if r['method']==method]
        overall.append(dict(method=method,**summarize(rs)))
        print(method,Counter((r['true'],r['predicted']) for r in rs))
    assert overall[0]['correct']==637, overall[0]
    write(out/'predictions.csv',results)
    write(out/'comparison.csv',summary)
    write(out/'overall.csv',overall)
    print('\n=== OVERALL ===')
    print((out/'overall.csv').read_text())
    print('=== BY CONFIGURATION ===')
    print((out/'comparison.csv').read_text())
    print('Saved:',out)

if __name__=='__main__':
    main()
