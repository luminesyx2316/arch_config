"""System hostname, timezone/NTP, locale.gen/locale.conf, and vconsole settings."""

from __future__ import annotations

import os
import platform
import re
from typing import Any

from ..system_io import ConfigManager, run_cmd_capture

LOCALE_GEN_PATH = "/etc/locale.gen"
LOCALE_CONF_PATH = "/etc/locale.conf"
VCONSOLE_PATH = "/etc/vconsole.conf"
HOSTNAME_PATH = "/etc/hostname"

POPULAR_TIMEZONES = [
    "Asia/Shanghai",
    "Asia/Hong_Kong",
    "Asia/Taipei",
    "Asia/Tokyo",
    "Asia/Seoul",
    "Asia/Singapore",
    "UTC",
    "Europe/London",
    "Europe/Berlin",
    "America/New_York",
    "America/Los_Angeles",
]

POPULAR_LOCALES = [
    "en_US.UTF-8 UTF-8",
    "zh_CN.UTF-8 UTF-8",
    "zh_TW.UTF-8 UTF-8",
    "zh_HK.UTF-8 UTF-8",
    "ja_JP.UTF-8 UTF-8",
    "ko_KR.UTF-8 UTF-8",
    "de_DE.UTF-8 UTF-8",
    "fr_FR.UTF-8 UTF-8",
]


def _get_timedate_status() -> dict[str, Any]:
    rc, out, _ = run_cmd_capture(
        ["timedatectl", "show", "-p", "Timezone", "-p", "NTP", "-p", "NTPSynchronized", "-p", "LocalRTC"],
        timeout=5,
    )
    res = {"timezone": "UTC", "ntp": True, "ntp_synced": False, "local_rtc": False}
    if rc == 0:
        for line in out.splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k == "Timezone":
                res["timezone"] = v.strip()
            elif k == "NTP":
                res["ntp"] = v.strip().lower() == "yes"
            elif k == "NTPSynchronized":
                res["ntp_synced"] = v.strip().lower() == "yes"
            elif k == "LocalRTC":
                res["local_rtc"] = v.strip().lower() == "yes"
    else:
        try:
            link = os.readlink("/etc/localtime")
            if "zoneinfo/" in link:
                res["timezone"] = link.split("zoneinfo/", 1)[1]
        except OSError:
            pass
    return res


def _list_timezones() -> list[str]:
    rc, out, _ = run_cmd_capture(["timedatectl", "list-timezones"], timeout=5)
    if rc == 0 and out.strip():
        return [ln.strip() for ln in out.splitlines() if ln.strip()]
    return POPULAR_TIMEZONES


def _parse_kv_file(text: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def _parse_locale_gen(text: str) -> list[dict[str, Any]]:
    locales: list[dict[str, Any]] = []
    seen: set[str] = set()
    loc_re = re.compile(r"^\s*(#?)\s*([a-z]{2,3}_[A-Z]{2}(?:\.[A-Za-z0-9-]+)?(?:@[A-Za-z0-9-]+)?\s+[A-Za-z0-9-]+)\s*$")
    for line in text.splitlines():
        m = loc_re.match(line)
        if m:
            enabled = m.group(1) == ""
            entry = re.sub(r"\s+", " ", m.group(2).strip())
            if entry in seen:
                continue
            seen.add(entry)
            locales.append({"entry": entry, "enabled": enabled})
    return locales


def get_system_settings(cfg: ConfigManager) -> dict[str, Any]:
    hostname = cfg.read_text(HOSTNAME_PATH).strip() or platform.node()
    td = _get_timedate_status()
    locale_gen_text = cfg.read_text(LOCALE_GEN_PATH)
    locale_conf = _parse_kv_file(cfg.read_text(LOCALE_CONF_PATH))
    vconsole = _parse_kv_file(cfg.read_text(VCONSOLE_PATH))
    locales = _parse_locale_gen(locale_gen_text)
    enabled_locales = [x["entry"] for x in locales if x["enabled"]]

    return {
        "hostname": hostname,
        "timezone": td["timezone"],
        "ntp": td["ntp"],
        "ntp_synced": td["ntp_synced"],
        "local_rtc": td["local_rtc"],
        "popular_timezones": POPULAR_TIMEZONES,
        "all_timezones": _list_timezones(),
        "lang": locale_conf.get("LANG", os.environ.get("LANG", "en_US.UTF-8")),
        "locale_conf": locale_conf,
        "enabled_locales": enabled_locales,
        "popular_locales": POPULAR_LOCALES,
        "all_locales": [x["entry"] for x in locales],
        "keymap": vconsole.get("KEYMAP", "us"),
        "console_font": vconsole.get("FONT", ""),
    }


def apply_locale_gen_content(original_text: str, enabled_entries: list[str]) -> str:
    enabled_set = {re.sub(r"\s+", " ", e.strip()) for e in enabled_entries if e.strip()}
    loc_re = re.compile(r"^(\s*)(#?)\s*([a-z]{2,3}_[A-Z]{2}(?:\.[A-Za-z0-9-]+)?(?:@[A-Za-z0-9-]+)?\s+[A-Za-z0-9-]+)\s*$")
    lines = original_text.splitlines() if original_text.strip() else []
    seen: set[str] = set()
    out: list[str] = []

    for line in lines:
        m = loc_re.match(line)
        if m:
            entry = re.sub(r"\s+", " ", m.group(3).strip())
            seen.add(entry)
            if entry in enabled_set:
                out.append(entry)
            else:
                out.append(f"#{entry}")
        else:
            out.append(line)

    for entry in enabled_entries:
        norm = re.sub(r"\s+", " ", entry.strip())
        if norm and norm not in seen:
            out.append(norm)

    return "\n".join(out).rstrip() + "\n"


def save_locale_gen(
    cfg: ConfigManager,
    enabled_locales: list[str],
    run_locale_gen: bool = True,
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    original = cfg.read_text(LOCALE_GEN_PATH)
    new_content = apply_locale_gen_content(original, enabled_locales)
    post = [["locale-gen"]] if run_locale_gen else []
    if preview_only:
        return cfg.preview_write(LOCALE_GEN_PATH, new_content, post_commands=post)
    return cfg.apply_write(
        LOCALE_GEN_PATH,
        new_content,
        description="更新系统语言包配置 (/etc/locale.gen)",
        post_commands=post,
        dry_run=dry_run,
    )


def save_locale_conf(
    cfg: ConfigManager,
    lang: str,
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    current = _parse_kv_file(cfg.read_text(LOCALE_CONF_PATH))
    current["LANG"] = lang.strip() or "en_US.UTF-8"
    new_content = "\n".join(f"{k}={v}" for k, v in current.items()) + "\n"
    if preview_only:
        return cfg.preview_write(LOCALE_CONF_PATH, new_content)
    return cfg.apply_write(
        LOCALE_CONF_PATH,
        new_content,
        description="更新默认系统语言 (/etc/locale.conf)",
        dry_run=dry_run,
    )


def save_vconsole(
    cfg: ConfigManager,
    keymap: str,
    font: str = "",
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    lines = [f"KEYMAP={keymap.strip() or 'us'}"]
    if font.strip():
        lines.append(f"FONT={font.strip()}")
    new_content = "\n".join(lines) + "\n"
    if preview_only:
        return cfg.preview_write(VCONSOLE_PATH, new_content)
    return cfg.apply_write(
        VCONSOLE_PATH,
        new_content,
        description="更新终端键盘与字体配置 (/etc/vconsole.conf)",
        dry_run=dry_run,
    )


def save_hostname(
    cfg: ConfigManager,
    hostname: str,
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    clean = hostname.strip()
    if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$", clean):
        return {"ok": False, "error": "主机名只能包含字母、数字和连字符，且不能以连字符开头"}
    new_content = clean + "\n"
    if preview_only:
        return cfg.preview_write(HOSTNAME_PATH, new_content, post_commands=[["hostnamectl", "set-hostname", clean]])
    return cfg.apply_write(
        HOSTNAME_PATH,
        new_content,
        description=f"修改主机名为 {clean}",
        post_commands=[["hostnamectl", "set-hostname", clean]],
        dry_run=dry_run,
    )


def set_timezone_ntp(
    cfg: ConfigManager,
    timezone: str | None = None,
    ntp: bool | None = None,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    results = []
    if timezone:
        tz = timezone.strip()
        if not re.match(r"^[A-Za-z0-9_/+.-]+$", tz):
            return {"ok": False, "error": f"无效时区格式: {tz}"}
        r1 = cfg.run_privileged_action(["timedatectl", "set-timezone", tz], description=f"设置时区为 {tz}", dry_run=dry_run)
        results.append(r1)
        if not r1.get("ok"):
            return r1
    if ntp is not None:
        val = "true" if ntp else "false"
        r2 = cfg.run_privileged_action(["timedatectl", "set-ntp", val], description=f"{'开启' if ntp else '关闭'} NTP 自动校时", dry_run=dry_run)
        results.append(r2)
        if not r2.get("ok"):
            return r2
    return {
        "ok": True,
        "message": "时区与时间同步配置已更新",
        "results": results,
        "manual_command": "\n".join(r.get("manual_command", "") for r in results if r.get("manual_command")),
    }
