import csv
import json
import sys
import statistics
from pathlib import Path
from collections import defaultdict

root = Path(sys.argv[1])

def read(p):
    return json.loads(p.read_text())

def counters(s):
    return list(map(int,
        s['/proc/stat'].splitlines()[0].split()[1:9]))

def cpu(a, b):
    d = [y-x for x, y in zip(counters(a), counters(b))]
    if sum(d) <= 0 or any(x < 0 for x in d):
        return None
    return 100 * (1-(d[3]+d[4])/sum(d))

rows = []
skipped = []

for d in sorted(root.glob('run_*')):
    if not (d/'complete').exists():
        continue

    c = read(d/'config.json')
    m = read(d/'metrics.json')
    samples = read(d/'system_samples.json')

    valid = [
        s for s in samples
        if m['start_ns'] <= s['time_ns'] <= m['end_ns']
    ]

    if len(valid) < 2:
        skipped.append(d.name)
        continue

    before = cpu(
        read(d/'system_before.json'),
        read(d/'system_after.json')
    )

    during = cpu(
        valid[0]['system'],
        valid[-1]['system']
    )

    if during is None or before is None:
        skipped.append(d.name)
        continue

    rows.append(dict(
        run=d.name,
        pattern=c['pattern'],
        mode=c['mode'],
        sample=c['sample'],
        min_regions=c['min_regions'],
        max_regions=c['max_regions'],
        repeat=c['repeat'],
        samples=len(valid),
        measured_seconds=(
            valid[-1]['time_ns']-valid[0]['time_ns']
        )/1e9,
        cpu_full=before,
        cpu_workload=during
    ))

if not rows:
    raise RuntimeError('No valid measurements')

out = root/'analysis'

with (out/'cpu_checked.csv').open('w') as f:
    w = csv.DictWriter(f, fieldnames=rows[0].keys())
    w.writeheader()
    w.writerows(rows)

groups = defaultdict(list)

for r in rows:
    key = (
        r['pattern'], r['mode'], r['sample'],
        r['min_regions'], r['max_regions']
    )
    groups[key].append(r)

summary = []

for k, group in sorted(groups.items()):
    summary.append(dict(
        pattern=k[0],
        mode=k[1],
        sample=k[2],
        min_regions=k[3],
        max_regions=k[4],
        N=len(group),
        cpu_full_median=round(statistics.median(
            r['cpu_full'] for r in group), 3),
        cpu_workload_median=round(statistics.median(
            r['cpu_workload'] for r in group), 3)
    ))

with (out/'cpu_checked_summary.csv').open('w') as f:
    w = csv.DictWriter(f, fieldnames=summary[0].keys())
    w.writeheader()
    w.writerows(summary)

print('Processed:', len(rows))
print('Skipped:', skipped)
print('Configurations:', len(summary))

for r in summary:
    print(r)
