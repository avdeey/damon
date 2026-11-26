import json
import re
from collections import Counter, defaultdict

directory = "/root/x4-damon/results/damon"

with open(f"{directory}/test_metadata.json", encoding="utf-8") as f:
    metadata = json.load(f)

regions = metadata["regions"]
stats = {
    name: {
        "events": 0,
        "accesses": Counter(),
        "ages": Counter(),
        "overlap_bytes": 0,
    }
    for name in regions
}

pattern = re.compile(
    r"damon_aggregated: target_id=(\d+) nr_regions=(\d+) "
    r"(\d+)-(\d+): (\d+) (\d+)"
)

total_events = 0
matched_lines = 0

with open(f"{directory}/test_trace.log", encoding="utf-8") as f:
    for line in f:
        match = pattern.search(line)
        if not match:
            continue

        target_id, nr_regions, start, end, accesses, age = map(
            int, match.groups()
        )
        total_events += 1

        for name, region in regions.items():
            left = max(start, region["start"])
            right = min(end, region["end"])

            if left < right:
                matched_lines += 1
                item = stats[name]
                item["events"] += 1
                item["accesses"][accesses] += 1
                item["ages"][age] += 1
                item["overlap_bytes"] += right - left

print("Всего разобранных событий:", total_events)
print("Строк с пересечением известных диапазонов:", matched_lines)

for name, region in regions.items():
    item = stats[name]
    print(f"\n=== {name.upper()} ===")
    print(f"Эталонный диапазон: {region['start']} - {region['end']}")
    print(f"Период обращения: {region['period_s']} с")
    print(f"Число пересекающихся событий: {item['events']}")
    print(f"Суммарная длина пересечений: {item['overlap_bytes']} байт")
    print("Распределение nr_accesses:", dict(sorted(item["accesses"].items())))
    print("Распределение age:", dict(sorted(item["ages"].items())))
