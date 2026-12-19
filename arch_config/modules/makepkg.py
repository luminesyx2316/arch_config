"""Arch Linux makepkg (/etc/makepkg.conf) & AUR build settings module."""

from __future__ import annotations

import os
import re
import shutil
from typing import Any

from ..system_io import ConfigManager

MAKEPKG_CONF_PATH = "/etc/makepkg.conf"

KNOWN_BUILDENV = [
    {"name": "distcc", "desc": "分布式编译（多机协同）"},
    {"name": "color", "desc": "构建终端彩色高亮输出"},
    {"name": "ccache", "desc": "使用 ccache 加速重复 C/C++ 编译"},
    {"name": "check", "desc": "构建过程中运行 PKGBUILD check() 测试"},
    {"name": "sign", "desc": "自动使用 GPG 密钥对打包产物签名"},
]

KNOWN_OPTIONS = [
    {"name": "strip", "desc": "裁剪二进制符号以减小包体积"},
    {"name": "docs", "desc": "保留文档目录"},
    {"name": "libtool", "desc": "保留 .la libtool 归档文件（通常禁用）"},
    {"name": "staticlibs", "desc": "保留静态库 .a 文件（通常禁用）"},
    {"name": "emptydirs", "desc": "保留空目录"},
    {"name": "zipman", "desc": "压缩 man/info 手册页"},
    {"name": "purge", "desc": "清理 PURGE_TARGETS 中指定的多余文件"},
    {"name": "debug", "desc": "生成 *-debug 调试符号包（AUR 用户常关闭以提速）"},
    {"name": "lto", "desc": "启用链接时优化 (Link Time Optimization)"},
]

PKGEXT_CHOICES = [
    {"value": ".pkg.tar.zst", "label": ".pkg.tar.zst (Zstandard 推荐默认，快速高压缩)"},
    {"value": ".pkg.tar", "label": ".pkg.tar (不压缩，本地 AUR 构建安装最快)"},
    {"value": ".pkg.tar.xz", "label": ".pkg.tar.xz (高压缩比但构建较慢)"},
    {"value": ".pkg.tar.gz", "label": ".pkg.tar.gz (Gzip 兼容格式)"},
]


def _extract_scalar(text: str, key: str) -> tuple[bool, str]:
    pattern = re.compile(rf"^\s*(#?)\s*{re.escape(key)}\s*=\s*(.+?)\s*$", re.MULTILINE)
    active_val = None
    commented_val = None
    for m in pattern.finditer(text):
        val = m.group(2).strip()
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]
        if m.group(1) == "":
            active_val = val
        elif commented_val is None:
            commented_val = val
    if active_val is not None:
        return True, active_val
    return False, commented_val or ""


def _extract_array(text: str, key: str) -> list[str]:
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=\s*\(([^)]*)\)", re.MULTILINE)
    m = pattern.search(text)
    if not m:
        return []
    return m.group(1).split()


def _parse_flag_array(tokens: list[str], known: list[dict[str, str]]) -> dict[str, bool]:
    state: dict[str, bool] = {}
    for item in known:
        name = item["name"]
        if f"!{name}" in tokens:
            state[name] = False
        elif name in tokens:
            state[name] = True
        else:
            state[name] = False
    return state


def parse_makepkg_conf(text: str) -> dict[str, Any]:
    mf_enabled, mf_val = _extract_scalar(text, "MAKEFLAGS")
    pkgext_enabled, pkgext_val = _extract_scalar(text, "PKGEXT")
    packager_enabled, packager_val = _extract_scalar(text, "PACKAGER")
    zst_arr = _extract_array(text, "COMPRESSZST")
    buildenv_tokens = _extract_array(text, "BUILDENV")
    options_tokens = _extract_array(text, "OPTIONS")

    return {
        "path": MAKEPKG_CONF_PATH,
        "cpu_cores": os.cpu_count() or 4,
        "makeflags_enabled": mf_enabled,
        "makeflags": mf_val or f"-j{os.cpu_count() or 4}",
        "pkgext": pkgext_val or ".pkg.tar.zst",
        "packager_enabled": packager_enabled,
        "packager": packager_val,
        "compresszst": " ".join(zst_arr) if zst_arr else "zstd -c -T0 -",
        "buildenv": _parse_flag_array(buildenv_tokens, KNOWN_BUILDENV),
        "options": _parse_flag_array(options_tokens, KNOWN_OPTIONS),
        "buildenv_meta": KNOWN_BUILDENV,
        "options_meta": KNOWN_OPTIONS,
        "pkgext_choices": PKGEXT_CHOICES,
        "aur_helpers": {
            "paru": bool(shutil.which("paru")),
            "yay": bool(shutil.which("yay")),
        },
        "raw": text,
    }


def _replace_or_append_line(lines: list[str], key: str, new_line: str) -> list[str]:
    pat = re.compile(rf"^\s*(#?)\s*{re.escape(key)}\s*=")
    active_idx = -1
    comment_idx = -1
    for idx, line in enumerate(lines):
        m = pat.match(line)
        if m:
            if m.group(1) == "":
                active_idx = idx
            elif comment_idx == -1:
                comment_idx = idx
    target_idx = active_idx if active_idx != -1 else comment_idx
    if target_idx != -1:
        lines[target_idx] = new_line
    else:
        lines.append(new_line)
    return lines


def apply_makepkg_changes(original_text: str, data: dict[str, Any]) -> str:
    lines = original_text.splitlines() if original_text.strip() else []

    mf_enabled = bool(data.get("makeflags_enabled", True))
    mf_val = str(data.get("makeflags", "")).strip()
    if mf_enabled and mf_val:
        lines = _replace_or_append_line(lines, "MAKEFLAGS", f'MAKEFLAGS="{mf_val}"')
    else:
        lines = _replace_or_append_line(lines, "MAKEFLAGS", f'#MAKEFLAGS="{mf_val or "-j2"}"')

    if "buildenv" in data and isinstance(data["buildenv"], dict):
        b_tokens = [
            item["name"] if data["buildenv"].get(item["name"], False) else f"!{item['name']}"
            for item in KNOWN_BUILDENV
        ]
        lines = _replace_or_append_line(lines, "BUILDENV", f"BUILDENV=({' '.join(b_tokens)})")

    if "options" in data and isinstance(data["options"], dict):
        o_tokens = [
            item["name"] if data["options"].get(item["name"], False) else f"!{item['name']}"
            for item in KNOWN_OPTIONS
        ]
        lines = _replace_or_append_line(lines, "OPTIONS", f"OPTIONS=({' '.join(o_tokens)})")

    pkgext = str(data.get("pkgext", ".pkg.tar.zst")).strip()
    if pkgext:
        lines = _replace_or_append_line(lines, "PKGEXT", f"PKGEXT='{pkgext}'")

    zst = str(data.get("compresszst", "")).strip()
    if zst:
        lines = _replace_or_append_line(lines, "COMPRESSZST", f"COMPRESSZST=({zst})")

    packager_enabled = bool(data.get("packager_enabled", False))
    packager = str(data.get("packager", "")).strip()
    if packager_enabled and packager:
        lines = _replace_or_append_line(lines, "PACKAGER", f'PACKAGER="{packager}"')
    elif "packager_enabled" in data:
        lines = _replace_or_append_line(lines, "PACKAGER", f'#PACKAGER="{packager or "John Doe <john@doe.com>"}"')

    return "\n".join(lines).rstrip() + "\n"


def get_makepkg_conf(cfg: ConfigManager) -> dict[str, Any]:
    text = cfg.read_text(MAKEPKG_CONF_PATH)
    return parse_makepkg_conf(text)


def save_makepkg_conf(
    cfg: ConfigManager,
    data: dict[str, Any],
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    original = cfg.read_text(MAKEPKG_CONF_PATH)
    new_content = apply_makepkg_changes(original, data)
    if preview_only:
        return cfg.preview_write(MAKEPKG_CONF_PATH, new_content)
    return cfg.apply_write(
        MAKEPKG_CONF_PATH,
        new_content,
        description="更新 Makepkg 编译打包配置 (/etc/makepkg.conf)",
        dry_run=dry_run,
    )
