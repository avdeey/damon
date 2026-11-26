#!/usr/bin/env python3
import csv
import json
import re
import statistics
from pathlib import Path
from collections import defaultdict

ROOT = Path("/root/damon")
OUT = Path((ROOT / "results/LAST_FULL_EXPERIMENT.txt").read_text().strip())

EVENT_RE = re.compile(
    r"damon_aggregated:.*?(\d+)-(\d+):\s*(\d+)\s+(\d+)"
)
TIME_RE = re.compile(r"\s(\d+\.\d+): damon_aggregated:")

def read_trace(path):
    events = []
    timestamps = []
    with path.open(errors="replace") as f:
        for line in f:
            mt = TIME_RE.search(line)
            if mt:
                timestamps.append(float(mt.group(1)))
            m = EVENT_RE.search(line)
            if m:
                start, end, accesses, age = map(int, m.groups())
                events.append((start, end, accesses, age))
    duration = max(timestamps) - min(timestamps) if len(timestamps) > 1 else 0
    return events, duration

def intersects(a, b, c, d):
    return max(a, c) < min(b, d)

def predict(active_fraction):
    if active_fraction >= 0.60:
        return "hot"
    if active_fraction >= 0.15:
        return "warm"
    return "cold"

# 1. Сводка времени выполнения
timing_rows = list(csv.DictReader((OUT / "timings.csv").open()))
groups = defaultdict(list)

for row in timing_rows:
    if int(row["exit_code"]) == 0:
        groups[(row["mode"], int(row["sample_us"]))].append(
            float(row["elapsed_s"])
        )

baseline = groups.get(("baseline", 0), [])
if not baseline:
    raise SystemExit("Нет успешных baseline-измерений.")

baseline_mean = statistics.mean(baseline)
with (OUT / "timing_summary.csv").open("w", newline="") as f:
    w = csv.writer(f)
    w.writerow([
        "mode", "sample_us", "N", "mean_s", "SD_s",
        "median_s", "min_s", "max_s", "change_percent"
    ])
    for mode, sample in [
        ("baseline", 0), ("damon", 5000),
        ("damon", 20000), ("damon", 50000)
    ]:
        values = groups.get((mode, sample), [])
        if not values:
            w.writerow([mode, sample, 0, "", "", "", "", "", ""])
            continue
        mean = statistics.mean(values)
        w.writerow([
            mode, sample, len(values), f"{mean:.6f}",
            f"{statistics.stdev(values):.6f}" if len(values) > 1 else "",
            f"{statistics.median(values):.6f}",
            f"{min(values):.6f}", f"{max(values):.6f}",
            f"{(mean / baseline_mean - 1) * 100:.3f}"
        ])

# 2. Сопоставление DAMON с эталоном
predictions = []
trace_summary = []
missing = defaultdict(int)

for sample in (5000, 20000, 50000):
    for run in range(1, 21):
        name = f"damon_s{sample}_r{run:02d}"
        folder = OUT / name
        metadata_path = folder / "workload.json"
        reference_path = folder / "reference.json"
        trace_path = folder / "trace.log"

        if not all(p.exists() for p in (metadata_path, reference_path, trace_path)):
            missing[sample] += 1
            continue

        metadata = json.loads(metadata_path.read_text())
        reference = json.loads(reference_path.read_text())
        events, duration = read_trace(trace_path)

        # workload.json содержит regions как объект с ключами hot/warm/cold.
        actual_regions = metadata["regions"]
        reference_regions = {
            item["name"]: item["class"]
            for item in reference["regions"]
        }

        bounds = {}
        for name_region, true_class in reference_regions.items():
            region = actual_regions[name_region]
            start, end = int(region["start"]), int(region["end"])
            bounds[name_region] = (start, end, true_class)

        outside = 0
        for es, ee, accesses, age in events:
            if not any(intersects(es, ee, rs, re)
                       for rs, re, _ in bounds.values()):
                outside += 1

        trace_summary.append({
            "sample_us": sample,
            "run": run,
            "events": len(events),
            "outside_events": outside,
            "trace_duration_s": duration
        })

        for region_name, (rs, re, true_class) in bounds.items():
            selected = [
                e for e in events if intersects(e[0], e[1], rs, re)
            ]
            fraction = (
                sum(e[2] > 0 for e in selected) / len(selected)
                if selected else None
            )
            predicted_class = predict(fraction) if fraction is not None else "no_data"

            predictions.append({
                "sample_us": sample,
                "run": run,
                "region": region_name,
                "true_class": true_class,
                "predicted_class": predicted_class,
                "active_fraction": (
                    f"{fraction:.6f}" if fraction is not None else ""
                ),
                "events_intersecting_region": len(selected)
            })

with (OUT / "region_predictions.csv").open("w", newline="") as f:
    fields = [
        "sample_us", "run", "region", "true_class",
        "predicted_class", "active_fraction", "events_intersecting_region"
    ]
    w = csv.DictWriter(f, fieldnames=fields)
    w.writeheader()
    w.writerows(predictions)

with (OUT / "trace_summary.csv").open("w", newline="") as f:
    fields = ["sample_us", "run", "events", "outside_events", "trace_duration_s"]
    w = csv.DictWriter(f, fieldnames=fields)
    w.writeheader()
    w.writerows(trace_summary)

# 3. Precision, Recall, F1: оценка по регионам каждого запуска
classes = ("hot", "warm", "cold")
with (OUT / "classification_summary.csv").open("w", newline="") as f:
    w = csv.writer(f)
    w.writerow([
        "sample_us", "class", "TP", "FP", "FN",
        "precision", "recall", "F1", "regions_evaluated",
        "no_data_regions", "mean_active_fraction"
    ])

    for sample in (5000, 20000, 50000):
        rows = [p for p in predictions if p["sample_us"] == sample]
        fractions = [
            float(p["active_fraction"]) for p in rows if p["active_fraction"]
        ]
        scores = []

        for cls in classes:
            tp = sum(p["true_class"] == cls and p["predicted_class"] == cls for p in rows)
            fp = sum(p["true_class"] != cls and p["predicted_class"] == cls for p in rows)
            fn = sum(p["true_class"] == cls and p["predicted_class"] != cls for p in rows)

            precision = tp / (tp + fp) if tp + fp else 0.0
            recall = tp / (tp + fn) if tp + fn else 0.0
            f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
            scores.append((precision, recall, f1))

            w.writerow([
                sample, cls, tp, fp, fn, f"{precision:.4f}",
                f"{recall:.4f}", f"{f1:.4f}", len(rows),
                sum(p["predicted_class"] == "no_data" for p in rows),
                f"{statistics.mean(fractions):.4f}" if fractions else ""
            ])

        if scores:
            w.writerow([
                sample, "MACRO_AVERAGE", "", "", "",
                f"{statistics.mean(x[0] for x in scores):.4f}",
                f"{statistics.mean(x[1] for x in scores):.4f}",
                f"{statistics.mean(x[2] for x in scores):.4f}",
                len(rows), sum(p["predicted_class"] == "no_data" for p in rows),
                f"{statistics.mean(fractions):.4f}" if fractions else ""
            ])

print("Каталог:", OUT)
print("\nВРЕМЯ ВЫПОЛНЕНИЯ")
with (OUT / "timing_summary.csv").open() as f:
    print(f.read())

print("КЛАССИФИКАЦИЯ И PRECISION / RECALL")
with (OUT / "classification_summary.csv").open() as f:
    print(f.read())

print("СОБЫТИЯ ТРАССИРОВКИ")
for sample in (5000, 20000, 50000):
    rows = [x for x in trace_summary if x["sample_us"] == sample]
    if rows:
        print(
            f"{sample}: трасс={len(rows)}, "
            f"событий в среднем={statistics.mean(x['events'] for x in rows):.1f}, "
            f"вне областей={statistics.mean(x['outside_events'] for x in rows):.1f}, "
            f"длительность={statistics.mean(x['trace_duration_s'] for x in rows):.2f} с, "
            f"пропущено={missing[sample]}"
        )
    else:
        print(f"{sample}: трассы не обработаны, пропущено={missing[sample]}")

print("\nФайлы: timing_summary.csv, classification_summary.csv,")
print("region_predictions.csv, trace_summary.csv")
