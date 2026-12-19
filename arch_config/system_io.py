"""System I/O, terminal logging, unified diff, backups, and safe privilege elevation."""

from __future__ import annotations

import datetime
import difflib
import json
import os
import queue
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ANSI color codes for clean terminal log output
class Ansi:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    CYAN = "\033[38;5;81m"
    BLUE = "\033[38;5;75m"
    PURPLE = "\033[38;5;141m"
    PINK = "\033[38;5;212m"
    GREEN = "\033[38;5;114m"
    YELLOW = "\033[38;5;221m"
    RED = "\033[38;5;203m"
    GRAY = "\033[38;5;245m"


LEVEL_COLORS = {
    "INFO": Ansi.CYAN,
    "OK": Ansi.GREEN,
    "WARN": Ansi.YELLOW,
    "ERROR": Ansi.RED,
    "HTTP": Ansi.PURPLE,
    "ACTION": Ansi.PINK,
}

# Allowed paths for privileged file writes (security allowlist)
ALLOWED_WRITE_PREFIXES = (
    "/etc/pacman.conf",
    "/etc/pacman.d/",
    "/etc/makepkg.conf",
    "/etc/locale.gen",
    "/etc/locale.conf",
    "/etc/vconsole.conf",
    "/etc/hostname",
    "/etc/mkinitcpio.conf",
    "/etc/default/grub",
    "/boot/loader/loader.conf",
)

# Allowed binaries for privileged commands
ALLOWED_PRIV_COMMANDS = {
    "locale-gen",
    "hostnamectl",
    "timedatectl",
    "localectl",
    "systemctl",
    "mkinitcpio",
    "grub-mkconfig",
    "pacman",
    "paccache",
    "reflector",
}


class LogBus:
    """Thread-safe terminal logger + live SSE log stream broadcaster."""

    def __init__(self, max_history: int = 300, use_color: bool | None = None) -> None:
        self._lock = threading.Lock()
        self._history: deque[dict[str, Any]] = deque(maxlen=max_history)
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        if use_color is None:
            self._use_color = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
        else:
            self._use_color = use_color

    def log(self, level: str, message: str, detail: str = "") -> dict[str, Any]:
        level_up = level.upper()
        now = datetime.datetime.now()
        ts = now.strftime("%H:%M:%S")
        entry = {
            "id": uuid.uuid4().hex[:8],
            "timestamp": now.isoformat(timespec="seconds"),
            "time": ts,
            "level": level_up,
            "message": message,
            "detail": detail,
        }
        with self._lock:
            self._history.append(entry)
            subscribers = list(self._subscribers)

        # Print to terminal
        if self._use_color:
            color = LEVEL_COLORS.get(level_up, Ansi.CYAN)
            detail_str = f" {Ansi.GRAY}({detail}){Ansi.RESET}" if detail else ""
            line = f"{Ansi.GRAY}[{ts}]{Ansi.RESET} {color}{Ansi.BOLD}{level_up:<6}{Ansi.RESET} {message}{detail_str}"
        else:
            detail_str = f" ({detail})" if detail else ""
            line = f"[{ts}] {level_up:<6} {message}{detail_str}"
        print(line, flush=True)

        for q in subscribers:
            try:
                q.put_nowait({"event": "log", "data": entry})
            except queue.Full:
                pass

        return entry

    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history)

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=128)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)


def is_path_allowed(target: str) -> bool:
    """Validate whether a target file path is allowed to be written by arch_config."""
    resolved = os.path.abspath(target)
    home_config = os.path.abspath(os.path.expanduser("~/.config"))
    if resolved.startswith(home_config + os.sep):
        return True
    for prefix in ALLOWED_WRITE_PREFIXES:
        if prefix.endswith("/"):
            if resolved.startswith(prefix):
                return True
        elif resolved == prefix:
            return True
    return False


def compute_unified_diff(path: str, old_content: str, new_content: str) -> dict[str, Any]:
    """Compute unified diff and line change counts."""
    old_lines = old_content.splitlines(keepends=True)
    new_lines = new_content.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a{path}",
            tofile=f"b{path}",
            lineterm="",
        )
    )
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    return {
        "changed": old_content != new_content,
        "diff": "\n".join(line.rstrip("\n") for line in diff_lines),
        "added": added,
        "removed": removed,
    }


def format_manual_command(path: str, content: str, post_commands: list[list[str]] | None = None) -> str:
    """Generate a safe copy-pasteable sudo shell snippet for manual application."""
    marker = "ARCH_CONFIG_EOF"
    while marker in content:
        marker += "_END"
    lines = [
        f"sudo cp -a {shlex.quote(path)} {shlex.quote(path)}.bak.$(date +%Y%m%d%H%M%S) 2>/dev/null || true",
        f"sudo tee {shlex.quote(path)} > /dev/null <<'{marker}'",
        content.rstrip("\n"),
        marker,
    ]
    if post_commands:
        for cmd in post_commands:
            lines.append("sudo " + " ".join(shlex.quote(c) for c in cmd))
    return "\n".join(lines)


def run_cmd_capture(argv: list[str], timeout: int = 15) -> tuple[int, str, str]:
    """Run a read-only system command safely and return (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"command timed out after {timeout}s"
    except Exception as exc:
        return 1, "", str(exc)


@dataclass
class BackupEntry:
    id: str
    path: str
    created_at: str
    description: str
    backup_file: str
    size: int = 0


class ConfigManager:
    """Handles safe reads, diffs, backups, and direct or elevated writes."""

    def __init__(
        self,
        logger: LogBus,
        dry_run: bool = False,
        backup_dir: Path | None = None,
        root_prefix: str = "",
    ) -> None:
        self.logger = logger
        self.dry_run = dry_run
        self.root_prefix = root_prefix.rstrip("/")
        if backup_dir is None:
            xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
            self.backup_dir = Path(xdg_data) / "arch_config" / "backups"
        else:
            self.backup_dir = backup_dir
        if self.root_prefix:
            self.theme_file = self.backup_dir.parent / "theme.json"
        else:
            xdg_cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
            self.theme_file = Path(xdg_cfg) / "arch_config" / "theme.json"
        self._backup_lock = threading.Lock()

    def load_theme(self) -> dict[str, Any]:
        """Load persisted UI theme preferences from user config directory."""
        try:
            if self.theme_file.exists():
                data = json.loads(self.theme_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {}

    def save_theme(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist UI theme preferences to user config directory."""
        import re

        hex_re = re.compile(r"^#[0-9a-fA-F]{6}$")
        clean: dict[str, Any] = {}
        mode = str(payload.get("mode", "dark")).lower()
        clean["mode"] = "light" if mode == "light" else "dark"

        preset = str(payload.get("preset", "")).strip()[:40]
        if preset:
            clean["preset"] = preset

        for key in ("accent1", "accent2", "bgStart", "bgEnd", "orb1", "orb2", "orb3"):
            val = str(payload.get(key, "")).strip()
            if hex_re.match(val):
                clean[key] = val.lower()

        try:
            blur = int(payload.get("blur", 16))
            clean["blur"] = max(8, min(24, blur))
        except (TypeError, ValueError):
            clean["blur"] = 16

        self.theme_file.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(str(self.theme_file), json.dumps(clean, ensure_ascii=False, indent=2) + "\n")
        return clean

    def resolve_path(self, path: str) -> str:
        """Resolve system path (supports root_prefix for testing)."""
        if self.root_prefix and path.startswith("/"):
            return self.root_prefix + path
        return os.path.expanduser(path)

    def read_text(self, path: str, default: str = "") -> str:
        real = self.resolve_path(path)
        try:
            with open(real, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except FileNotFoundError:
            return default
        except PermissionError:
            self.logger.log("WARN", f"无权限读取 {path}")
            return default

    def exists(self, path: str) -> bool:
        return os.path.exists(self.resolve_path(path))

    def _ensure_backup_dir(self) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        return self.backup_dir

    def create_backup(self, path: str, content: str, description: str = "") -> dict[str, Any]:
        """Store a timestamped backup snapshot in the user's backup directory."""
        with self._backup_lock:
            bdir = self._ensure_backup_dir()
            now = datetime.datetime.now()
            bid = f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            safe_name = path.strip("/").replace("/", "__")
            snap_file = bdir / f"{bid}__{safe_name}.bak"
            meta_file = bdir / f"{bid}.meta.json"
            snap_file.write_text(content, encoding="utf-8")
            meta = {
                "id": bid,
                "path": path,
                "created_at": now.isoformat(timespec="seconds"),
                "description": description or f"修改 {path}",
                "backup_file": str(snap_file),
                "size": len(content.encode("utf-8")),
            }
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.backup_dir.exists():
            return []
        entries: list[dict[str, Any]] = []
        for meta_path in sorted(self.backup_dir.glob("*.meta.json"), reverse=True):
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                entries.append(data)
            except Exception:
                continue
        return entries

    def get_backup_content(self, backup_id: str) -> tuple[dict[str, Any] | None, str | None]:
        meta_path = self.backup_dir / f"{backup_id}.meta.json"
        if not meta_path.exists():
            return None, None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        snap_path = Path(meta["backup_file"])
        if not snap_path.exists():
            return meta, None
        return meta, snap_path.read_text(encoding="utf-8")

    def preview_write(
        self,
        path: str,
        new_content: str,
        post_commands: list[list[str]] | None = None,
    ) -> dict[str, Any]:
        old_content = self.read_text(path, default="")
        diff_info = compute_unified_diff(path, old_content, new_content)
        diff_info["path"] = path
        diff_info["needs_root"] = self._needs_root(path)
        diff_info["manual_command"] = format_manual_command(path, new_content, post_commands)
        diff_info["post_commands"] = [" ".join(c) for c in (post_commands or [])]
        return diff_info

    def _needs_root(self, path: str) -> bool:
        real = self.resolve_path(path)
        if os.geteuid() == 0:
            return False
        if os.path.exists(real):
            return not os.access(real, os.W_OK)
        parent = os.path.dirname(real) or "/"
        return not os.access(parent, os.W_OK)

    def apply_write(
        self,
        path: str,
        new_content: str,
        description: str = "",
        post_commands: list[list[str]] | None = None,
        dry_run: bool | None = None,
    ) -> dict[str, Any]:
        """Apply a config file change with automatic backup and privilege elevation."""
        effective_dry = self.dry_run if dry_run is None else dry_run
        old_content = self.read_text(path, default="")
        diff_info = compute_unified_diff(path, old_content, new_content)
        manual_cmd = format_manual_command(path, new_content, post_commands)

        if not diff_info["changed"] and not post_commands:
            self.logger.log("INFO", f"{path} 无变更，跳过写入")
            return {
                "ok": True,
                "changed": False,
                "dry_run": effective_dry,
                "message": "配置未发生变化",
                "diff": "",
                "manual_command": manual_cmd,
            }

        if not self.root_prefix and not is_path_allowed(path):
            self.logger.log("ERROR", f"拒绝写入非受控路径: {path}")
            return {
                "ok": False,
                "changed": False,
                "error": f"出于安全限制，不允许写入路径: {path}",
                "manual_command": manual_cmd,
            }

        if effective_dry:
            self.logger.log("ACTION", f"[演练模式] 模拟写入 {path}", f"+{diff_info['added']}/-{diff_info['removed']}")
            return {
                "ok": True,
                "changed": diff_info["changed"],
                "dry_run": True,
                "message": f"[演练模式] 已生成 {path} 变更预览（未实际写入磁盘）",
                "diff": diff_info["diff"],
                "added": diff_info["added"],
                "removed": diff_info["removed"],
                "manual_command": manual_cmd,
            }

        # Always create user-side backup snapshot before touching the file
        backup_meta = None
        if diff_info["changed"]:
            backup_meta = self.create_backup(path, old_content, description or f"更新 {path}")
            self.logger.log("INFO", f"已备份 {path}", f"backup={backup_meta['id']}")

        real_path = self.resolve_path(path)
        needs_root = self._needs_root(path)

        if not needs_root:
            try:
                _atomic_write(real_path, new_content)
                cmd_outputs: list[dict[str, Any]] = []
                for cmd in post_commands or []:
                    if self.root_prefix:
                        cmd_outputs.append({"cmd": " ".join(cmd), "rc": 0, "stdout": "(skipped in test root)", "stderr": ""})
                    else:
                        rc, out, err = run_cmd_capture(cmd, timeout=120)
                        cmd_outputs.append({"cmd": " ".join(cmd), "rc": rc, "stdout": out, "stderr": err})
                        if rc != 0:
                            raise RuntimeError(f"命令执行失败: {' '.join(cmd)}\n{err or out}")
                self.logger.log("OK", f"已成功写入 {path}", f"+{diff_info['added']}/-{diff_info['removed']}")
                return {
                    "ok": True,
                    "changed": True,
                    "dry_run": False,
                    "message": f"已成功应用 {path}",
                    "diff": diff_info["diff"],
                    "backup": backup_meta,
                    "command_outputs": cmd_outputs,
                    "manual_command": manual_cmd,
                }
            except Exception as exc:
                self.logger.log("ERROR", f"写入 {path} 失败", str(exc))
                return {
                    "ok": False,
                    "changed": False,
                    "error": str(exc),
                    "backup": backup_meta,
                    "manual_command": manual_cmd,
                }

        # Needs root elevation -> use pkexec with our structured apply-helper
        return self._elevated_apply(
            writes=[{"path": real_path, "content": new_content}],
            post_commands=post_commands or [],
            summary=description or f"写入 {path}",
            diff_info=diff_info,
            backup_meta=backup_meta,
            manual_cmd=manual_cmd,
        )

    def run_privileged_action(
        self,
        argv: list[str],
        description: str = "",
        dry_run: bool | None = None,
    ) -> dict[str, Any]:
        """Run a whitelisted administrative command directly (if root) or via pkexec."""
        effective_dry = self.dry_run if dry_run is None else dry_run
        if not argv or argv[0] not in ALLOWED_PRIV_COMMANDS:
            return {"ok": False, "error": f"命令不在安全白名单中: {argv[0] if argv else ''}"}

        manual_cmd = "sudo " + " ".join(shlex.quote(c) for c in argv)
        if effective_dry:
            self.logger.log("ACTION", f"[演练模式] 模拟执行: {' '.join(argv)}")
            return {
                "ok": True,
                "dry_run": True,
                "message": f"[演练模式] 将执行: {' '.join(argv)}",
                "manual_command": manual_cmd,
            }

        self.logger.log("ACTION", description or f"执行系统命令: {' '.join(argv)}")
        if os.geteuid() == 0:
            rc, out, err = run_cmd_capture(argv, timeout=180)
            if rc == 0:
                self.logger.log("OK", f"命令执行成功: {' '.join(argv)}")
                return {"ok": True, "stdout": out, "stderr": err, "message": "执行成功", "manual_command": manual_cmd}
            self.logger.log("ERROR", f"命令执行失败 (rc={rc})", err.strip() or out.strip())
            return {"ok": False, "stdout": out, "stderr": err, "error": err.strip() or out.strip() or f"退出码 {rc}", "manual_command": manual_cmd}

        pkexec_bin = shutil.which("pkexec")
        if not pkexec_bin:
            self.logger.log("WARN", "未检测到 pkexec，请使用手动命令或以 sudo 运行 arch_config")
            return {
                "ok": False,
                "error": "系统未安装 pkexec（polkit），请复制下方命令在终端手动执行，或使用 `sudo arch_config` 启动。",
                "manual_command": manual_cmd,
            }

        rc, out, err = run_cmd_capture([pkexec_bin, *argv], timeout=180)
        if rc == 0:
            self.logger.log("OK", f"提权命令执行成功: {' '.join(argv)}")
            return {"ok": True, "stdout": out, "stderr": err, "message": "执行成功", "manual_command": manual_cmd}
        if rc == 126 or rc == 127:
            msg = "用户取消了权限验证或 Polkit 鉴权代理未运行"
        else:
            msg = err.strip() or out.strip() or f"执行失败 (退出码 {rc})"
        self.logger.log("WARN", f"提权命令未完成: {msg}")
        return {"ok": False, "stdout": out, "stderr": err, "error": msg, "manual_command": manual_cmd}

    def _elevated_apply(
        self,
        writes: list[dict[str, str]],
        post_commands: list[list[str]],
        summary: str,
        diff_info: dict[str, Any],
        backup_meta: dict[str, Any] | None,
        manual_cmd: str,
    ) -> dict[str, Any]:
        pkexec_bin = shutil.which("pkexec")
        if not pkexec_bin:
            self.logger.log("WARN", "未找到 pkexec，无法自动提权写入")
            return {
                "ok": False,
                "changed": False,
                "error": "需要 root 权限写入系统配置，但未检测到 pkexec。你可以复制下方命令在终端执行，或使用 `sudo arch_config` 启动。",
                "backup": backup_meta,
                "manual_command": manual_cmd,
            }

        payload = {"writes": writes, "commands": post_commands}
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", prefix="arch_config_apply_", suffix=".json", delete=False) as tf:
                json.dump(payload, tf, ensure_ascii=False)
                tmp_path = tf.name
            os.chmod(tmp_path, 0o600)

            pkg_root = str(Path(__file__).resolve().parent.parent)
            helper_cmd = [
                pkexec_bin,
                sys.executable,
                "-c",
                (
                    "import sys; sys.path.insert(0, sys.argv[1]); "
                    "from arch_config.system_io import run_apply_helper; "
                    "sys.exit(run_apply_helper(sys.argv[2]))"
                ),
                pkg_root,
                tmp_path,
            ]
            self.logger.log("ACTION", f"请求 Polkit 提权以{summary}...")
            rc, out, err = run_cmd_capture(helper_cmd, timeout=180)
            if rc == 0:
                self.logger.log("OK", f"提权写入成功: {summary}")
                result_data: dict[str, Any] = {}
                try:
                    result_data = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
                except Exception:
                    pass
                return {
                    "ok": True,
                    "changed": True,
                    "dry_run": False,
                    "message": f"已通过权限验证并成功{summary}",
                    "diff": diff_info["diff"],
                    "backup": backup_meta,
                    "command_outputs": result_data.get("command_outputs", []),
                    "manual_command": manual_cmd,
                }
            if rc in (126, 127):
                err_msg = "已取消系统权限验证（或当前桌面环境未运行 Polkit 鉴权代理）。可复制下方命令手动执行。"
            else:
                err_msg = (err.strip() or out.strip() or f"提权写入失败 (rc={rc})")
            self.logger.log("WARN", f"提权写入未完成: {err_msg}")
            return {
                "ok": False,
                "changed": False,
                "error": err_msg,
                "backup": backup_meta,
                "manual_command": manual_cmd,
            }
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass


def _atomic_write(real_path: str, content: str) -> None:
    """Atomically write file while preserving existing file mode if present."""
    parent = os.path.dirname(real_path) or "."
    os.makedirs(parent, exist_ok=True)
    mode = 0o644
    uid = gid = -1
    if os.path.exists(real_path):
        st = os.stat(real_path)
        mode = stat.S_IMODE(st.st_mode)
        uid, gid = st.st_uid, st.st_gid

    fd, tmp_name = tempfile.mkstemp(prefix=".arch_config_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_name, mode)
        if os.geteuid() == 0 and uid != -1:
            try:
                os.chown(tmp_name, uid, gid)
            except OSError:
                pass
        os.replace(tmp_name, real_path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def run_apply_helper(payload_file: str) -> int:
    """Privileged helper executed via pkexec to atomically apply validated config writes."""
    try:
        with open(payload_file, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except Exception as exc:
        print(f"Failed to read payload: {exc}", file=sys.stderr)
        return 2

    writes = payload.get("writes", [])
    commands = payload.get("commands", [])

    for item in writes:
        target = item.get("path", "")
        content = item.get("content", "")
        if not is_path_allowed(target):
            print(f"Disallowed write path: {target}", file=sys.stderr)
            return 3
        _atomic_write(target, content)

    cmd_outputs = []
    for cmd in commands:
        if not isinstance(cmd, list) or not cmd or cmd[0] not in ALLOWED_PRIV_COMMANDS:
            print(f"Disallowed command: {cmd}", file=sys.stderr)
            return 4
        rc, out, err = run_cmd_capture(cmd, timeout=180)
        cmd_outputs.append({"cmd": " ".join(cmd), "rc": rc, "stdout": out, "stderr": err})
        if rc != 0:
            print(err or out or f"Command failed: {' '.join(cmd)}", file=sys.stderr)
            return rc

    print(json.dumps({"ok": True, "command_outputs": cmd_outputs}, ensure_ascii=False))
    return 0
