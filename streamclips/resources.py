"""Resource sampling inside the container (cgroup v2, NVML, /proc/net/dev, statvfs)."""

from __future__ import annotations

import os
import time

_nvml = None


def _gpu():
    global _nvml
    try:
        if _nvml is None:
            import pynvml

            pynvml.nvmlInit()
            _nvml = pynvml
        h = _nvml.nvmlDeviceGetHandleByIndex(0)
        util = _nvml.nvmlDeviceGetUtilizationRates(h).gpu
        mem = _nvml.nvmlDeviceGetMemoryInfo(h).used
        return int(util), int(mem)
    except Exception:
        return None, None


def _read_int(path: str, key: str | None = None) -> int | None:
    try:
        with open(path) as fh:
            if key is None:
                return int(fh.read().strip())
            for line in fh:
                k, _, v = line.partition(" ")
                if k == key:
                    return int(v)
    except (OSError, ValueError):
        return None
    return None


def _net(iface: str = "eth0") -> tuple[int | None, int | None]:
    try:
        with open("/proc/net/dev") as fh:
            for line in fh:
                if line.strip().startswith(iface + ":"):
                    parts = line.split(":", 1)[1].split()
                    return int(parts[0]), int(parts[8])
    except OSError:
        pass
    return None, None


def sample(conn, media_root: str) -> dict:
    cpu = _read_int("/sys/fs/cgroup/cpu.stat", "usage_usec")
    mem = _read_int("/sys/fs/cgroup/memory.current")
    util, vram = _gpu()
    rx, tx = _net()
    try:
        st = os.statvfs(media_root)
        used = (st.f_blocks - st.f_bfree) * st.f_frsize
    except OSError:
        used = None
    raw = conn.execute("SELECT COALESCE(SUM(bytes),0) FROM chunks WHERE deleted=0").fetchone()[0]
    recs = conn.execute("SELECT COUNT(*) FROM recordings WHERE ended_at IS NULL").fetchone()[0]
    qlen = conn.execute(
        "SELECT COUNT(*) FROM candidates WHERE status IN ('detected','media_ready','extracted','queued','processing')"
    ).fetchone()[0]
    row = dict(t=time.time(), cpu_usec=cpu, mem_bytes=mem, gpu_util=util, vram_used=vram, net_rx=rx, net_tx=tx,
               media_used=used, raw_bytes=raw, derived_bytes=(used - raw) if used is not None else None,
               recordings=recs, queue_len=qlen)
    conn.execute(
        "INSERT OR REPLACE INTO resource_samples(t,cpu_usec,mem_bytes,gpu_util,vram_used,net_rx,net_tx,media_used,"
        "raw_bytes,derived_bytes,recordings,queue_len) VALUES(:t,:cpu_usec,:mem_bytes,:gpu_util,:vram_used,:net_rx,"
        ":net_tx,:media_used,:raw_bytes,:derived_bytes,:recordings,:queue_len)",
        row,
    )
    return row
