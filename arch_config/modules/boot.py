"""Kernel, mkinitcpio (/etc/mkinitcpio.conf), and bootloader settings module."""

from __future__ import annotations

import platform
import re
from typing import Any

from ..system_io import ConfigManager, run_cmd_capture

MKINITCPIO_PATH = "/etc/mkinitcpio.conf"
GRUB_DEFAULT_PATH = "/etc/default/grub"
SYSTEMD_BOOT_PATH = "/boot/loader/loader.conf"

HOOK_DESCRIPTIONS = {
    "base": "提供基础 initramfs 目录结构与救援 shell",
    "systemd": "使用 systemd 替代传统 busybox 初始化流程",
    "udev": "动态检测硬件并加载内核模块",
    "autodetect": "仅打包当前硬件所需模块，大幅缩小镜像体积",
    "microcode": "早期加载 Intel/AMD CPU 微码安全补丁",
    "modconf": "将 /etc/modprobe.d 规则写入 initramfs",
    "kms": "在早期阶段加载显卡内核模式设置 (KMS)",
    "keyboard": "在早期启动阶段加载键盘驱动",
    "keymap": "加载终端键盘布局",
    "consolefont": "加载控制台字体",
    "sd-vconsole": "systemd 版本的键盘布局与控制台字体钩子",
    "block": "加载存储块设备驱动 (NVMe/SATA/USB)",
    "encrypt": "传统 LUKS 磁盘解密钩子",
    "sd-encrypt": "systemd 版本的 LUKS 磁盘解密钩子",
    "lvm2": "支持 LVM 逻辑卷管理",
    "btrfs": "Btrfs 多设备扫描与支持",
    "resume": "支持从 swap 休眠镜像恢复 (Hibernate)",
    "filesystems": "加载根文件系统驱动（必需）",
    "fsck": "启动时执行文件系统一致性检查",
}

COMPRESSION_CHOICES = ["", "zstd", "gzip", "xz", "lz4", "bzip2", "cat"]


def _extract_mkinit_array(text: str, key: str) -> list[str]:
    m = re.search(rf"^\s*{re.escape(key)}\s*=\s*\(([^)]*)\)", text, re.MULTILINE)
    if not m:
        return []
    return m.group(1).split()


def _extract_mkinit_compression(text: str) -> str:
    m = re.search(r'^\s*COMPRESSION\s*=\s*["\']?([a-zA-Z0-9_-]+)["\']?', text, re.MULTILINE)
    return m.group(1) if m else ""


def _installed_kernels() -> list[dict[str, str]]:
    rc, out, _ = run_cmd_capture(["pacman", "-Q"], timeout=8)
    kernels: list[dict[str, str]] = []
    if rc == 0:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            pkg, ver = parts[0], parts[1]
            if re.match(r"^linux(-lts|-zen|-hardened|-cachyos|-xanmod|-tkg)?$", pkg):
                kernels.append({"package": pkg, "version": ver})
    return kernels


def _parse_grub_default(text: str) -> dict[str, Any]:
    if not text.strip():
        return {"available": False}
    kv: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        kv[k.strip()] = v.strip().strip('"').strip("'")
    return {
        "available": True,
        "path": GRUB_DEFAULT_PATH,
        "timeout": kv.get("GRUB_TIMEOUT", "5"),
        "default": kv.get("GRUB_DEFAULT", "0"),
        "cmdline": kv.get("GRUB_CMDLINE_LINUX_DEFAULT", ""),
        "timeout_style": kv.get("GRUB_TIMEOUT_STYLE", "menu"),
    }


def _parse_systemd_boot(text: str) -> dict[str, Any]:
    if not text.strip():
        return {"available": False}
    kv: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if len(parts) == 2:
            kv[parts[0]] = parts[1].strip()
    return {
        "available": True,
        "path": SYSTEMD_BOOT_PATH,
        "default": kv.get("default", ""),
        "timeout": kv.get("timeout", "3"),
        "console_mode": kv.get("console-mode", "max"),
        "editor": kv.get("editor", "yes"),
    }


def get_boot_config(cfg: ConfigManager) -> dict[str, Any]:
    mk_text = cfg.read_text(MKINITCPIO_PATH)
    modules = _extract_mkinit_array(mk_text, "MODULES")
    hooks = _extract_mkinit_array(mk_text, "HOOKS")
    compression = _extract_mkinit_compression(mk_text)

    grub = _parse_grub_default(cfg.read_text(GRUB_DEFAULT_PATH))
    sd_boot = _parse_systemd_boot(cfg.read_text(SYSTEMD_BOOT_PATH))

    return {
        "running_kernel": platform.release(),
        "installed_kernels": _installed_kernels(),
        "mkinitcpio": {
            "path": MKINITCPIO_PATH,
            "modules": modules,
            "hooks": hooks,
            "compression": compression,
            "hook_descriptions": HOOK_DESCRIPTIONS,
            "compression_choices": COMPRESSION_CHOICES,
        },
        "grub": grub,
        "systemd_boot": sd_boot,
    }


def apply_mkinitcpio_changes(
    original_text: str,
    modules: list[str],
    hooks: list[str],
    compression: str = "",
) -> str:
    lines = original_text.splitlines() if original_text.strip() else []

    def replace_array(lines_in: list[str], key: str, items: list[str]) -> list[str]:
        clean_items = [x.strip() for x in items if x.strip()]
        new_line = f"{key}=({' '.join(clean_items)})"
        pat = re.compile(rf"^\s*{re.escape(key)}\s*=\s*\(")
        for idx, ln in enumerate(lines_in):
            if pat.match(ln):
                lines_in[idx] = new_line
                return lines_in
        lines_in.append(new_line)
        return lines_in

    lines = replace_array(lines, "MODULES", modules)
    lines = replace_array(lines, "HOOKS", hooks)

    comp = compression.strip()
    comp_pat = re.compile(r"^\s*(#?)\s*COMPRESSION\s*=")
    comp_replaced = False
    for idx, ln in enumerate(lines):
        if comp_pat.match(ln):
            if comp:
                lines[idx] = f'COMPRESSION="{comp}"'
            elif not ln.lstrip().startswith("#"):
                lines[idx] = f"#{ln.lstrip()}"
            comp_replaced = True
            break
    if not comp_replaced and comp:
        lines.append(f'COMPRESSION="{comp}"')

    return "\n".join(lines).rstrip() + "\n"


def save_mkinitcpio(
    cfg: ConfigManager,
    modules: list[str],
    hooks: list[str],
    compression: str = "",
    rebuild_initramfs: bool = False,
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    original = cfg.read_text(MKINITCPIO_PATH)
    new_content = apply_mkinitcpio_changes(original, modules, hooks, compression)
    post = [["mkinitcpio", "-P"]] if rebuild_initramfs else []
    if preview_only:
        return cfg.preview_write(MKINITCPIO_PATH, new_content, post_commands=post)
    return cfg.apply_write(
        MKINITCPIO_PATH,
        new_content,
        description="更新 mkinitcpio 配置 (/etc/mkinitcpio.conf)",
        post_commands=post,
        dry_run=dry_run,
    )
