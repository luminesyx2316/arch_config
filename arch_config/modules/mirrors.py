"""Arch Linux mirrorlist (/etc/pacman.d/mirrorlist) parser, presets, and latency tester."""

from __future__ import annotations

import concurrent.futures
import datetime
import re
import ssl
import time
import urllib.error
import urllib.request
from typing import Any

from ..system_io import ConfigManager

MIRRORLIST_PATH = "/etc/pacman.d/mirrorlist"

CURATED_PRESETS: list[dict[str, str]] = [
    {
        "name": "清华大学 TUNA",
        "region": "China",
        "url": "https://mirrors.tuna.tsinghua.edu.cn/archlinux/$repo/os/$arch",
        "desc": "中国教育网 & 电信联通双线高速镜像",
    },
    {
        "name": "中国科学技术大学 USTC",
        "region": "China",
        "url": "https://mirrors.ustc.edu.cn/archlinux/$repo/os/$arch",
        "desc": "中科大老牌稳定高速源，同步频率高",
    },
    {
        "name": "北京外国语大学 BFSU",
        "region": "China",
        "url": "https://mirrors.bfsu.edu.cn/archlinux/$repo/os/$arch",
        "desc": "TUNA 同源维护，多线路覆盖",
    },
    {
        "name": "南京大学 NJU",
        "region": "China",
        "url": "https://mirrors.nju.edu.cn/archlinux/$repo/os/$arch",
        "desc": "华东教育网与公网高速镜像",
    },
    {
        "name": "上海交通大学 SJTUG",
        "region": "China",
        "url": "https://mirror.sjtu.edu.cn/archlinux/$repo/os/$arch",
        "desc": "上海交大思源镜像站",
    },
    {
        "name": "阿里云 Aliyun",
        "region": "China",
        "url": "https://mirrors.aliyun.com/archlinux/$repo/os/$arch",
        "desc": "阿里云 BGP 全国多节点加速",
    },
    {
        "name": "腾讯云 Tencent",
        "region": "China",
        "url": "https://mirrors.cloud.tencent.com/archlinux/$repo/os/$arch",
        "desc": "腾讯云国内高速 CDN 镜像",
    },
    {
        "name": "华为云 HuaweiCloud",
        "region": "China",
        "url": "https://repo.huaweicloud.com/archlinux/$repo/os/$arch",
        "desc": "华为云全国高速镜像",
    },
    {
        "name": "Arch 官方 GeoMirror",
        "region": "Worldwide",
        "url": "https://geo.mirror.pkgbuild.com/$repo/os/$arch",
        "desc": "Arch 官方全球地理位置智能路由",
    },
    {
        "name": "Fastly Global CDN",
        "region": "Worldwide",
        "url": "https://fastly.mirror.pkgbuild.com/$repo/os/$arch",
        "desc": "Arch 官方 Fastly 全球边缘 CDN",
    },
    {
        "name": "Rackspace Worldwide",
        "region": "Worldwide",
        "url": "https://mirror.rackspace.com/archlinux/$repo/os/$arch",
        "desc": "Rackspace 全球高可用镜像",
    },
]

_SERVER_RE = re.compile(r"^(\s*)(#?)\s*Server\s*=\s*(\S+)(.*)$")


def parse_mirrorlist(text: str) -> dict[str, Any]:
    """Parse /etc/pacman.d/mirrorlist preserving country/region annotations."""
    mirrors: list[dict[str, Any]] = []
    current_region = "General"
    seen_urls: set[str] = set()

    for idx, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("##") and not stripped.startswith("###"):
            label = stripped.lstrip("#").strip()
            if (
                label
                and not label.lower().startswith("arch linux")
                and not label.lower().startswith("generated")
                and not label.lower().startswith("filtered")
                and not label.lower().startswith("sorted")
            ):
                current_region = label
            continue

        m = _SERVER_RE.match(line)
        if m:
            enabled = m.group(2) == ""
            url = m.group(3).strip()
            if url in seen_urls:
                continue
            seen_urls.add(url)
            mirrors.append(
                {
                    "id": f"m_{idx}",
                    "url": url,
                    "enabled": enabled,
                    "region": current_region,
                    "latency_ms": None,
                }
            )

    return {
        "path": MIRRORLIST_PATH,
        "mirrors": mirrors,
        "presets": CURATED_PRESETS,
        "raw": text,
    }


def serialize_mirrorlist(mirrors: list[dict[str, Any]]) -> str:
    """Serialize structured mirror entries into a clean Arch mirrorlist file."""
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "##",
        "## Arch Linux repository mirrorlist",
        f"## Managed by arch_config on {now}",
        "##",
        "",
    ]

    enabled_list = [m for m in mirrors if m.get("enabled") and str(m.get("url", "")).strip()]
    disabled_list = [m for m in mirrors if not m.get("enabled") and str(m.get("url", "")).strip()]

    if enabled_list:
        lines.append("## Active Mirrors (Ordered by Priority)")
        for item in enabled_list:
            region = str(item.get("region", "")).strip()
            url = str(item["url"]).strip()
            if region and region != "General":
                lines.append(f"# {region}")
            lines.append(f"Server = {url}")
        lines.append("")

    if disabled_list:
        lines.append("## Disabled / Standby Mirrors")
        last_region = None
        for item in disabled_list:
            region = str(item.get("region", "General")).strip() or "General"
            url = str(item["url"]).strip()
            if region != last_region:
                lines.append(f"## {region}")
                last_region = region
            lines.append(f"#Server = {url}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _probe_single_mirror(url: str, timeout: float = 4.0) -> dict[str, Any]:
    """Measure HTTP/HTTPS TTFB latency against a mirror's core.db file."""
    probe_url = (
        url.replace("$repo", "core")
        .replace("$arch", "x86_64")
        .rstrip("/")
        + "/core.db"
    )
    req = urllib.request.Request(
        probe_url,
        method="HEAD",
        headers={"User-Agent": "arch_config/1.0 (Arch Linux mirror benchmark)"},
    )
    ctx = ssl.create_default_context()
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            elapsed = round((time.perf_counter() - start) * 1000, 1)
            return {
                "url": url,
                "ok": 200 <= resp.status < 400,
                "status": resp.status,
                "latency_ms": elapsed,
                "error": "",
            }
    except urllib.error.HTTPError as exc:
        elapsed = round((time.perf_counter() - start) * 1000, 1)
        # Some mirrors disallow HEAD (405) — fallback to tiny ranged GET
        if exc.code == 405:
            req_get = urllib.request.Request(
                probe_url,
                headers={
                    "User-Agent": "arch_config/1.0",
                    "Range": "bytes=0-15",
                },
            )
            start2 = time.perf_counter()
            try:
                with urllib.request.urlopen(req_get, timeout=timeout, context=ctx) as resp2:
                    elapsed2 = round((time.perf_counter() - start2) * 1000, 1)
                    return {
                        "url": url,
                        "ok": True,
                        "status": resp2.status,
                        "latency_ms": elapsed2,
                        "error": "",
                    }
            except Exception as exc2:
                return {"url": url, "ok": False, "status": 0, "latency_ms": None, "error": str(exc2)}
        return {"url": url, "ok": False, "status": exc.code, "latency_ms": elapsed, "error": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"url": url, "ok": False, "status": 0, "latency_ms": None, "error": str(exc)}


def benchmark_mirrors(urls: list[str], timeout: float = 4.0) -> list[dict[str, Any]]:
    """Concurrently benchmark a list of mirror URLs and return latency results."""
    unique_urls = list(dict.fromkeys(u.strip() for u in urls if u and u.strip()))
    if not unique_urls:
        return []
    results: list[dict[str, Any]] = []
    max_workers = min(12, len(unique_urls))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(_probe_single_mirror, u, timeout): u for u in unique_urls}
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    # Sort fastest reachable first
    results.sort(key=lambda r: (not r["ok"], r["latency_ms"] if r["latency_ms"] is not None else 999999))
    return results


def get_mirrors(cfg: ConfigManager) -> dict[str, Any]:
    text = cfg.read_text(MIRRORLIST_PATH)
    return parse_mirrorlist(text)


def save_mirrors(
    cfg: ConfigManager,
    mirrors: list[dict[str, Any]],
    preview_only: bool = False,
    dry_run: bool | None = None,
) -> dict[str, Any]:
    new_content = serialize_mirrorlist(mirrors)
    if preview_only:
        return cfg.preview_write(MIRRORLIST_PATH, new_content)
    return cfg.apply_write(
        MIRRORLIST_PATH,
        new_content,
        description="更新软件源列表 (/etc/pacman.d/mirrorlist)",
        dry_run=dry_run,
    )
