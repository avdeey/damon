#!/usr/bin/env python3
import argparse
import csv
import gzip
import json
import struct
import statistics as st
from array import array
from pathlib import Path
from collections import defaultdict

parser = argparse.ArgumentParser()
parser.add_argument("source", type=Path)
parser.add_argument("--limit", type=int, default=0)
args = parser.parse_args()

source = args.source
header = struct.Struct("<BQQIQ")

plan = json.loads((source / "plan.json").read_text())

with (source / "analysis/region_predictions.csv").open() as f:
    predictions = {
        (int(r["run"]), r["region"]): r
        for r in csv.DictReader(f)
    }

rows = []

for run, c in enumerate(plan, 1):
    if args.limit and run > args.limit:
        break

    d = source / f"run_{run:05d}"

    m = json.loads((d / "metrics.json").read_text())
    w = json.loads((d / "workload.json").read_text())

    start = m["start_ns"] + c["aggr"] * 1000
    end = m["end_ns"]
    step = c["sample"] * 1000

    bins = (end - start) // step
    cutoff = start + bins * step

    if bins <= 0:
        raise ValueError(f"No complete bins: run {run}")

    page_counts = [
        (w["regions"][name]["end"]
         - w["regions"][name]["start"])
        // w["page_size"]
        for name in "ABC"
    ]

    last_bin = [
        array("q", [-1]) * n
        for n in page_counts
    ]

    occupied = [0, 0, 0]
    accesses = [0, 0, 0]

    with gzip.open(d / "page_accesses.bin.gz", "rb") as f:

        assert f.read(8) == b"DAMONPG1"

        while True:
            raw = f.read(header.size)

            if not raw:
                break

            i, addr, stride, n, t = header.unpack(raw)

            name = chr(65 + i)
            bounds = w["regions"][name]

            assert addr == bounds["start"]
            assert stride == w["page_size"]
            assert n == page_counts[i]

            data = f.read(n * 8)
            assert len(data) == n * 8

            for page, (offset,) in enumerate(
                struct.iter_unpack("<Q", data)
            ):
                ts = t + offset

                if not start <= ts < cutoff:
                    continue

                accesses[i] += 1
                b = (ts - start) // step

                if last_bin[i][page] != b:
                    last_bin[i][page] = b
                    occupied[i] += 1

    for i, name in enumerate("ABC"):
        p = predictions[(run, name)]

        reference = occupied[i] / (
            page_counts[i] * bins
        )

        measured = float(p["active_fraction"])
        difference = measured - reference

        rows.append({
            "run": run,
            "region": name,
            "pattern": c["pattern"],
            "sample": c["sample"],
            "aggr": c["aggr"],
            "mib": c["mib"],
            "pages": page_counts[i],
            "sampling_bins": bins,
            "page_operations": accesses[i],
            "active_page_bins": occupied[i],
            "reference_fraction": reference,
            "damon_fraction": measured,
            "signed_error_pp": 100 * difference,
            "absolute_error_pp": 100 * abs(difference),
            "address_coverage": p["address_coverage"],
            "true": p["true"],
            "predicted": p["predicted"]
        })

    print(f"{run}/{len(plan)} complete", flush=True)

def write(path, data):
    if not data:
        return

    with path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=list(data[0])
        )
        writer.writeheader()
        writer.writerows(data)

groups = defaultdict(list)

for r in rows:
    key = (
        r["sample"], r["aggr"],
        r["pattern"], r["mib"]
    )
    groups[key].append(r)

summary = []

for key, data in sorted(groups.items()):
    sample, aggr, pattern, mib = key

    summary.append({
        "sample": sample,
        "aggr": aggr,
        "pattern": pattern,
        "mib": mib,
        "N": len(data),
        "reference_mean": st.mean(
            r["reference_fraction"] for r in data
        ),
        "damon_mean": st.mean(
            r["damon_fraction"] for r in data
        ),
        "MAE_pp": st.mean(
            r["absolute_error_pp"] for r in data
        ),
        "bias_pp": st.mean(
            r["signed_error_pp"] for r in data
        ),
        "median_absolute_error_pp": st.median(
            r["absolute_error_pp"] for r in data
        )
    })

out = source / "analysis"
suffix = "_pilot" if args.limit else ""

write(out / f"page_accuracy{suffix}.csv", rows)
write(out / f"page_summary{suffix}.csv", summary)

print("\n=== PAGE ACCURACY SUMMARY ===")

for r in summary:
    print(r)

print("Completed region comparisons:", len(rows))
