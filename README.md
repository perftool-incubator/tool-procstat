# tool-procstat
[![CI Actions Status](https://github.com/perftool-incubator/tool-procstat/workflows/crucible-ci/badge.svg)](https://github.com/perftool-incubator/tool-procstat/actions)

Collects and post-processes files from the `/proc` filesystem for the [crucible](https://github.com/perftool-incubator/crucible) performance testing framework.

## Data Collected

Procstat periodically snapshots `/proc` files during test execution. The default set is:

| /proc File | Data |
|------------|------|
| interrupts | Per-CPU interrupt counts (post-processed into interrupt rates) |
| vmstat | Virtual memory statistics |
| slabinfo | Kernel slab allocator statistics |
| softirqs | Software interrupt counts |
| meminfo | System memory usage |
| schedstat | Scheduler statistics |
| net/softnet_stat | Per-CPU packet processing, dropped, and time-squeeze counts (post-processed into rates) |
| net/snmp | IP/UDP/TCP counters (post-processed into host-global rates) |
| net/udp | Per-socket rows (post-processed into a best-effort global drops rate) |

## Configuration

## CDM metrics

The post-processor emits the following metrics into `source: procstat`:

| Type | Class | Breakout | Notes |
|------|-------|----------|-------|
| `interrupts-sec` | throughput | package, die, core, thread, cpu, irq, type, desc | per-IRQ per-CPU interrupt rate |
| `processed-sec` | throughput | package, die, core, thread, num | net/softnet_stat packets processed per CPU |
| `dropped-sec` | throughput | package, die, core, thread, num | net/softnet_stat dropped per CPU |
| `time-squeeze-sec` | throughput | package, die, core, thread, num | net/softnet_stat time-squeeze events per CPU |
| `udp-in-datagrams-sec` | throughput | (global) | Udp InDatagrams |
| `udp-in-errors-sec` | throughput | (global) | Udp InErrors (includes RcvbufErrors) |
| `udp-rcvbuf-errors-sec` | throughput | (global) | Udp RcvbufErrors — socket receive-queue overflow, the classic UDP-loss localization signal |
| `udp-no-ports-sec` | throughput | (global) | Udp NoPorts |
| `udp-sndbuf-errors-sec` | throughput | (global) | Udp SndbufErrors |
| `udp-mem-errors-sec` | throughput | (global) | Udp MemErrors |
| `ip-in-delivers-sec` | throughput | (global) | Ip InDelivers |
| `ip-in-discards-sec` | throughput | (global) | Ip InDiscards |
| `ip-in-hdr-errors-sec` | throughput | (global) | Ip InHdrErrors |
| `tcp-in-segs-sec` | throughput | (global) | Tcp InSegs |
| `tcp-out-segs-sec` | throughput | (global) | Tcp OutSegs |
| `tcp-retrans-segs-sec` | throughput | (global) | Tcp RetransSegs |
| `udp-socket-drops-sec` | throughput | (global) | best-effort: delta of the per-socket `drops` column summed across `net/udp` rows; only meaningful while the socket set is stable (socket churn makes the raw sum go backwards, in which case the interval is skipped) |

`procstat-start` defaults to collecting `net/snmp` and `net/udp` in addition to the original file set. The global counters have an empty `names` breakout, like the iperf metrics.

The start script accepts two parameters:
- `--files <list>` — Comma-separated list of /proc files to collect (default: `interrupts,vmstat,slabinfo,softirqs,meminfo,schedstat,net/softnet_stat,net/snmp,net/udp`)
- `--interval <seconds>` — Collection interval in seconds (default: `3`)

## Integration

Procstat runs as a profiler tool on endpoint nodes. It is allowed on profiler, master, and worker collector roles but blocked on client and server roles. The post-processor (`procstat-post-process`) derives interrupt-rate metrics from the raw snapshots using parallel processing.

### rickshaw.json
Defines how procstat integrates with rickshaw: which files to deploy to engines, which endpoint/collector-type combinations are allowed or blocked, and the post-processing script.
