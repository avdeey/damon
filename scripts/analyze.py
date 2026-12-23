#!/usr/bin/env python3
import argparse
import csv
import json
import re
import statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLASSES = ('hot', 'warm', 'cold')
PREDICTED = CLASSES + ('no_data',)
SWAP = {'hot': 'cold', 'cold': 'hot', 'warm': 'warm'}
EVENT_RE = re.compile(r'damon_aggregated:.*?(\d+)-(\d+):\s*(\d+)\s+(\d+)')
TIME_RE = re.compile(r'\s(\d+\.\d+): damon_aggregated:')


def write_csv(path, fields, rows):
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def mean(values):
    return st.mean(values) if values else ''


def ratio(a, b):
    return a / b if b else 0.0


def read_trace(path):
    events, timestamps = [], []
    with path.open(errors='replace') as f:
        for line in f:
            match = EVENT_RE.search(line)
            if match:
                event = tuple(map(int, match.groups()))
                if event[0] < event[1]:
                    events.append(event)
                    t = TIME_RE.search(line)
                    if t:
                        timestamps.append(float(t.group(1)))
    duration = max(timestamps) - min(timestamps) if len(timestamps) > 1 else 0
    return events, duration


def predict(fraction):
    if fraction is None:
        return 'no_data'
    if fraction >= 0.60:
        return 'hot'
    if fraction >= 0.15:
        return 'warm'
    return 'cold'


def overlap(a, b, c, d):
    return max(0, min(b, d) - max(a, c))


def covered_bytes(intervals):
    total = 0
    end = None
    for a, b in sorted(intervals):
        if end is None or a >= end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def timing_summary(rows, out):
    groups = defaultdict(list)
    for r in rows:
        if int(r['exit_code']) == 0:
            groups[r['mode'], int(r['sample_us'])].append(float(r['elapsed_s']))
    base = groups.get(('baseline', 0), [])
    results = []
    for (mode, sample), vals in sorted(groups.items()):
        avg, med = st.mean(vals), st.median(vals)
        results.append(dict(mode=mode, sample_us=sample, N=len(vals),
                            mean_s=avg, SD_s=st.stdev(vals) if len(vals)>1 else '',
                            median_s=med, min_s=min(vals), max_s=max(vals),
                            change_mean_percent=100*(avg/st.mean(base)-1) if base and st.mean(base)>0 else '',
                            change_median_percent=100*(med/st.median(base)-1) if base and st.median(base)>0 else ''))
    write_csv(out/'timing_summary.csv', ['mode','sample_us','N','mean_s','SD_s','median_s','min_s','max_s','change_mean_percent','change_median_percent'], results)


def classify_run(folder, sample, run, successful):
    metadata_path = folder/'workload.json'
    reference_path = folder/'reference.json'
    trace_path = folder/'trace.log'
    metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else None
    reference = json.loads(reference_path.read_text()) if reference_path.exists() else None
    if reference is None:
        raise ValueError('missing reference.json')
    labels = {r['name']: r['class'] for r in reference['regions']}
    if any(v not in CLASSES for v in labels.values()):
        raise ValueError('unknown reference class')
    bounds = {}
    if metadata is not None:
        for name, region in metadata['regions'].items():
            a,b = int(region['start']),int(region['end'])
            if a >= b:
                raise ValueError('invalid bounds')
            bounds[name] = (a,b)
    events, duration = read_trace(trace_path) if trace_path.exists() and successful else ([],0)
    matched = defaultdict(list)
    outside = ambiguous = 0
    for event in events:
        a,b,_,_ = event
        candidates = [name for name,(c,d) in bounds.items() if overlap(a,b,c,d)]
        if len(candidates)==1:
            matched[candidates[0]].append(event)
        elif candidates:
            ambiguous += 1
        else:
            outside += 1
    # Predictions depend only on observed events and address bounds.
    observations = {}
    for name,(a,b) in bounds.items():
        selected = matched[name]
        fraction = ratio(sum(e[2]>0 for e in selected),len(selected)) if selected else None
        intervals = [(max(a,e[0]),min(b,e[1])) for e in selected]
        observations[name] = (predict(fraction),fraction,len(selected),covered_bytes(intervals)/(b-a))
    predictions = []
    for name,label in labels.items():
        pred,fraction,n,coverage = observations.get(name,('no_data',None,0,0.0))
        predictions.append(dict(sample_us=sample,run=run,region=name,true_class=label,
                                predicted_class=pred,active_fraction=fraction if fraction is not None else '',
                                events_intersecting_region=n,address_coverage=coverage))
    n = len(events)-outside-ambiguous
    summary = dict(sample_us=sample,run=run,events=len(events),outside_events=outside,
                   ambiguous_events=ambiguous,matched_events=n,matched_fraction=ratio(n,len(events)),
                   trace_duration_s=duration,regions_expected=len(labels),
                   regions_with_data=sum(p['predicted_class']!='no_data' for p in predictions),
                   region_coverage=ratio(sum(p['predicted_class']!='no_data' for p in predictions),len(labels)),
                   trace_available=int(trace_path.exists()),successful=int(successful))
    return predictions,summary


P_FIELDS = ['sample_us','run','region','true_class','predicted_class','active_fraction','events_intersecting_region','address_coverage']
S_FIELDS = ['sample_us','run','events','outside_events','ambiguous_events','matched_events','matched_fraction','trace_duration_s','regions_expected','regions_with_data','region_coverage','trace_available','successful']
C_FIELDS = ['sample_us','class','TP','FP','FN','precision','recall','F1','regions_evaluated','no_data_regions','mean_active_fraction','region_coverage','mean_address_coverage','accuracy']


def evaluate(predictions, samples, out):
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out/'region_predictions.csv',P_FIELDS,predictions)
    results = []
    for sample in samples:
        rows = [p for p in predictions if p['sample_us']==sample]
        scores = []
        for cls in CLASSES:
            own = [p for p in rows if p['true_class']==cls]
            tp = sum(p['true_class']==cls and p['predicted_class']==cls for p in rows)
            fp = sum(p['true_class']!=cls and p['predicted_class']==cls for p in rows)
            fn = len(own)-tp
            precision,recall = ratio(tp,tp+fp),ratio(tp,tp+fn)
            f1 = ratio(2*precision*recall,precision+recall)
            scores.append((precision,recall,f1))
            results.append(dict(sample_us=sample,**{'class':cls},TP=tp,FP=fp,FN=fn,
                                precision=precision,recall=recall,F1=f1,regions_evaluated=len(own),
                                no_data_regions=sum(p['predicted_class']=='no_data' for p in own),
                                mean_active_fraction=mean([p['active_fraction'] for p in own if p['active_fraction']!='']),
                                region_coverage=ratio(sum(p['predicted_class']!='no_data' for p in own),len(own)),
                                mean_address_coverage=mean([p['address_coverage'] for p in own]),accuracy=''))
        results.append(dict(sample_us=sample,**{'class':'MACRO_AVERAGE'},TP='',FP='',FN='',
                            precision=mean([s[0] for s in scores]) if rows else '',
                            recall=mean([s[1] for s in scores]) if rows else '',
                            F1=mean([s[2] for s in scores]) if rows else '',regions_evaluated=len(rows),
                            no_data_regions=sum(p['predicted_class']=='no_data' for p in rows),
                            mean_active_fraction=mean([p['active_fraction'] for p in rows if p['active_fraction']!='']),
                            region_coverage=ratio(sum(p['predicted_class']!='no_data' for p in rows),len(rows)),
                            mean_address_coverage=mean([p['address_coverage'] for p in rows]),
                            accuracy=ratio(sum(p['true_class']==p['predicted_class'] for p in rows),len(rows)) if rows else ''))
        path = out/f'confusion_matrix_{sample}.csv'
        with path.open('w',newline='') as f:
            w=csv.writer(f)
            w.writerow(['true/predicted',*PREDICTED])
            for cls in CLASSES:
                w.writerow([cls,*[sum(p['true_class']==cls and p['predicted_class']==pred for p in rows) for pred in PREDICTED]])
        print(path.read_text())
    write_csv(out/'classification_summary.csv',C_FIELDS,results)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--input',type=Path)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    source=args.input or Path((ROOT/'results/LAST_FULL_EXPERIMENT.txt').read_text().strip())
    if not source.is_absolute():
        source=ROOT/source
    source=source.resolve()
    out=(args.output or source.with_name(source.name+'_audit')).resolve()
    if out==source or source in out.parents:
        raise SystemExit('Choose an output directory outside the original results.')
    out.mkdir(parents=True,exist_ok=False)
    with (source/'timings.csv').open() as f:
        timings=list(csv.DictReader(f))
    timing_summary(timings,out)
    predictions,summaries,issues=[],[],[]
    samples=sorted({int(r['sample_us']) for r in timings if r['mode']=='damon'})
    seen=set()
    for row in timings:
        if row['mode']!='damon':
            continue
        sample,run=int(row['sample_us']),int(row.get('run') or row['repeat'])
        if (sample,run) in seen:
            raise ValueError('Duplicate timing record')
        seen.add((sample,run))
        folder=source/f'damon_s{sample}_r{run:02d}'
        try:
            p,s=classify_run(folder,sample,run,int(row['exit_code'])==0)
            predictions.extend(p)
            summaries.append(s)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            issues.append(dict(sample_us=sample,run=run,error=str(exc)))
    write_csv(out/'trace_summary.csv',S_FIELDS,summaries)
    write_csv(out/'issues.csv',['sample_us','run','error'],issues)
    print('NORMAL')
    evaluate(predictions,samples,out/'normal')
    # Negative control: alter labels only, not predictions or raw traces.
    swapped=[dict(p,true_class=SWAP[p['true_class']]) for p in predictions]
    print('SWAPPED LABELS')
    evaluate(swapped,samples,out/'swapped')
    print('Output:',out)
    print('Runs omitted because reference/input could not be read:',len(issues))
    print('Expected DAMON runs:',len(seen),'Processed:',len(summaries))
    print('See issues.csv; omitted runs are not evidence of correct classification.')


if __name__=='__main__':
    main()
