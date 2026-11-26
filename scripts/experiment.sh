#!/bin/bash
set -euo pipefail

ROOT=/root/damon
cd "$ROOT"

BASE=/sys/kernel/mm/damon/admin/kdamonds/0
CTX="$BASE/contexts/0"
INT="$CTX/monitoring_attrs/intervals"
EVENT=/sys/kernel/tracing/events/damon/damon_aggregated/enable
TRACE=/sys/kernel/tracing/trace
PIPE=/sys/kernel/tracing/trace_pipe

[ "$(id -u)" -eq 0 ] || { echo "Запусти от root"; exit 1; }
[ -f src/x4_workload.py ] || { echo "Нет src/x4_workload.py"; exit 1; }
[ -f src/reference.json ] || { echo "Нет эталона reference.json"; exit 1; }
[ -w "$BASE/state" ] || { echo "Нет доступа к состоянию DAMON"; exit 1; }
[ -w "$EVENT" ] || { echo "Нет доступа к tracepoint DAMON"; exit 1; }

STAMP=$(date +%Y%m%d_%H%M%S)
OUT="$ROOT/results/full_$STAMP"
mkdir -p "$OUT"
printf '%s\n' "$OUT" > "$ROOT/results/LAST_FULL_EXPERIMENT.txt"

echo 'mode,sample_us,repeat,elapsed_s,exit_code' > "$OUT/timings.csv"
echo 1 > "$EVENT"

run_one() {
    local mode="$1" sample="$2" n="$3"
    local name="${mode}_s${sample}_r$(printf '%02d' "$n")"
    local dir="$OUT/$name"
    local gate="$dir/gate"
    local pid reader start end elapsed rc=0

    mkdir -p "$dir"
    cp src/reference.json "$dir/reference.json"
    rm -f "$gate" "$dir/workload.json"

    python3 src/x4_workload.py \
        --duration 30 \
        --metadata "$dir/workload.json" \
        --gate "$gate" > "$dir/workload.log" 2>&1 &
    pid=$!

    for i in $(seq 1 100); do
        [ -s "$dir/workload.json" ] && break
        kill -0 "$pid" 2>/dev/null || {
            echo "Ошибка запуска: $name"
            cat "$dir/workload.log"
            return 1
        }
        sleep 0.1
    done
    [ -s "$dir/workload.json" ] || {
        echo "Не появился workload.json: $name"
        kill "$pid" 2>/dev/null || true
        return 1
    }

    if [ "$mode" != "baseline" ]; then
        echo off > "$BASE/state" 2>/dev/null || true
        echo 1 > "$CTX/targets/nr_targets"
        echo "$pid" > "$CTX/targets/0/pid_target"
        echo "$sample" > "$INT/sample_us"
        echo 100000 > "$INT/aggr_us"
        echo 1000000 > "$INT/update_us"
        echo > "$TRACE"
        cat "$PIPE" > "$dir/trace.log" &
        reader=$!
        sleep 0.2
        echo on > "$BASE/state"
    fi

    start=$(date +%s.%N)
    touch "$gate"
    wait "$pid" || rc=$?
    end=$(date +%s.%N)
    elapsed=$(python3 -c \
        'import sys; print(f"{float(sys.argv[2])-float(sys.argv[1]):.6f}")' \
        "$start" "$end")

    if [ "$mode" != "baseline" ]; then
        echo off > "$BASE/state" 2>/dev/null || true
        sleep 0.2
        kill "$reader" 2>/dev/null || true
        wait "$reader" 2>/dev/null || true
    fi

    printf '%s\n' "$elapsed" > "$dir/elapsed_s.txt"
    printf '%s\n' "$rc" > "$dir/exit_code.txt"
    printf '%s,%s,%s,%s,%s\n' "$mode" "$sample" "$n" "$elapsed" "$rc" \
        >> "$OUT/timings.csv"
    echo "Готово: $name; время=${elapsed}s; код=$rc"
    [ "$rc" -eq 0 ]
}

for n in $(seq 1 20); do run_one baseline 0 "$n"; done
for sample in 5000 20000 50000; do
    for n in $(seq 1 20); do run_one damon "$sample" "$n"; done
done

echo "Результаты: $OUT"
