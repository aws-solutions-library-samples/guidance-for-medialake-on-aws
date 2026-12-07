# shellcheck shell=bash
# Run independent test suites concurrently, one process each, using the job's CPUs.
#
# Sourced by the suite runners in scripts/ci/. Each suite already runs in its own process (that is
# how they stay isolated from each other's module state and environment), so running several at
# once changes when they run, not what they see.
#
#   ci_cpus                 the CPUs this job may use: the cgroup quota (what the runner size grants),
#                           else the CPUs it may be scheduled on. `nproc` alone can report the whole
#                           host inside a container.
#   ci_mem_mb               the memory limit in MiB (cgroup), else MemAvailable.
#   ci_jobs [per_job_mb]    how many suites to run at once: $CI_JOBS if set, else ci_cpus, in both
#                           cases capped so that each one has per_job_mb of memory (default 1024).
#   run_pool NAME_FN JOBS UNIT...
#                           runs `NAME_FN UNIT` for every UNIT, JOBS at a time. Each one's output is
#                           buffered and printed whole, in UNIT order, so logs read as they did when
#                           the suites ran one after another. Lines a unit prints that start with
#                           "@@result " are not shown; the caller reads them from $POOL_RESULTS.
#
# A unit function reports its outcome by printing one line: "@@result <kind> <label>", where kind is
# what the caller collects (fail, pass-unexpected, tolerated, ...). Exit status is ignored.

ci_cpus() {
    local quota period n
    if [ -r /sys/fs/cgroup/cpu.max ]; then                      # cgroup v2: "<quota> <period>" or "max <period>"
        read -r quota period < /sys/fs/cgroup/cpu.max
        if [ "$quota" != max ] && [ "${period:-0}" -gt 0 ]; then
            n=$(( (quota + period - 1) / period ))
        fi
    elif [ -r /sys/fs/cgroup/cpu/cpu.cfs_quota_us ]; then       # cgroup v1
        quota=$(cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us); period=$(cat /sys/fs/cgroup/cpu/cpu.cfs_period_us)
        if [ "$quota" -gt 0 ] && [ "$period" -gt 0 ]; then
            n=$(( (quota + period - 1) / period ))
        fi
    fi
    local sched; sched=$(nproc 2>/dev/null || echo 1)
    if [ -z "${n:-}" ] || [ "$n" -gt "$sched" ]; then n=$sched; fi
    [ "$n" -ge 1 ] || n=1
    printf '%s\n' "$n"
}

ci_mem_mb() {
    local limit=""
    if [ -r /sys/fs/cgroup/memory.max ]; then limit=$(cat /sys/fs/cgroup/memory.max)
    elif [ -r /sys/fs/cgroup/memory/memory.limit_in_bytes ]; then limit=$(cat /sys/fs/cgroup/memory/memory.limit_in_bytes)
    fi
    local avail; avail=$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 2048)
    if [ -n "$limit" ] && [ "$limit" != max ] && [ "$limit" -lt 9000000000000000000 ]; then
        limit=$(( limit / 1048576 ))
        [ "$limit" -lt "$avail" ] && avail=$limit
    fi
    printf '%s\n' "$avail"
}

ci_jobs() {
    local per="${1:-1024}" n mem cap
    n="${CI_JOBS:-$(ci_cpus)}"; mem=$(ci_mem_mb); cap=$(( mem / per ))
    [ "$cap" -ge 1 ] || cap=1
    [ "$n" -gt "$cap" ] && n=$cap
    printf '%s\n' "$n"
}

POOL_RESULTS=()

run_pool() {
    local fn="$1" jobs="$2"; shift 2
    local dir i=0 unit
    dir=$(mktemp -d)
    local -a units=("$@")
    for unit in "${units[@]}"; do
        while [ "$(jobs -rp | wc -l)" -ge "$jobs" ]; do wait -n 2>/dev/null || true; done
        ( "$fn" "$unit" > "$dir/$i.out" 2>&1 ) &
        i=$((i + 1))
    done
    wait
    POOL_RESULTS=()
    for i in "${!units[@]}"; do
        grep -v '^@@result ' "$dir/$i.out" || true
        while read -r _ kind label; do POOL_RESULTS+=("$kind $label"); done < <(grep '^@@result ' "$dir/$i.out")
    done
    rm -rf "$dir"
}

# pool_collect KIND  ->  the labels reported with that kind, one per line (labels may contain spaces).
#   mapfile -t failures < <(pool_collect fail)
pool_collect() {
    local want="$1" entry
    [ "${#POOL_RESULTS[@]}" -gt 0 ] || return 0
    for entry in "${POOL_RESULTS[@]}"; do
        [ "${entry%% *}" = "$want" ] && printf '%s\n' "${entry#* }"
    done
    return 0
}
