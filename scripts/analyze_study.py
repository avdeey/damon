#!/usr/bin/env python3
import argparse,csv,json,math,random,re,statistics as st,gzip,struct
from collections import defaultdict,Counter
from pathlib import Path
from analyze import EVENT_RE,TIME_RE,overlap,covered_bytes
CLASSES=('hot','warm','cold'); PREDS=CLASSES+('no_data',)
def read(p): return json.loads(p.read_text())
def write(p,rows):
    if not rows: return
    fields=list(dict.fromkeys(k for r in rows for k in r))
    with p.open('w',newline='') as f: w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)
def cls(rate): return 'hot' if rate>=math.sqrt(40) else 'warm' if rate>=1 else 'cold'
def trace(d):
    p=d/'trace.log'; events=[]; invalid=0; region_counts=[]
    if p.exists():
        with p.open(errors='replace') as f:
            for line in f:
                if 'damon_aggregated:' not in line: continue
                m=EVENT_RE.search(line); t=TIME_RE.search(line)
                if not(m and t): invalid+=1; continue
                a,b,n,age=map(int,m.groups()); events.append((int(float(t[1])*1e9),a,b,n)); nr=re.search(r"nr_regions=(\d+)",line)
                if nr: region_counts.append(int(nr[1]))
    return events,invalid,p.stat().st_size if p.exists() else None, (len(region_counts)/sum(1/n for n in region_counts if n) if region_counts and all(region_counts) else None)

def boot(values):
    if len(values)<2: return None,None
    rng=random.Random(2026); v=sorted(st.median(rng.choices(values,k=len(values))) for _ in range(3000)); return v[75],v[2924]
def score(rs,metric,cl=None):
    if metric=='accuracy': return sum(r['true']==r['predicted'] for r in rs)/len(rs)
    vals=[]
    for c in ([cl] if cl else CLASSES):
        tp=sum(r['true']==c and r['predicted']==c for r in rs); fp=sum(r['true']!=c and r['predicted']==c for r in rs); fn=sum(r['true']==c and r['predicted']!=c for r in rs)
        if tp+fn==0: continue
        vals.append({'precision':tp/(tp+fp) if tp+fp else 0,'recall':tp/(tp+fn),'F1':2*tp/(2*tp+fp+fn)}[metric])
    return st.mean(vals) if vals else None

def cluster_ci(rs,metric,cl=None):
    groups=defaultdict(list)
    for r in rs: groups[r['run']].append(r)
    blocks=list(groups.values())
    if len(blocks)<2: return None,None
    rng=random.Random(2026); vals=[]
    for _ in range(1000):
        v=score([r for b in rng.choices(blocks,k=len(blocks)) for r in b],metric,cl)
        if v is not None: vals.append(v)
    vals.sort()
    return (vals[int(.025*(len(vals)-1))],vals[int(.975*(len(vals)-1))]) if vals else (None,None)

def check_pages(d,bounds,journal):
    path=d/'page_accesses.bin.gz'
    if not path.exists(): return 'legacy: no page timestamp journal'
    header=struct.Struct('<BQQIQ'); idx=0
    with gzip.open(path,'rb') as f:
        if f.read(8)!=b'DAMONPG1': return 'invalid page journal magic'
        while True:
            raw=f.read(header.size)
            if not raw: break
            if len(raw)!=header.size or idx>=len(journal): return 'page journal record count mismatch'
            i,addr,stride,n,t=header.unpack(raw); j=journal[idx]; idx+=1
            if i>=3 or (chr(65+i),addr,stride,n,t)!=(j['region'],int(j['addr_start']),int(j['stride']),int(j['pages_touched']),int(j['start_ns'])): return 'page journal metadata mismatch'
            data=f.read(8*n)
            if len(data)!=8*n: return 'truncated page journal'
            last=-1
            for (v,) in struct.iter_unpack('<Q',data):
                if v<last or t+v>int(j['end_ns']): return 'invalid page timestamp'
                last=v
    return None if idx==len(journal) else 'page journal record count mismatch'

def evaluate(rows,keys,out):
    groups=defaultdict(list)
    for r in rows: groups[tuple(r[k] for k in keys)].append(r)
    metrics=[]; matrices=[]
    for key,rs in sorted(groups.items()):
        g=dict(zip(keys,key)); scores=[]; precisions=[]; recalls=[]
        for c in CLASSES:
            tp=sum(r['true']==c and r['predicted']==c for r in rs); fp=sum(r['true']!=c and r['predicted']==c for r in rs); fn=sum(r['true']==c and r['predicted']!=c for r in rs); support=tp+fn
            precision=tp/(tp+fp) if tp+fp else 0; recall=tp/support if support else None; f1=2*tp/(2*tp+fp+fn) if support else None
            if f1 is not None:
                scores.append(f1)
                precisions.append(precision)
                recalls.append(recall)
            metrics.append(dict(g,cls=c,support=support,TP=tp,FP=fp,FN=fn,precision=precision,recall=recall,F1=f1,mean_active_fraction=st.mean([r['active_fraction'] for r in rs if r['true']==c and r['active_fraction'] is not None]) if any(r['true']==c and r['active_fraction'] is not None for r in rs) else None))
            matrices.append(dict(g,true=c,**{p:sum(r['true']==c and r['predicted']==p for r in rs) for p in PREDS}))
        metrics.append(dict(g,cls='MACRO_AVERAGE',support=len(rs),precision=st.mean(precisions) if precisions else None,recall=st.mean(recalls) if recalls else None,F1=st.mean(scores) if scores else None,classes_supported=len(scores),coverage=sum(r['predicted']!='no_data' for r in rs)/len(rs),accuracy=sum(r['true']==r['predicted'] for r in rs)/len(rs)))
    for row in metrics:
        rs=groups[tuple(row[k] for k in keys)]; cl=None if row['cls']=='MACRO_AVERAGE' else row['cls']
        for metric in ('precision','recall','F1'):
            row[metric+'_CI95_low'],row[metric+'_CI95_high']=cluster_ci(rs,metric,cl)
    write(out/'classification_summary.csv',metrics); write(out/'confusion_matrices.csv',matrices)

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('source',type=Path); a=ap.parse_args(); source=a.source.resolve(); out=source/'analysis'; out.mkdir(exist_ok=True)
    predictions=[]; timing=[]; issues=[]; trace_rows=[]; latency=[]
    plan=read(source/'plan.json')
    for i,c in enumerate(plan,1):
        d=source/f'run_{i:05d}'
        if not (d/'complete').exists(): issues.append({'run':i,'issue':'incomplete'}); continue
        m=read(d/'metrics.json'); bounds=read(d/'workload.json')['regions']; monitor=read(d/'monitor_metrics.json'); events,invalid,bytes_,actual_regions=trace(d); duration=m['wall_s']; factor={k:c[k] for k in ['phase','pattern','sample','aggr','mib','mode','repeat','swap','min_regions','max_regions']}
        ka=monitor['kdamond'] or {}; ra=monitor['trace_reader'] or {}; lost=0
        if (d/'trace_stats.json').exists():
            for v in read(d/'trace_stats.json').values():
                lost+=sum(int(x) for x in re.findall(r'(?im)^\s*(?:overrun|commit overrun|dropped events):\s*(\d+)',v))
        def cpu(x): return x.get('user_s',0)+x.get('system_s',0) if x else None
        def system_cpu():
            def fields(p): return list(map(int,read(p)['/proc/stat'].splitlines()[0].split()[1:9]))
            x,y=fields(d/'system_before.json'),fields(d/'system_after.json'); v=[b-a for a,b in zip(x,y)]; return 100*(1-(v[3]+v[4])/sum(v)) if sum(v)>0 else None
        kcpu=cpu(ka); rcpu=cpu(ra)
        timing.append(dict(factor,run=i,background_cpu_percent=read(d/'preflight.json')['background_cpu_percent'] if (d/'preflight.json').exists() else None,wall_s=duration,user_s=m['user_s'],system_s=m['system_s'],workload_cpu_percent=100*(m['user_s']+m['system_s'])/duration,kdamond_cpu_s=kcpu,kdamond_cpu_percent=100*kcpu/duration if kcpu is not None else None,trace_reader_cpu_s=rcpu,system_cpu_percent=system_cpu(),rss_kib=m['max_rss_kib'],voluntary_cs=m['voluntary_cs'],involuntary_cs=m['involuntary_cs'],major_faults=m['major_faults'],actual_regions_mean=actual_regions,trace_events=len(events) if bytes_ is not None else None,trace_bytes=bytes_,trace_lost=lost,parse_errors=invalid,bytes_processed=m['bytes_processed']))
        if invalid or lost: issues.append({'run':i,'issue':f'trace parse errors={invalid}, lost={lost}'})
        if c['phase']!='accuracy': continue
        with (d/'accesses.csv').open() as f: journal=list(csv.DictReader(f))
        problem=check_pages(d,bounds,journal)
        if problem: issues.append({'run':i,'issue':problem})
        start,end=m['start_ns'],m['end_ns']; half=m.get('switch_ns') or start+int(c['duration']*1e9)//2
        if c['pattern']=='dynamic':
            # Fixed 1-second windows after the first complete aggregation interval.
            # Two consecutive windows with correct A/C predictions; censor if absent.
            target={'A':'hot' if c['swap'] else 'cold','C':'cold' if c['swap'] else 'hot'}
            step=10**9; aggr_ns=c['aggr']*1000; consecutive=0; detected=None; first=None
            for lo2 in range(half+aggr_ns,end-step+1,step):
                hi2=lo2+step; local=defaultdict(list)
                for t,x,y,n in events:
                    if lo2+aggr_ns<=t<hi2:
                        names=[name for name,r in bounds.items() if overlap(x,y,r['start'],r['end'])]
                        if len(names)==1: local[names[0]].append((x,y,n))
                ok=True
                for name,expected in target.items():
                    r=bounds[name]; values=local[name]; weights=[overlap(x,y,r['start'],r['end']) for x,y,n in values]
                    est=sum(w*n for w,(_,_,n) in zip(weights,values))/sum(weights)/(c['aggr']//c['sample'])/(c['sample']/1e6) if sum(weights) else None
                    ok=ok and est is not None and cls(est)==expected
                if ok and not invalid and not lost:
                    if consecutive==0: first=hi2
                    consecutive+=1
                    if consecutive==2: detected=hi2; break
                else: consecutive=0
            latency.append(dict(factor,run=i,switch_ns=half,detected=int(detected is not None),first_correct_window_s=(first-half)/1e9 if detected else None,confirmed_delay_s=(detected-half)/1e9 if detected else None,observation_s=(end-half)/1e9))
        windows=[(start,half),(half,end)] if c['pattern']=='dynamic' else [(start,end)]
        for epoch,(lo,hi) in enumerate(windows):
            if hi<=lo: continue
            aggr=c['aggr']*1000; trim_lo=lo+aggr; trim_hi=hi
            matched=defaultdict(list); outside=ambiguous=0
            for t,x,y,n in events:
                if not trim_lo<=t<=trim_hi: continue
                candidates=[name for name,r in bounds.items() if overlap(x,y,r['start'],r['end'])]
                if len(candidates)==1: matched[candidates[0]].append((x,y,n))
                elif candidates: ambiguous+=1
                else: outside+=1
            trace_rows.append(dict(factor,run=i,epoch=epoch,outside=outside,ambiguous=ambiguous,matched=sum(map(len,matched.values()))))
            for name,r in bounds.items():
                length=r['end']-r['start']; selected=matched[name]; scans=sum(j['region']==name and lo<=int(j['start_ns']) and int(j['end_ns'])<=hi for j in journal); actual_rate=scans/((hi-lo)/1e9)
                weights=[overlap(x,y,r['start'],r['end']) for x,y,n in selected]; total=sum(weights); n_samples=c['aggr']//c['sample']; fraction=sum(w*n/n_samples for w,(_,_,n) in zip(weights,selected))/total if total else None
                if fraction is not None and not 0<=fraction<=1: issues.append({'run':i,'issue':'nr_accesses out of expected range'}); fraction=None
                estimate=fraction/(c['sample']/1e6) if fraction is not None else None
                pred=cls(estimate) if estimate is not None and not invalid and not lost else 'no_data'
                coverage=covered_bytes([(max(x,r['start']),min(y,r['end'])) for x,y,n in selected])/length
                predictions.append(dict(factor,run=i,epoch=epoch,region=name,true=cls(actual_rate),predicted=pred,absolute_rate_error_hz=abs(estimate-actual_rate) if estimate is not None else None,relative_rate_error_pct=100*(estimate-actual_rate)/actual_rate if estimate is not None and actual_rate>0 else None,actual_scans=scans,actual_rate_hz=actual_rate,estimated_hit_rate_hz=estimate,active_fraction=fraction,address_coverage=coverage,events=len(selected)))
    write(out/'change_detection.csv',latency)
    write(out/'issues.csv',issues or [{'issue':'none detected'}]); write(out/'run_metrics.csv',timing); write(out/'region_predictions.csv',predictions); write(out/'trace_mapping.csv',trace_rows)
    if predictions:
        evaluate(predictions,['sample','aggr','pattern','mib','swap','epoch'],out)
        swapped=[dict(r,true={'hot':'cold','cold':'hot','warm':'warm'}[r['true']]) for r in predictions]; neg=out/'swapped_labels'; neg.mkdir(exist_ok=True); evaluate(swapped,['sample','aggr','pattern','mib','swap','epoch'],neg)
    groups=defaultdict(list); baseline={}
    for r in timing:
        if r['phase']!='overhead': continue
        if r['mode']=='baseline': baseline[r['pattern'],r['repeat']]=r
        groups[tuple(r[k] for k in ['pattern','mode','sample','min_regions','max_regions'])].append(r)
    summary=[]
    for k,rs in sorted(groups.items()):
        changes=[100*(r['wall_s']/baseline[r['pattern'],r['repeat']]['wall_s']-1) for r in rs if (r['pattern'],r['repeat']) in baseline]; l,h=boot(changes)
        summary.append(dict(zip(['pattern','mode','sample','min_regions','max_regions'],k),N=len(rs),wall_median_s=st.median(r['wall_s'] for r in rs),paired_N=len(changes),paired_median_change_pct=st.median(changes) if changes else None,CI95_low=l,CI95_high=h,kdamond_cpu_median=st.median([r['kdamond_cpu_percent'] for r in rs if r['kdamond_cpu_percent'] is not None]) if any(r['kdamond_cpu_percent'] is not None for r in rs) else None))
    write(out/'overhead_summary.csv',summary)
    comparisons=[]
    index={(r['pattern'],r['sample'],r['min_regions'],r['max_regions'],r['repeat'],r['mode']):r for r in timing if r['phase']=='overhead'}
    for k,rs in sorted(groups.items()):
        pattern,mode,sample,lo,hi=k
        if mode!='trace': continue
        pairs=[(r,index.get((pattern,sample,lo,hi,r['repeat'],'monitor'))) for r in rs]
        pairs=[(r,b) for r,b in pairs if b is not None]
        for metric in ('wall_s','user_s','system_s','kdamond_cpu_s','workload_cpu_percent'):
            diffs=[r[metric]-b[metric] for r,b in pairs if r[metric] is not None and b[metric] is not None]; l,h=boot(diffs)
            comparisons.append(dict(pattern=pattern,sample=sample,min_regions=lo,max_regions=hi,metric=metric,N=len(diffs),median_trace_minus_monitor=st.median(diffs) if diffs else None,CI95_low=l,CI95_high=h))
    write(out/'trace_overhead.csv',comparisons)
    resource_comparisons=[]
    for k,rs in sorted(groups.items()):
        pattern,mode,sample,lo,hi=k
        for metric in ('user_s','system_s','workload_cpu_percent','rss_kib','voluntary_cs','involuntary_cs','system_cpu_percent'):
            ds=[r[metric]-baseline[pattern,r['repeat']][metric] for r in rs if (pattern,r['repeat']) in baseline and r[metric] is not None and baseline[pattern,r['repeat']][metric] is not None]; l,h=boot(ds)
            resource_comparisons.append(dict(pattern=pattern,mode=mode,sample=sample,min_regions=lo,max_regions=hi,metric=metric,N=len(ds),median_difference=st.median(ds) if ds else None,CI95_low=l,CI95_high=h))
    write(out/'resource_comparisons.csv',resource_comparisons)
    print(out, 'complete runs',len(timing),'issues',len(issues))
if __name__=='__main__': main()
