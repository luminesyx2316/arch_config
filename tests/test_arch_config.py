"""Unit and integration tests for arch_config."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from arch_config.modules import boot, locale_time, makepkg, mirrors, pacman
from arch_config.server import ArchConfigHTTPServer
from arch_config.system_io import ConfigManager, LogBus

SAMPLE_PACMAN_CONF = """#
# /etc/pacman.conf
#
[options]
HoldPkg     = pacman glibc
Architecture = auto
#Color
CheckSpace
#VerbosePkgLists
ParallelDownloads = 5
SigLevel    = Required DatabaseOptional
LocalFileSigLevel = Optional

#[core-testing]
#Include = /etc/pacman.d/mirrorlist

[core]
Include = /etc/pacman.d/mirrorlist

[extra]
Include = /etc/pacman.d/mirrorlist

#[multilib]
#Include = /etc/pacman.d/mirrorlist
"""

SAMPLE_MIRRORLIST = """##
## Arch Linux repository mirrorlist
##
## China
Server = https://mirrors.tuna.tsinghua.edu.cn/archlinux/$repo/os/$arch
#Server = https://mirrors.ustc.edu.cn/archlinux/$repo/os/$arch
## Worldwide
Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch
"""

SAMPLE_MAKEPKG_CONF = """#
# /etc/makepkg.conf
#
#MAKEFLAGS="-j2"
BUILDENV=(!distcc color !ccache check !sign)
OPTIONS=(strip docs !libtool !staticlibs emptydirs zipman purge debug lto)
#PACKAGER="John Doe <john@doe.com>"
COMPRESSZST=(zstd -c -T0 -)
PKGEXT='.pkg.tar.zst'
"""

SAMPLE_MKINITCPIO = """# /etc/mkinitcpio.conf
MODULES=()
HOOKS=(base systemd autodetect microcode modconf kms keyboard sd-vconsole block filesystems fsck)
#COMPRESSION="zstd"
"""

SAMPLE_LOCALE_GEN = """# /etc/locale.gen
#en_US.UTF-8 UTF-8
#zh_CN.UTF-8 UTF-8
ja_JP.UTF-8 UTF-8
"""


class ParserAndWriterTests(unittest.TestCase):
    def test_mirrorlist_roundtrip(self) -> None:
        parsed = mirrors.parse_mirrorlist(SAMPLE_MIRRORLIST)
        self.assertEqual(len(parsed["mirrors"]), 3)
        self.assertTrue(parsed["mirrors"][0]["enabled"])
        self.assertFalse(parsed["mirrors"][1]["enabled"])
        self.assertEqual(parsed["mirrors"][0]["region"], "China")

        parsed["mirrors"][1]["enabled"] = True
        out = mirrors.serialize_mirrorlist(parsed["mirrors"])
        self.assertIn("Server = https://mirrors.ustc.edu.cn/archlinux/$repo/os/$arch", out)
        self.assertIn("Server = https://mirrors.tuna.tsinghua.edu.cn/archlinux/$repo/os/$arch", out)

    def test_pacman_conf_preserves_comments_and_updates_options_and_repos(self) -> None:
        parsed = pacman.parse_pacman_conf(SAMPLE_PACMAN_CONF)
        self.assertFalse(parsed["options"]["Color"])
        self.assertEqual(parsed["options"]["ParallelDownloads"], 5)

        opts = dict(parsed["options"])
        opts["Color"] = True
        opts["ILoveCandy"] = True
        opts["ParallelDownloads"] = 10

        repos = list(parsed["repos"])
        for r in repos:
            if r["name"] == "multilib":
                r["enabled"] = True
        repos.append(
            {
                "name": "archlinuxcn",
                "enabled": True,
                "servers": ["https://mirrors.ustc.edu.cn/archlinuxcn/$arch"],
                "include": "",
                "sig_level": "",
            }
        )

        updated = pacman.apply_pacman_conf_changes(SAMPLE_PACMAN_CONF, opts, repos)
        self.assertIn("\nColor\n", updated)
        self.assertIn("\nILoveCandy\n", updated)
        self.assertIn("ParallelDownloads = 10", updated)
        self.assertIn("\n[multilib]\nInclude = /etc/pacman.d/mirrorlist", updated)
        self.assertIn("\n[archlinuxcn]\nServer = https://mirrors.ustc.edu.cn/archlinuxcn/$arch", updated)

        # Re-parse updated output
        reparsed = pacman.parse_pacman_conf(updated)
        self.assertTrue(reparsed["options"]["Color"])
        self.assertTrue(reparsed["options"]["ILoveCandy"])
        self.assertEqual(reparsed["options"]["ParallelDownloads"], 10)
        multilib = next(r for r in reparsed["repos"] if r["name"] == "multilib")
        self.assertTrue(multilib["enabled"])

    def test_makepkg_conf_edit(self) -> None:
        parsed = makepkg.parse_makepkg_conf(SAMPLE_MAKEPKG_CONF)
        self.assertFalse(parsed["makeflags_enabled"])
        self.assertTrue(parsed["options"]["debug"])

        parsed["makeflags_enabled"] = True
        parsed["makeflags"] = "-j16"
        parsed["options"]["debug"] = False
        parsed["pkgext"] = ".pkg.tar"

        updated = makepkg.apply_makepkg_changes(SAMPLE_MAKEPKG_CONF, parsed)
        self.assertIn('MAKEFLAGS="-j16"', updated)
        self.assertIn("!debug", updated)
        self.assertIn("PKGEXT='.pkg.tar'", updated)

    def test_mkinitcpio_edit(self) -> None:
        updated = boot.apply_mkinitcpio_changes(
            SAMPLE_MKINITCPIO,
            modules=["amdgpu", "btrfs"],
            hooks=["base", "systemd", "autodetect", "filesystems"],
            compression="zstd",
        )
        self.assertIn("MODULES=(amdgpu btrfs)", updated)
        self.assertIn("HOOKS=(base systemd autodetect filesystems)", updated)
        self.assertIn('COMPRESSION="zstd"', updated)

    def test_locale_gen_edit(self) -> None:
        updated = locale_time.apply_locale_gen_content(
            SAMPLE_LOCALE_GEN,
            enabled_entries=["en_US.UTF-8 UTF-8", "zh_CN.UTF-8 UTF-8"],
        )
        self.assertIn("\nen_US.UTF-8 UTF-8\n", updated)
        self.assertIn("\nzh_CN.UTF-8 UTF-8\n", updated)
        self.assertIn("\n#ja_JP.UTF-8 UTF-8\n", updated)


class ServerAndLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = Path(self.tmpdir.name)
        (root / "etc" / "pacman.d").mkdir(parents=True)
        (root / "etc" / "pacman.conf").write_text(SAMPLE_PACMAN_CONF, encoding="utf-8")
        (root / "etc" / "pacman.d" / "mirrorlist").write_text(SAMPLE_MIRRORLIST, encoding="utf-8")
        (root / "etc" / "makepkg.conf").write_text(SAMPLE_MAKEPKG_CONF, encoding="utf-8")
        (root / "etc" / "mkinitcpio.conf").write_text(SAMPLE_MKINITCPIO, encoding="utf-8")
        (root / "etc" / "locale.gen").write_text(SAMPLE_LOCALE_GEN, encoding="utf-8")
        (root / "etc" / "hostname").write_text("arch-test\n", encoding="utf-8")
        (root / "etc" / "os-release").write_text('PRETTY_NAME="Arch Linux"\n', encoding="utf-8")

        self.logger = LogBus(use_color=False)
        self.cfg = ConfigManager(
            logger=self.logger,
            dry_run=False,
            backup_dir=root / "backups",
            root_prefix=str(root),
        )
        self.server = ArchConfigHTTPServer(
            ("127.0.0.1", 0),
            config_manager=self.cfg,
            logger=self.logger,
            token="testtoken123",
            auto_exit=True,
            grace_seconds=0.4,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}/testtoken123"

    def tearDown(self) -> None:
        self.server.request_shutdown("teardown")
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)
        self.tmpdir.cleanup()

    def test_token_auth_rejects_unauthorized(self) -> None:
        host, port = self.server.server_address[:2]
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"http://{host}:{port}/wrongtoken/api/overview", timeout=3)
        self.assertEqual(ctx.exception.code, 403)

    def test_endpoints_and_backup_restore(self) -> None:
        # Index HTML serves with injected bootstrap config
        with urllib.request.urlopen(f"{self.base}/", timeout=3) as r:
            html = r.read().decode("utf-8")
            self.assertIn("arch_config", html)
            self.assertIn("testtoken123", html)

        # GET pacman config
        with urllib.request.urlopen(f"{self.base}/api/pacman", timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["data"]["options"]["ParallelDownloads"], 5)

        # Save modified pacman config -> creates backup and writes to tmp root
        opts = data["data"]["options"]
        opts["Color"] = True
        opts["ILoveCandy"] = True
        req = urllib.request.Request(
            f"{self.base}/api/pacman/save",
            data=json.dumps({"options": opts, "repos": data["data"]["repos"], "preview": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            res = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res["ok"])
            self.assertTrue(res["changed"])
            backup_id = res["backup"]["id"]

        # Verify written file
        written = self.cfg.read_text("/etc/pacman.conf")
        self.assertIn("ILoveCandy", written)

        # Restore backup
        req_restore = urllib.request.Request(
            f"{self.base}/api/backups/restore",
            data=json.dumps({"id": backup_id, "preview": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_restore, timeout=3) as r:
            res2 = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res2["ok"])
        restored = self.cfg.read_text("/etc/pacman.conf")
        self.assertNotIn("ILoveCandy", restored)

    def test_theme_persistence_and_bootstrap_injection(self) -> None:
        payload = {
            "mode": "light",
            "preset": "frost-light",
            "accent1": "#0284c7",
            "accent2": "#6366f1",
            "bgStart": "#dbeafe",
            "bgEnd": "#ede9fe",
            "orb1": "#38bdf8",
            "orb2": "#818cf8",
            "orb3": "#f472b6",
            "blur": 20,
        }
        req = urllib.request.Request(
            f"{self.base}/api/theme",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            res = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["mode"], "light")
            self.assertEqual(res["data"]["blur"], 20)

        with urllib.request.urlopen(f"{self.base}/api/theme", timeout=3) as r:
            res_get = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res_get["ok"])
            self.assertEqual(res_get["data"]["accent1"], "#0284c7")

        # Verify saved theme is injected directly into index.html bootstrap
        with urllib.request.urlopen(f"{self.base}/", timeout=3) as r:
            html = r.read().decode("utf-8")
            self.assertIn("frost-light", html)
            self.assertIn("#0284c7", html)

    def test_browser_close_triggers_auto_shutdown(self) -> None:
        # Connect SSE client, read initial event, then close socket + send beacon
        resp = urllib.request.urlopen(f"{self.base}/api/events?client_id=tab1", timeout=3)
        line = resp.readline().decode("utf-8")
        self.assertIn("event: init", line)
        self.assertEqual(self.server.tracker.active_count(), 1)

        # Simulate closing browser tab
        resp.close()
        req = urllib.request.Request(
            f"{self.base}/api/client-leave",
            data=json.dumps({"client_id": "tab1"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            self.assertEqual(r.status, 200)

        # Wait past grace_seconds (0.4s) and trigger watchdog check
        time.sleep(0.5)
        fired = self.server.tracker.check_idle_shutdown()
        self.assertTrue(fired)
        self.assertTrue(self.server.stop_event.is_set())
        self.assertEqual(self.server.shutdown_reason, "browser_closed")


class CLISignalTests(unittest.TestCase):
    def test_cli_sigint_clean_exit(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-m", "arch_config", "--no-browser", "--dry-run", "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            # Wait until server prints startup line
            deadline = time.time() + 5.0
            output_lines = []
            while time.time() < deadline:
                line = proc.stdout.readline()
                if not line:
                    break
                output_lines.append(line)
                if "本地配置服务已启动" in line:
                    break
            self.assertTrue(any("本地配置服务已启动" in l for l in output_lines), "".join(output_lines))

            # Send SIGINT (Ctrl+C)
            proc.send_signal(signal.SIGINT)
            rc = proc.wait(timeout=5)
            rest_out, rest_err = proc.communicate(timeout=2)
            full_out = "".join(output_lines) + rest_out
            self.assertEqual(rc, 0, f"Expected exit code 0, got {rc}. stderr={rest_err}")
            self.assertIn("arch_config 已退出", full_out)
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
