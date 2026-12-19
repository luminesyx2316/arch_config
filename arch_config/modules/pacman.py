"""Arch Linux /etc/pacman.conf format-preserving parser and editor."""

from __future__ import annotations

import re
from typing import Any

from ..system_io import ConfigManager

PACMAN_CONF_PATH = "/etc/pacman.conf"

BOOL_OPTIONS = [
    "Color",
    "ILoveCandy",
    "VerbosePkgLists",
    "CheckSpace",
    "NoProgressBar",
    "DisableDownloadTimeout",
    "UseSyslog",
]

KV_OPTIONS = [
    "ParallelDownloads",
    "SigLevel",
    "LocalFileSigLevel",
    "HoldPkg",
    "IgnorePkg",
    "IgnoreGroup",
    "NoUpgrade",
    "NoExtract",
    "Architecture",
]

STANDARD_REPOS = [
    {"name": "core", "desc": "Arch Linux 核心基础系统仓库"},
    {"name": "extra", "desc": "Arch Linux 官方扩展与桌面软件包仓库"},
    {"name": "multilib", "desc": "64 位系统运行 32 位软件（Steam/Wine 等）所需仓库"},
    {"name": "core-testing", "desc": "核心仓库测试分支（尝鲜/风险较高）"},
    {"name": "extra-testing", "desc": "扩展仓库测试分支（尝鲜/风险较高）"},
    {"name": "multilib-testing", "desc": "32 位兼容库测试分支"},
]

ARCHLINUXCN_MIRRORS = [
    {"name": "中科大 USTC", "server": "https://mirrors.ustc.edu.cn/archlinuxcn/$arch"},
    {"name": "清华大学 TUNA", "server": "https://mirrors.tuna.tsinghua.edu.cn/archlinuxcn/$arch"},
    {"name": "北京外国语大学 BFSU", "server": "https://mirrors.bfsu.edu.cn/archlinuxcn/$arch"},
    {"name": "南京大学 NJU", "server": "https://mirrors.nju.edu.cn/archlinuxcn/$arch"},
    {"name": "上海交大 SJTUG", "server": "https://mirror.sjtu.edu.cn/archlinuxcn/$arch"},
    {"name": "ArchLinuxCN 官方全球 CDN", "server": "https://repo.archlinuxcn.org/$arch"},
]

_SECTION_RE = re.compile(r"^\s*(#?)\s*\[([^\]]+)\]\s*$")
_KV_RE = re.compile(r"^\s*(#?)\s*([A-Za-z][A-Za-z0-9_]*)\s*(?:=\s*(.*))?$")


def parse_pacman_conf(text: str) -> dict[str, Any]:
    """Parse /etc/pacman.conf into structured options and repositories."""
    options: dict[str, Any] = {opt: False for opt in BOOL_OPTIONS}
    for k in KV_OPTIONS:
        options[k] = ""
    options["ParallelDownloads"] = 5

    repos: dict[str, dict[str, Any]] = {}
    repo_order: list[str] = []

    current_section: str | None = None
    current_section_enabled = False

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        sec_m = _SECTION_RE.match(line)
        if sec_m:
            commented = sec_m.group(1) == "#"
            sec_name = sec_m.group(2).strip()
            # Ignore documentation examples like [repo-name]
            if sec_name in ("repo-name",):
                continue
            current_section = sec_name
            current_section_enabled = not commented
            if sec_name != "options":
                if sec_name not in repos:
                    repos[sec_name] = {
                        "name": sec_name,
                        "enabled": current_section_enabled,
                        "include": "",
                        "servers": [],
                        "sig_level": "",
                    }
                    repo_order.append(sec_name)
                else:
                    repos[sec_name]["enabled"] = current_section_enabled
            continue

        if current_section == "options":
            if stripped.startswith("#"):
                # Commented option - ignore as inactive
                continue
            kv_m = _KV_RE.match(line)
            if not kv_m:
                continue
            key = kv_m.group(2)
            val = (kv_m.group(3) or "").strip()
            if key in BOOL_OPTIONS:
                options[key] = True
            elif key == "ParallelDownloads":
                try:
                    options[key] = max(1, int(val))
                except ValueError:
                    options[key] = 5
            elif key in KV_OPTIONS:
                if options.get(key):
                    options[key] = f"{options[key]} {val}".strip()
                else:
                    options[key] = val

        elif current_section and current_section in repos:
            kv_m = _KV_RE.match(line)
            if not kv_m:
                continue
            is_commented = kv_m.group(1) == "#"
            key = kv_m.group(2)
            val = (kv_m.group(3) or "").strip()
            if current_section_enabled and is_commented:
                continue
            if not current_section_enabled and not is_commented:
                # Reached something else
                continue
            if key == "Include" and val:
                repos[current_section]["include"] = val
            elif key == "Server" and val:
                repos[current_section]["servers"].append(val)
            elif key == "SigLevel" and val:
                repos[current_section]["sig_level"] = val

    # Ensure standard repos are represented even if absent from file
    standard_map = {r["name"]: r["desc"] for r in STANDARD_REPOS}
    repo_list: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in repo_order:
        item = repos[name]
        if name == "custom" and not item["enabled"] and item["servers"] == ["file:///home/custompkgs"]:
            continue
        item["standard"] = name in standard_map
        item["desc"] = standard_map.get(
            name,
            "Arch Linux 中文社区仓库（常用软件、AUR 预编译包）" if name == "archlinuxcn" else "自定义第三方软件源",
        )
        repo_list.append(item)
        seen.add(name)

    for std in STANDARD_REPOS:
        if std["name"] not in seen:
            repo_list.append(
                {
                    "name": std["name"],
                    "enabled": False,
                    "include": "/etc/pacman.d/mirrorlist",
                    "servers": [],
                    "sig_level": "",
                    "standard": True,
                    "desc": std["desc"],
                }
            )

    return {
        "path": PACMAN_CONF_PATH,
        "options": options,
        "repos": repo_list,
        "archlinuxcn_mirrors": ARCHLINUXCN_MIRRORS,
        "raw": text,
    }


def apply_pacman_conf_changes(
    original_text: str,
    new_options: dict[str, Any],
    new_repos: list[dict[str, Any]],
) -> str:
    """Update /etc/pacman.conf in place while preserving user comments and structure."""
    lines = original_text.splitlines() if original_text.strip() else ["[options]", "Architecture = auto", ""]

    # Locate [options] section boundaries
    opt_start = -1
    opt_end = len(lines)
    for idx, line in enumerate(lines):
        m = _SECTION_RE.match(line)
        if m and m.group(1) == "" and m.group(2).strip() == "options":
            opt_start = idx
            continue
        if opt_start != -1 and idx > opt_start and m:
            sec_name = m.group(2).strip()
            if sec_name != "repo-name":
                opt_end = idx
                break

    if opt_start == -1:
        lines = ["[options]", ""] + lines
        opt_start = 0
        opt_end = 2

    opt_lines = lines[opt_start:opt_end]
    handled_keys: set[str] = set()
    updated_opt_lines: list[str] = []

    for line in opt_lines:
        kv_m = _KV_RE.match(line)
        if kv_m and line.strip() != "[options]":
            key = kv_m.group(2)
            if key in BOOL_OPTIONS and key in new_options:
                desired = bool(new_options[key])
                if key not in handled_keys:
                    handled_keys.add(key)
                    updated_opt_lines.append(key if desired else f"#{key}")
                continue
            if key in KV_OPTIONS and key in new_options:
                raw_val = str(new_options[key]).strip() if new_options[key] is not None else ""
                if key not in handled_keys:
                    handled_keys.add(key)
                    if raw_val:
                        updated_opt_lines.append(f"{key} = {raw_val}")
                    else:
                        updated_opt_lines.append(f"#{key} =")
                continue
        updated_opt_lines.append(line)

    # Append newly enabled options that weren't present in [options] (e.g. ILoveCandy)
    insert_idx = len(updated_opt_lines)
    while insert_idx > 1 and updated_opt_lines[insert_idx - 1].strip() == "":
        insert_idx -= 1

    additions: list[str] = []
    for key in BOOL_OPTIONS:
        if key not in handled_keys and bool(new_options.get(key)):
            additions.append(key)
    for key in KV_OPTIONS:
        if key not in handled_keys:
            val = str(new_options.get(key, "")).strip()
            if val:
                additions.append(f"{key} = {val}")

    if additions:
        updated_opt_lines[insert_idx:insert_idx] = additions

    # Now update repository blocks in the remainder of the file
    rest_lines = lines[opt_end:]
    desired_repos = {r["name"]: r for r in new_repos if r.get("name")}
    handled_repos: set[str] = set()

    out_rest: list[str] = []
    i = 0
    while i < len(rest_lines):
        line = rest_lines[i]
        m = _SECTION_RE.match(line)
        if m and m.group(2).strip() in desired_repos:
            rname = m.group(2).strip()
            repo = desired_repos[rname]
            handled_repos.add(rname)

            # Skip old lines belonging to this repo block (consecutive Server/Include/SigLevel/Usage lines)
            i += 1
            while i < len(rest_lines):
                nxt = rest_lines[i].strip()
                if not nxt:
                    break
                if _SECTION_RE.match(rest_lines[i]):
                    break
                kv_m = _KV_RE.match(rest_lines[i])
                if kv_m and kv_m.group(2) in ("Include", "Server", "SigLevel", "Usage"):
                    i += 1
                    continue
                break

            out_rest.extend(_render_repo_block(repo))
            continue

        out_rest.append(line)
        i += 1

    # Append any new repositories (e.g., archlinuxcn or custom repo) not previously in file
    for r in new_repos:
        rname = r.get("name", "").strip()
        if not rname or rname in handled_repos:
            continue
        if not r.get("enabled") and not r.get("servers"):
            continue
        if out_rest and out_rest[-1].strip() != "":
            out_rest.append("")
        out_rest.extend(_render_repo_block(r))

    final_lines = lines[:opt_start] + updated_opt_lines + out_rest
    return "\n".join(final_lines).rstrip() + "\n"


def _render_repo_block(repo: dict[str, Any]) -> list[str]:
    name = repo["name"].strip()
    enabled = bool(repo.get("enabled", False))
    prefix = "" if enabled else "#"
    block = [f"{prefix}[{name}]"]
    sig = str(repo.get("sig_level", "")).strip()
    if sig:
        block.append(f"{prefix}SigLevel = {sig}")
    servers = [s.strip() for s in repo.get("servers", []) if str(s).strip()]
    for srv in servers:
        block.append(f"{prefix}Server = {srv}")
    inc = str(repo.get("include", "")).strip()
    if inc:
        block.append(f"{prefix}Include = {inc}")
    elif not servers:
        block.append(f"{prefix}Include = /etc/pacman.d/mirrorlist")
    return block


def get_pacman_conf(cfg: ConfigManager) -> dict[str, Any]:
    text = cfg.read_text(PACMAN_CONF_PATH)
    return parse_pacman_conf(text)


def save_pacman_conf(
    cfg: ConfigManager,
    options: dict[str, Any],
    repos: list[dict[str, Any]],
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    original = cfg.read_text(PACMAN_CONF_PATH)
    new_content = apply_pacman_conf_changes(original, options, repos)
    if preview_only:
        return cfg.preview_write(PACMAN_CONF_PATH, new_content)
    return cfg.apply_write(
        PACMAN_CONF_PATH,
        new_content,
        description="更新 Pacman 配置 (/etc/pacman.conf)",
        dry_run=dry_run,
    )
