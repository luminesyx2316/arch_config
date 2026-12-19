"""CLI entry point for arch_config."""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser

from . import __version__
from .server import ArchConfigHTTPServer
from .system_io import Ansi, ConfigManager, LogBus, run_apply_helper


def _print_banner(url: str, dry_run: bool, auto_exit: bool, use_color: bool) -> None:
    if use_color:
        print(
            f"\n{Ansi.CYAN}{Ansi.BOLD}  ╭─────────────────────────────────────────────────────────╮{Ansi.RESET}\n"
            f"{Ansi.CYAN}{Ansi.BOLD}  │{Ansi.RESET}  {Ansi.PURPLE}{Ansi.BOLD}arch_config{Ansi.RESET} {Ansi.GRAY}v{__version__}{Ansi.RESET}  ·  Arch Linux 图形化配置中心       {Ansi.CYAN}{Ansi.BOLD}│{Ansi.RESET}\n"
            f"{Ansi.CYAN}{Ansi.BOLD}  ╰─────────────────────────────────────────────────────────╯{Ansi.RESET}\n"
            f"  {Ansi.GRAY}访问地址:{Ansi.RESET}  {Ansi.BLUE}{Ansi.BOLD}{url}{Ansi.RESET}\n"
            f"  {Ansi.GRAY}运行模式:{Ansi.RESET}  {'演练模式 (Dry-Run，不写入系统文件)' if dry_run else ('Root 直接写入模式' if os.geteuid() == 0 else '标准模式 (修改系统文件时通过 Polkit/pkexec 提权)')}\n"
            f"  {Ansi.GRAY}退出方式:{Ansi.RESET}  {'关闭浏览器标签页，或在终端按 Ctrl+C 自动结束' if auto_exit else '在终端按 Ctrl+C 结束 (--no-auto-exit 已启用)'}\n",
            flush=True,
        )
    else:
        print(
            f"\n=== arch_config v{__version__} · Arch Linux 图形化配置中心 ===\n"
            f"访问地址: {url}\n"
            f"运行模式: {'演练模式 (Dry-Run)' if dry_run else ('Root 直接写入' if os.geteuid() == 0 else '标准模式 (pkexec 提权)')}\n"
            f"退出方式: {'关闭浏览器页面或按 Ctrl+C 结束' if auto_exit else '按 Ctrl+C 结束'}\n",
            flush=True,
        )


def _open_browser(url: str, logger: LogBus) -> None:
    """Open URL in the user's default web browser cleanly without blocking."""
    try:
        # Prefer xdg-open on Linux desktops when DISPLAY/WAYLAND_DISPLAY is present
        if (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("xdg-open"):
            subprocess.Popen(
                ["xdg-open", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            logger.log("INFO", "已调用系统默认浏览器打开配置页面 (xdg-open)")
            return
        opened = webbrowser.open(url, new=2)
        if opened:
            logger.log("INFO", "已调用浏览器打开配置页面")
        else:
            logger.log("WARN", "未能自动拉起浏览器，请手动复制上方 URL 到浏览器访问")
    except Exception as exc:
        logger.log("WARN", "自动打开浏览器失败，请手动访问上方地址", str(exc))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="arch_config",
        description="arch_config — 启动本地 Web GUI 面板，以玻璃拟态界面可视化自定义 Arch Linux 配置。",
    )
    parser.add_argument(
        "-p",
        "--port",
        type=int,
        default=0,
        help="指定本地监听端口（默认 0 自动分配空闲端口）",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="绑定地址（默认 127.0.0.1，仅限本机访问）",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="仅启动服务并在终端输出链接，不自动打开浏览器",
    )
    parser.add_argument(
        "--no-auto-exit",
        action="store_true",
        help="关闭浏览器页面后不自动退出服务（仅通过 Ctrl+C 停止）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="演练模式：所有修改仅生成 Diff 预览与手动命令，不实际修改系统文件",
    )
    parser.add_argument(
        "--grace-seconds",
        type=float,
        default=2.5,
        help="检测到浏览器关闭后等待重连（如刷新页面）的宽限秒数（默认 2.5s）",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--apply-helper",
        metavar="PAYLOAD_JSON",
        help=argparse.SUPPRESS,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.apply_helper:
        return run_apply_helper(args.apply_helper)

    use_color = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
    logger = LogBus(use_color=use_color)
    cfg = ConfigManager(logger=logger, dry_run=args.dry_run)

    try:
        server = ArchConfigHTTPServer(
            (args.host, args.port),
            config_manager=cfg,
            logger=logger,
            auto_exit=not args.no_auto_exit,
            grace_seconds=args.grace_seconds,
        )
    except OSError as exc:
        logger.log("ERROR", f"无法监听 {args.host}:{args.port}", str(exc))
        return 1

    url = server.base_url
    _print_banner(url, dry_run=args.dry_run, auto_exit=not args.no_auto_exit, use_color=use_color)
    logger.log("INFO", "本地配置服务已启动", f"{args.host}:{server.server_address[1]}")

    # Handle SIGINT (Ctrl+C) & SIGTERM gracefully
    def _signal_handler(signum: int, _frame: object) -> None:
        sig_name = "Ctrl+C (SIGINT)" if signum == signal.SIGINT else f"信号 {signum}"
        if not server.stop_event.is_set():
            print("", flush=True)
            logger.log("INFO", f"收到 {sig_name}，正在停止 arch_config...")
            server.request_shutdown("signal")

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    serve_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True)
    serve_thread.start()

    if not args.no_browser:
        threading.Timer(0.2, _open_browser, args=(url, logger)).start()
    else:
        logger.log("INFO", "已启用 --no-browser，请手动在浏览器中打开上方地址")

    # Main watchdog loop: monitors stop_event and browser-close auto-shutdown
    try:
        while not server.stop_event.is_set():
            server.tracker.check_idle_shutdown()
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("", flush=True)
        logger.log("INFO", "收到 Ctrl+C，正在停止 arch_config...")
        server.request_shutdown("signal")

    reason = server.shutdown_reason
    if reason == "browser_closed":
        logger.log("OK", "检测到浏览器页面已关闭，正在安全退出 arch_config...")
    elif reason == "ui_shutdown":
        logger.log("OK", "已收到界面退出指令，正在安全关闭服务...")

    server.shutdown()
    server.server_close()
    serve_thread.join(timeout=2.0)
    logger.log("INFO", "arch_config 已退出，再见！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
