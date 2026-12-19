"""Systemd services management and Arch Linux package maintenance module."""

from __future__ import annotations

import re
import shutil
from typing import Any

from ..system_io import ConfigManager, run_cmd_capture

ALLOWED_SERVICE_ACTIONS = {"start", "stop", "restart", "enable", "disable", "reload"}
_UNIT_NAME_RE = re.compile(r"^[A-Za-z0-9@._:-]+\.(service|timer|socket)$")


def list_services(search: str = "", state_filter: str = "all", limit: int = 120) -> dict[str, Any]:
    """List systemd services with active/enabled status."""
    rc_u, out_u, _ = run_cmd_capture(
        ["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager"],
        timeout=10,
    )
    rc_f, out_f, _ = run_cmd_capture(
        ["systemctl", "list-unit-files", "--type=service", "--no-legend", "--plain", "--no-pager"],
        timeout=10,
    )

    enabled_map: dict[str, str] = {}
    if rc_f == 0:
        for line in out_f.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                enabled_map[parts[0]] = parts[1]

    units_map: dict[str, dict[str, Any]] = {}
    if rc_u == 0:
        for line in out_u.splitlines():
            parts = line.split(None, 4)
            if len(parts) >= 4:
                name, load, active, sub = parts[0], parts[1], parts[2], parts[3]
                desc = parts[4].strip() if len(parts) > 4 else ""
                units_map[name] = {
                    "name": name,
                    "load": load,
                    "active": active,
                    "sub": sub,
                    "enabled": enabled_map.get(name, "static"),
                    "description": desc,
                }

    # Include notable enabled/disabled unit files that aren't currently loaded
    for name, state in enabled_map.items():
        if name not in units_map and "@" not in name and state in ("enabled", "disabled"):
            units_map[name] = {
                "name": name,
                "load": "unloaded",
                "active": "inactive",
                "sub": "dead",
                "enabled": state,
                "description": "",
            }

    items = list(units_map.values())
    q = search.strip().lower()
    if q:
        items = [
            u for u in items
            if q in u["name"].lower() or q in u["description"].lower()
        ]
    if state_filter == "running":
        items = [u for u in items if u["active"] == "active"]
    elif state_filter == "failed":
        items = [u for u in items if u["active"] == "failed"]
    elif state_filter == "enabled":
        items = [u for u in items if u["enabled"] == "enabled"]

    # Sort failed first, then active, then enabled, then alphabetical
    def sort_key(u: dict[str, Any]) -> tuple[int, int, str]:
        if u["active"] == "failed":
            return (0, 0, u["name"])
        if u["active"] == "active":
            return (1, 0 if u["enabled"] == "enabled" else 1, u["name"])
        return (2, 0 if u["enabled"] == "enabled" else 1, u["name"])

    items.sort(key=sort_key)
    total = len(items)
    return {"services": items[:limit], "total": total}


def control_service(
    cfg: ConfigManager,
    unit: str,
    action: str,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    unit_clean = unit.strip()
    action_clean = action.strip().lower()
    if action_clean not in ALLOWED_SERVICE_ACTIONS:
        return {"ok": False, "error": f"不支持的操作: {action}"}
    if not _UNIT_NAME_RE.match(unit_clean):
        return {"ok": False, "error": f"非法服务单元名称: {unit}"}
    return cfg.run_privileged_action(
        ["systemctl", action_clean, unit_clean],
        description=f"执行 systemctl {action_clean} {unit_clean}",
        dry_run=dry_run,
    )


def get_maintenance_info() -> dict[str, Any]:
    rc_o, out_o, _ = run_cmd_capture(["pacman", "-Qdtq"], timeout=8)
    orphans = [ln.strip() for ln in out_o.splitlines() if ln.strip()] if rc_o == 0 else []

    rc_f, out_f, _ = run_cmd_capture(["systemctl", "--failed", "--no-legend", "--plain"], timeout=6)
    failed = [ln.split()[0] for ln in out_f.splitlines() if ln.strip()] if rc_f == 0 else []

    return {
        "orphans": orphans,
        "failed_units": failed,
        "has_paccache": bool(shutil.which("paccache")),
        "has_reflector": bool(shutil.which("reflector")),
    }


def run_maintenance_action(
    cfg: ConfigManager,
    action: str,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    if action == "sync_db":
        return cfg.run_privileged_action(["pacman", "-Sy"], description="同步 Pacman 软件源数据库", dry_run=dry_run)
    if action == "clean_cache_keep2":
        if shutil.which("paccache"):
            return cfg.run_privileged_action(["paccache", "-rk2"], description="清理旧包缓存（保留最近 2 个版本）", dry_run=dry_run)
        return cfg.run_privileged_action(["pacman", "-Sc", "--noconfirm"], description="清理未安装软件包的缓存", dry_run=dry_run)
    if action == "remove_orphans":
        rc, out, _ = run_cmd_capture(["pacman", "-Qdtq"], timeout=8)
        orphans = [ln.strip() for ln in out.splitlines() if ln.strip()] if rc == 0 else []
        if not orphans:
            return {"ok": True, "message": "当前没有需要清理的孤立包"}
        return cfg.run_privileged_action(
            ["pacman", "-Rns", "--noconfirm", *orphans],
            description=f"清理 {len(orphans)} 个孤立软件包",
            dry_run=dry_run,
        )
    if action == "rebuild_initramfs":
        return cfg.run_privileged_action(["mkinitcpio", "-P"], description="重新生成所有内核的 initramfs 镜像", dry_run=dry_run)
    return {"ok": False, "error": f"未知维护操作: {action}"}
