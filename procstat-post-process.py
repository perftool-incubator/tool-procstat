#!/usr/bin/env python3
# -*- mode: python; indent-tabs-mode: nil; python-indent-level: 4 -*-
# vim: autoindent tabstop=4 shiftwidth=4 expandtab softtabstop=4 filetype=python

import os
import re
import sys
import threading
from pathlib import Path

TOOLBOX_HOME = os.environ.get("TOOLBOX_HOME")
if TOOLBOX_HOME:
    sys.path.append(str(Path(TOOLBOX_HOME) / "python"))

from toolbox.cdm_metrics import CDMMetrics
from toolbox.fileio import open_read_text_file
from toolbox.system_cpu_topology import build_cpu_topology, get_cpu_topology


def process_interrupts(fork_idx, num_forks, log_file, cpu_topo):
    metrics = CDMMetrics()
    desc = {"class": "throughput", "source": "procstat", "type": "interrupts-sec"}
    curr_timestamp_ms = None
    prev_timestamp_ms = None
    cpu_ids = []
    curr_irq_counts = {}
    prev_irq_counts = {}
    first_cpu_idx = 0
    last_cpu_idx = 0
    cpu_topo_cache = {}
    metric_idx_cache = {}  # (irq, cpu) -> idx, avoids repeated label lookup

    try:
        fh, _ = open_read_text_file(log_file)
    except FileNotFoundError:
        print(f"ERROR: could not open {log_file}")
        return

    for line in fh:
        line = line.rstrip("\n")

        m = re.match(r'^\s+(CPU\d+\s+)+', line)
        if m:
            cpu_ids = [int(x) for x in re.findall(r'CPU(\d+)', line)]
            num_cpus = len(cpu_ids)
            first_cpu_idx = int(fork_idx * (num_cpus / num_forks))
            last_cpu_idx = int((fork_idx + 1) * (num_cpus / num_forks))
            if last_cpu_idx > num_cpus:
                last_cpu_idx = num_cpus
            continue

        m = re.match(r'^DATE:(\d+\.\d+)$', line)
        if m:
            if curr_timestamp_ms is not None:
                prev_timestamp_ms = curr_timestamp_ms
            curr_timestamp_ms = int(float(m.group(1)) * 1000)
            continue

        m = re.match(r'^\s*([A-Z]{3}|[0-9]+):([^a-z,A-Z]+)(.*)', line)
        if m:
            irq = m.group(1)
            counts_str = m.group(2)
            extra = m.group(3)
            counts = counts_str.split()
            parts = extra.split(None, 2)
            irq_type = parts[0] if len(parts) > 0 else ""
            irq_desc = parts[2] if len(parts) > 2 else ""

            for cpu_idx in range(first_cpu_idx, last_cpu_idx):
                if cpu_idx >= len(cpu_ids) or cpu_idx >= len(counts):
                    continue
                cpu = cpu_ids[cpu_idx]
                curr_count = int(counts[cpu_idx])

                if irq in prev_irq_counts and cpu in prev_irq_counts[irq]:
                    irq_diff = curr_count - prev_irq_counts[irq][cpu]
                    time_diff_sec = (curr_timestamp_ms - prev_timestamp_ms) / 1000
                    if time_diff_sec > 0:
                        ints_sec = irq_diff / time_diff_sec
                        cache_key = (irq, cpu)
                        if cache_key in metric_idx_cache:
                            metrics.log_sample_by_idx(
                                metric_idx_cache[cache_key], ints_sec, curr_timestamp_ms
                            )
                        elif ints_sec != 0:
                            # Skip zero-value cold-path registrations: a metric
                            # that is zero on its first occurrence will always be
                            # purged by finish_samples anyway. Registering it just
                            # to purge it wastes memory and finish_samples time.
                            if cpu not in cpu_topo_cache:
                                cpu_topo_cache[cpu] = get_cpu_topology(cpu, cpu_topo)
                            package, die, core, thread = cpu_topo_cache[cpu]
                            names = {
                                "package": package, "die": die, "core": core,
                                "thread": thread, "cpu": cpu, "irq": irq,
                                "type": irq_type, "desc": irq_desc,
                            }
                            sample = {"value": ints_sec, "end": curr_timestamp_ms}
                            idx = metrics.log_sample(str(fork_idx), desc, names, sample)
                            metric_idx_cache[cache_key] = idx

                prev_irq_counts.setdefault(irq, {})[cpu] = curr_count

    fh.close()
    metrics.finish_samples()


def process_softnet_stat(log_file, cpu_topo, file_id):
    metrics = CDMMetrics()
    curr_timestamp_ms = None
    prev_timestamp_ms = None
    prev_counts = {}

    metric_names = {
        0: "processed-sec",
        1: "dropped-sec",
        2: "time-squeeze-sec",
    }

    try:
        fh, _ = open_read_text_file(log_file)
    except FileNotFoundError:
        print(f"ERROR: could not open {log_file}")
        return

    for line in fh:
        line = line.rstrip("\n")

        m = re.match(r'^DATE:(\d+\.\d+)$', line)
        if m:
            if curr_timestamp_ms is not None:
                prev_timestamp_ms = curr_timestamp_ms
            curr_timestamp_ms = int(float(m.group(1)) * 1000)
            continue

        fields = line.split()
        if len(fields) < 13:
            continue
        try:
            cpu = int(fields[12], 16)
        except (ValueError, IndexError):
            continue

        for col_idx, metric_type in metric_names.items():
            try:
                curr_count = int(fields[col_idx], 16)
            except (ValueError, IndexError):
                continue

            key = (cpu, col_idx)
            if prev_timestamp_ms is not None and key in prev_counts:
                time_diff_sec = (curr_timestamp_ms - prev_timestamp_ms) / 1000
                if time_diff_sec > 0:
                    rate = (curr_count - prev_counts[key]) / time_diff_sec
                    package, die, core, thread = get_cpu_topology(cpu, cpu_topo)
                    desc = {
                        "class": "throughput",
                        "source": "procstat",
                        "type": metric_type,
                    }
                    names = {
                        "package": package, "die": die, "core": core,
                        "thread": thread, "num": cpu,
                    }
                    sample = {"value": rate, "end": curr_timestamp_ms}
                    metrics.log_sample(file_id, desc, names, sample)

            prev_counts[key] = curr_count

    fh.close()
    metrics.finish_samples()


# (protocol, field name) -> CDM metric type. Protocol matching is exact, so
# Udp does not pick up UdpLite counters (same field names, different protocol).
SNMP_METRICS = {
    ("Udp", "InDatagrams"): "udp-in-datagrams-sec",
    ("Udp", "InErrors"): "udp-in-errors-sec",
    ("Udp", "RcvbufErrors"): "udp-rcvbuf-errors-sec",
    ("Udp", "NoPorts"): "udp-no-ports-sec",
    ("Udp", "SndbufErrors"): "udp-sndbuf-errors-sec",
    ("Udp", "MemErrors"): "udp-mem-errors-sec",
    ("Ip", "InDelivers"): "ip-in-delivers-sec",
    ("Ip", "InDiscards"): "ip-in-discards-sec",
    ("Ip", "InHdrErrors"): "ip-in-hdr-errors-sec",
    ("Tcp", "InSegs"): "tcp-in-segs-sec",
    ("Tcp", "OutSegs"): "tcp-out-segs-sec",
    ("Tcp", "RetransSegs"): "tcp-retrans-segs-sec",
}


def _finalize_snmp_snapshot(metrics, snapshot, snapshot_ts, prev_snapshot, prev_ts, file_id):
    """Compute per-second rates for all mapped counters in one snapshot.

    Counters are kernel-wide and cumulative since boot. Intervals where a
    counter went backwards (reset or wrap) are skipped rather than emitting
    a bogus negative rate.
    """
    if prev_snapshot is None:
        return
    time_diff_sec = (snapshot_ts - prev_ts) / 1000
    if time_diff_sec <= 0:
        return
    for (proto, field), metric_type in SNMP_METRICS.items():
        curr = snapshot.get(proto, {}).get(field)
        prev = prev_snapshot.get(proto, {}).get(field)
        if curr is None or prev is None or curr < prev:
            continue
        rate = (curr - prev) / time_diff_sec
        desc = {"class": "throughput", "source": "procstat", "type": metric_type}
        # These counters are host-global; no breakout names
        names = {}
        sample = {"value": rate, "end": snapshot_ts}
        metrics.log_sample(file_id, desc, names, sample)


def process_net_snmp(log_file, file_id):
    metrics = CDMMetrics()
    prev_snapshot = None
    prev_ts = None
    snapshot = {}
    snapshot_ts = None
    headers = {}

    try:
        fh, _ = open_read_text_file(log_file)
    except FileNotFoundError:
        print(f"ERROR: could not open {log_file}")
        return

    def flush():
        nonlocal snapshot, snapshot_ts, prev_snapshot, prev_ts
        if snapshot_ts is None:
            return
        _finalize_snmp_snapshot(metrics, snapshot, snapshot_ts, prev_snapshot, prev_ts, file_id)
        prev_snapshot = snapshot
        prev_ts = snapshot_ts
        snapshot = {}
        snapshot_ts = None

    for line in fh:
        line = line.rstrip("\n")

        m = re.match(r'^DATE:(\d+\.\d+)$', line)
        if m:
            flush()
            snapshot_ts = int(float(m.group(1)) * 1000)
            continue

        m = re.match(r'^([A-Za-z][A-Za-z0-9]*):\s*(.*)$', line)
        if not m:
            continue
        proto, rest = m.group(1), m.group(2).split()
        if not rest:
            continue
        if all(re.match(r'^-?\d+$', tok) for tok in rest):
            # values line: pair with the most recent header line for this protocol
            header = headers.get(proto)
            if header:
                values = {}
                for field, tok in zip(header, rest):
                    try:
                        values[field] = int(tok)
                    except ValueError:
                        pass
                snapshot[proto] = values
        else:
            headers[proto] = rest

    flush()
    fh.close()
    metrics.finish_samples()


def process_net_udp(log_file, file_id):
    """Best-effort: sum the per-socket drops column across all rows per snapshot.

    sk_drops counts packets dropped at socket enqueue time (e.g. receive queue
    full). The sum is only comparable between samples while the socket set is
    stable; if the sum goes backwards (socket churn) the interval is skipped.
    """
    metrics = CDMMetrics()
    desc = {"class": "throughput", "source": "procstat", "type": "udp-socket-drops-sec"}
    prev_sum = None
    prev_ts = None
    curr_sum = 0
    curr_ts = None

    try:
        fh, _ = open_read_text_file(log_file)
    except FileNotFoundError:
        print(f"ERROR: could not open {log_file}")
        return

    def flush():
        nonlocal curr_sum, curr_ts, prev_sum, prev_ts
        if curr_ts is None:
            return
        if prev_ts is not None and prev_sum is not None:
            time_diff_sec = (curr_ts - prev_ts) / 1000
            if time_diff_sec > 0 and curr_sum >= prev_sum:
                rate = (curr_sum - prev_sum) / time_diff_sec
                names = {}
                sample = {"value": rate, "end": curr_ts}
                metrics.log_sample(file_id, desc, names, sample)
        prev_sum = curr_sum
        prev_ts = curr_ts
        curr_sum = 0
        curr_ts = None

    row_re = re.compile(r'^\s*\d+:\s+')
    for line in fh:
        line = line.rstrip("\n")

        m = re.match(r'^DATE:(\d+\.\d+)$', line)
        if m:
            flush()
            curr_ts = int(float(m.group(1)) * 1000)
            continue

        if row_re.match(line):
            fields = line.split()
            if not fields:
                continue
            try:
                # drops is the last column and is printed in decimal
                curr_sum += int(fields[-1], 10)
            except ValueError:
                continue

    flush()
    fh.close()
    metrics.finish_samples()


def main():
    num_forks = 4
    data_dir = "proc"

    if not os.path.isdir(data_dir):
        print(f"ERROR: {data_dir} directory not found")
        return

    cpu_topo = build_cpu_topology("sys/devices/system/cpu")

    for entry in sorted(os.listdir(data_dir)):
        if entry in ("interrupts", "interrupts.xz"):
            log_file = os.path.join(data_dir, entry)
            threads = []
            for i in range(num_forks):
                t = threading.Thread(
                    target=process_interrupts,
                    args=(i, num_forks, log_file, cpu_topo),
                )
                t.start()
                threads.append(t)
            for t in threads:
                t.join()
            break

    net_dir = os.path.join(data_dir, "net")
    if os.path.isdir(net_dir):
        for entry in sorted(os.listdir(net_dir)):
            if entry.startswith("snmp"):
                log_file = os.path.join(net_dir, entry)
                print(f"Processing net/snmp from {log_file}")
                process_net_snmp(log_file, "net-snmp")
                break

        for entry in sorted(os.listdir(net_dir)):
            if entry.startswith("udp") and not entry.startswith("udp_"):
                log_file = os.path.join(net_dir, entry)
                print(f"Processing net/udp from {log_file}")
                process_net_udp(log_file, "net-udp")
                break

        for entry in sorted(os.listdir(net_dir)):
            if entry.startswith("softnet_stat"):
                log_file = os.path.join(net_dir, entry)
                print(f"Processing softnet_stat from {log_file}")
                process_softnet_stat(log_file, cpu_topo, "softnet")
                break

    print("procstat post-processing complete")


if __name__ == "__main__":
    main()
