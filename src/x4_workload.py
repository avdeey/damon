#!/usr/bin/env python3
import argparse
import ctypes
import json
import os
import time

MIB = 1024 * 1024
PAGE = 4096
REGION = 16 * MIB
TOTAL = 48 * MIB


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=float, default=30)
    parser.add_argument("--metadata", required=True)
    parser.add_argument("--gate", required=True)
    args = parser.parse_args()

    memory = bytearray(TOTAL)
    for offset in range(0, TOTAL, PAGE):
        memory[offset] = 1

    base = ctypes.addressof(ctypes.c_char.from_buffer(memory))
    regions = {
        "hot": {"start": base, "end": base + REGION, "period_s": 0.05},
        "warm": {"start": base + REGION, "end": base + 2 * REGION, "period_s": 0.5},
        "cold": {"start": base + 2 * REGION, "end": base + 3 * REGION, "period_s": 2.0},
    }

    metadata = {
        "pid": os.getpid(),
        "memory_bytes": TOTAL,
        "page_stride_bytes": PAGE,
        "regions": regions,
        "duration_requested_s": args.duration,
        "pattern": {
            "hot": "scan every 0.05 seconds",
            "warm": "scan every 0.5 seconds",
            "cold": "scan every 2 seconds",
        },
    }

    with open(args.metadata, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)
        f.write("\n")

    print(f"READY pid={os.getpid()}", flush=True)

    while not os.path.exists(args.gate):
        time.sleep(0.01)

    def scan(name):
        start = regions[name]["start"] - base
        end = regions[name]["end"] - base
        for offset in range(start, end, PAGE):
            memory[offset] = (memory[offset] + 1) & 255

    start_time = time.perf_counter()
    deadline = start_time + args.duration
    next_scan = {name: start_time for name in regions}
    scans = {name: 0 for name in regions}

    while time.perf_counter() < deadline:
        now = time.perf_counter()
        due = [name for name in ("hot", "warm", "cold") if now >= next_scan[name]]

        if not due:
            time.sleep(0.001)
            continue

        for name in due:
            scan(name)
            scans[name] += 1
            next_scan[name] += regions[name]["period_s"]

    print(json.dumps({
        "pid": os.getpid(),
        "elapsed_s": round(time.perf_counter() - start_time, 4),
        "scans": scans,
    }, indent=2), flush=True)


if __name__ == "__main__":
    main()
