import csv
import json
import sys
import re
from pathlib import Path
from collections import defaultdict, Counter

from analyze import EVENT_RE, TIME_RE, overlap

source = Path(sys.argv[1])
plan = json.loads((source / "plan.json").read_text())

totals = Counter()
output = []

for i, c in enumerate(plan, 1):
    d = source / f"run_{i:05d}"

    if not (d / "complete").exists():
        continue

    if not (d / "trace.log").exists():
        continue

    m = json.loads((d / "metrics.json").read_text())
    w = json.loads((d / "workload.json").read_text())
    bounds = w["regions"]

    start = m["start_ns"]
    end = m["end_ns"]
    aggr = c["aggr"] * 1000

    windows = [(start, end)]

    if c["pattern"] == "dynamic":
        switch = m["switch_ns"]
        windows = [(start, switch), (switch, end)]

    events = Counter()
    unique = defaultdict(set)

    with (d / "trace.log").open() as f:
        for line in f:
            if "damon_aggregated:" not in line:
                continue

            match = EVENT_RE.search(line)
            tm = TIME_RE.search(line)

            if not (match and tm):
                events["invalid"] += 1
                continue

            a, b, n, age = map(int, match.groups())
            t = int(float(tm[1]) * 1e9)

            events["total"] += 1

            if t < start:
                events["before_workload"] += 1
                continue

            if t > end:
                events["after_workload"] += 1
                continue

            epochs = [
                e for e, (lo, hi) in enumerate(windows)
                if lo + aggr <= t <= hi
            ]

            if not epochs:
                events["trimmed_aggregation"] += 1
                continue

            candidates = [
                name for name, r in bounds.items()
                if overlap(a, b, r["start"], r["end"])
            ]

            if len(candidates) == 1:
                category = "matched"
            elif candidates:
                category = "ambiguous"
            else:
                category = "outside"

            events[category] += 1
            unique[category].add((epochs[0], a, b))

    row = {
        "run": i,
        "pattern": c["pattern"],
        "sample": c["sample"],
        "aggr": c["aggr"],
        "mib": c["mib"]
    }

    for key in (
        "total", "invalid", "before_workload",
        "after_workload", "trimmed_aggregation",
        "matched", "ambiguous", "outside"
    ):
        row[key] = events[key]

    for key in ("matched", "ambiguous", "outside"):
        row["unique_" + key] = len(unique[key])

    totals.update(events)

    for key in ("matched", "ambiguous", "outside"):
        totals["unique_" + key] += len(unique[key])

    output.append(row)

out = source / "analysis" / "final_mapping_audit.csv"

if output:
    with out.open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=list(output[0])
        )
        writer.writeheader()
        writer.writerows(output)

print("=== EVENT ACCOUNTING ===")

for k, v in sorted(totals.items()):
    print(k, v)

accounted = sum(totals[k] for k in (
    "before_workload",
    "after_workload",
    "trimmed_aggregation",
    "matched",
    "ambiguous",
    "outside"
))

print("Accounting difference:",
      totals["total"] - accounted)

print("\n=== UNIQUE REGION RANGES ===")

u = totals["unique_matched"]
a = totals["unique_ambiguous"]
o = totals["unique_outside"]

if u + a + o:
    print("Unique matched among all:",
          100 * u / (u + a + o))

if u + a:
    print("Unique matched among overlapping:",
          100 * u / (u + a))

print("\n=== PERFECT CLASSIFICATION RUNS ===")

groups = defaultdict(lambda: defaultdict(list))

with (source / "analysis" /
      "region_predictions.csv").open() as f:

    for r in csv.DictReader(f):
        key = tuple(r[k] for k in (
            "sample", "aggr", "pattern",
            "mib", "swap", "epoch"
        ))

        groups[key][r["run"]].append(
            r["true"] == r["predicted"]
        )

for key, runs in sorted(groups.items()):
    n = len(runs)
    successful = sum(all(v) for v in runs.values())

    print(key,
          "Perfect runs:", successful, "/", n)

    if successful == n and n:
        lower = 0.025 ** (1 / n)
        print("Exact 95% CI:",
              round(lower * 100, 4), "% - 100%")

print("\nSaved:", out)
