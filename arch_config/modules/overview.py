"""System overview & Arch Linux telemetry module."""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path
from typing import Any

from ..system_io import ConfigManager, run_cmd_capture


def _read_os_release(cfg: ConfigManager) -> dict[str, str]:
    info: dict[str, str] = {}
    text = cfg.read_text("/etc/os-release")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        info[k.strip()] = v.strip().strip('"').strip("'")
    return info


def _read_uptime() -> dict[str, Any]:
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as f:
            seconds = int(float(f.read().split()[0]))
        days, rem = divmod(seconds, 86400)
        hours, rem = divmod(rem, 3600)
        mins, _ = divmod(rem, 60)
        parts = []
        if days:
            parts.append(f"{days} 天")
        if hours:
            parts.append(f"{hours} 小时")
        parts.append(f"{mins} 分钟")
        return {"seconds": seconds, "human": " ".join(parts)}
    except Exception:
        return {"seconds": 0, "human": "未知"}


def _read_memory() -> dict[str, Any]:
    mem: dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                key, val = line.split(":", 1)
                parts = val.strip().split()
                if parts and parts[0].isdigit():
                    mem[key] = int(parts[0])  # KiB
        total_kb = mem.get("MemTotal", 0)
        avail_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
        used_kb = max(0, total_kb - avail_kb)
        pct = round((used_kb / total_kb) * 100, 1) if total_kb else 0.0
        return {
            "total_gib": round(total_kb / (1024 * 1024), 2),
            "used_gib": round(used_kb / (1024 * 1024), 2),
            "available_gib": round(avail_kb / (1024 * 1024), 2),
            "percent": pct,
        }
    except Exception:
        return {"total_gib": 0, "used_gib": 0, "available_gib": 0, "percent": 0}


def _read_cpu() -> dict[str, Any]:
    model = platform.processor() or "Unknown CPU"
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    model = line.split(":", 1)[1].strip()
                    break
    except Exception:
        pass
    cores = os.cpu_count() or 1
    load_avg = [0.0, 0.0, 0.0]
    try:
        load_avg = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    return {"model": model, "cores": cores, "load_avg": load_avg}


def _dir_size_bytes(path: str) -> tuple[int, int]:
    total = 0
    count = 0
    p = Path(path)
    if not p.exists():
        return 0, 0
    try:
        for entry in p.iterdir():
            if entry.is_file():
                try:
                    total += entry.stat().st_size
                    count += 1
                except OSError:
                    pass
    except OSError:
        pass
    return total, count


def _format_bytes(size: int) -> str:
    val = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if val < 1024.0:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} PiB"


def get_overview(cfg: ConfigManager) -> dict[str, Any]:
    os_rel = _read_os_release(cfg)
    hostname = cfg.read_text("/etc/hostname").strip() or platform.node()

    # Package stats via pacman
    rc_q, out_q, _ = run_cmd_capture(["pacman", "-Qq"], timeout=8)
    total_pkgs = len(out_q.splitlines()) if rc_q == 0 else 0

    rc_qm, out_qm, _ = run_cmd_capture(["pacman", "-Qmq"], timeout=8)
    foreign_pkgs = len(out_qm.splitlines()) if rc_qm == 0 else 0

    rc_qdt, out_qdt, _ = run_cmd_capture(["pacman", "-Qdtq"], timeout=8)
    orphan_pkgs = out_qdt.splitlines() if rc_qdt == 0 else []

    rc_qe, out_qe, _ = run_cmd_capture(["pacman", "-Qeq"], timeout=8)
    explicit_pkgs = len(out_qe.splitlines()) if rc_qe == 0 else 0

    # Cache size
    cache_bytes, cache_files = _dir_size_bytes("/var/cache/pacman/pkg")

    # Active mirrors count
    mirror_text = cfg.read_text("/etc/pacman.d/mirrorlist")
    active_mirrors = [
        ln.strip()
        for ln in mirror_text.splitlines()
        if ln.strip().startswith("Server") and "=" in ln
    ]

    # Failed systemd units
    rc_sf, out_sf, _ = run_cmd_capture(
        ["systemctl", "--failed", "--no-legend", "--plain"], timeout=6
    )
    failed_units = [ln.split()[0] for ln in out_sf.splitlines() if ln.strip()] if rc_sf == 0 else []

    # Detected tools
    tools = {
        "pacman": bool(shutil.which("pacman")),
        "paru": bool(shutil.which("paru")),
        "yay": bool(shutil.which("yay")),
        "reflector": bool(shutil.which("reflector")),
        "paccache": bool(shutil.which("paccache")),
        "pkexec": bool(shutil.which("pkexec")),
        "mkinitcpio": bool(shutil.which("mkinitcpio")),
    }

    return {
        "os_name": os_rel.get("PRETTY_NAME", "Arch Linux"),
        "hostname": hostname,
        "kernel": platform.release(),
        "arch": platform.machine(),
        "uptime": _read_uptime(),
        "cpu": _read_cpu(),
        "memory": _read_memory(),
        "is_root": os.geteuid() == 0,
        "dry_run": cfg.dry_run,
        "packages": {
            "total": total_pkgs,
            "official": max(0, total_pkgs - foreign_pkgs),
            "foreign": foreign_pkgs,
            "explicit": explicit_pkgs,
            "orphans": len(orphan_pkgs),
            "orphan_list": orphan_pkgs[:50],
        },
        "cache": {
            "bytes": cache_bytes,
            "human": _format_bytes(cache_bytes),
            "files": cache_files,
        },
        "mirrors": {
            "active_count": len(active_mirrors),
            "primary": active_mirrors[0].split("=", 1)[1].strip() if active_mirrors else "",
        },
        "failed_units": failed_units,
        "tools": tools,
        "backups_count": len(cfg.list_backups()),
    }
