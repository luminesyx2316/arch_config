"""Threaded local HTTP server with token auth, REST API, and SSE browser-close detection."""

from __future__ import annotations

import json
import mimetypes
import queue
import secrets
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .modules import boot, locale_time, makepkg, mirrors, overview, pacman, services
from .system_io import ConfigManager, LogBus

WEB_DIR = Path(__file__).resolve().parent / "web"


class ClientSessionTracker:
    """Tracks live browser tabs via SSE + sendBeacon to auto-exit when browser closes."""

    def __init__(
        self,
        logger: LogBus,
        on_all_closed: Callable[[str], None],
        grace_seconds: float = 2.5,
        auto_exit: bool = True,
    ) -> None:
        self.logger = logger
        self.on_all_closed = on_all_closed
        self.grace_seconds = grace_seconds
        self.auto_exit = auto_exit

        self._lock = threading.Lock()
        self._sse_clients: dict[str, int] = {}
        self._has_connected = False
        self._last_disconnect_at: float | None = None
        self._shutdown_triggered = False

    def client_connected(self, client_id: str) -> None:
        with self._lock:
            first_ever = not self._has_connected
            self._has_connected = True
            self._last_disconnect_at = None
            prev = self._sse_clients.get(client_id, 0)
            self._sse_clients[client_id] = prev + 1
            count = len(self._sse_clients)
        if first_ever:
            self.logger.log("OK", "浏览器界面已连接", f"client={client_id[:8]} active={count}")
        else:
            self.logger.log("INFO", "浏览器页面重新连接", f"client={client_id[:8]} active={count}")

    def client_disconnected(self, client_id: str, reason: str = "sse_closed") -> None:
        with self._lock:
            if client_id in self._sse_clients:
                if reason == "beacon":
                    self._sse_clients.pop(client_id, None)
                else:
                    rem = self._sse_clients[client_id] - 1
                    if rem <= 0:
                        self._sse_clients.pop(client_id, None)
                    else:
                        self._sse_clients[client_id] = rem
            active = len(self._sse_clients)
            if self._has_connected and active == 0 and self._last_disconnect_at is None:
                self._last_disconnect_at = time.monotonic()
        self.logger.log("INFO", "浏览器连接断开", f"client={client_id[:8]} reason={reason} active={active}")

    def active_count(self) -> int:
        with self._lock:
            return len(self._sse_clients)

    def check_idle_shutdown(self) -> bool:
        """Called periodically by watchdog; returns True if shutdown was triggered."""
        if not self.auto_exit:
            return False
        should_fire = False
        with self._lock:
            if (
                not self._shutdown_triggered
                and self._has_connected
                and len(self._sse_clients) == 0
                and self._last_disconnect_at is not None
                and (time.monotonic() - self._last_disconnect_at) >= self.grace_seconds
            ):
                self._shutdown_triggered = True
                should_fire = True
        if should_fire:
            self.on_all_closed("browser_closed")
        return should_fire

    def trigger_manual_shutdown(self, reason: str = "ui_shutdown") -> None:
        with self._lock:
            if self._shutdown_triggered:
                return
            self._shutdown_triggered = True
        self.on_all_closed(reason)


class ArchConfigHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        config_manager: ConfigManager,
        logger: LogBus,
        token: str | None = None,
        auto_exit: bool = True,
        grace_seconds: float = 2.5,
    ) -> None:
        self.config_manager = config_manager
        self.logger = logger
        self.token = token or secrets.token_urlsafe(18)
        self.stop_event = threading.Event()
        self.shutdown_reason: str = ""
        self.tracker = ClientSessionTracker(
            logger=logger,
            on_all_closed=self.request_shutdown,
            grace_seconds=grace_seconds,
            auto_exit=auto_exit,
        )
        super().__init__(server_address, ArchConfigRequestHandler)

    @property
    def base_url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}/{self.token}/"

    def request_shutdown(self, reason: str) -> None:
        if not self.stop_event.is_set():
            self.shutdown_reason = reason
            self.stop_event.set()


class ArchConfigRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: ArchConfigHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress default stderr HTTP noise; we log structured entries via LogBus
        pass

    def _parse_path(self) -> tuple[bool, str, dict[str, list[str]]]:
        parsed = urllib.parse.urlsplit(self.path)
        raw_path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        prefix = f"/{self.server.token}"
        if raw_path == prefix or raw_path == prefix + "/":
            return True, "/", query
        if raw_path.startswith(prefix + "/"):
            return True, raw_path[len(prefix) :], query

        # Also accept token via header for direct /api/... calls
        hdr_token = self.headers.get("X-ArchConfig-Token", "")
        if hdr_token and secrets.compare_digest(hdr_token, self.server.token):
            return True, raw_path, query
        return False, raw_path, query

    def _check_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host, port = self.server.server_address[:2]
        allowed = {f"http://{host}:{port}", f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
        return origin in allowed

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("Request payload too large")
        raw = self.rfile.read(length)
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == f"/{self.server.token}":
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", f"/{self.server.token}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        ok, subpath, query = self._parse_path()
        if not ok:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid or missing session token"})
            return

        if subpath == "/api/events":
            self._handle_sse(query)
            return

        if subpath.startswith("/api/"):
            self._handle_api_get(subpath, query)
            return

        self._serve_static(subpath)

    def do_POST(self) -> None:  # noqa: N802
        ok, subpath, query = self._parse_path()
        if not ok:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid or missing session token"})
            return
        if not self._check_origin():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid origin"})
            return
        self._handle_api_post(subpath, query)

    def _serve_static(self, subpath: str) -> None:
        rel = "index.html" if subpath in ("", "/") else subpath.lstrip("/")
        if ".." in rel or rel.startswith("/"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid path"})
            return
        target = (WEB_DIR / rel).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            return
        mime, _ = mimetypes.guess_type(str(target))
        if mime is None:
            mime = "application/octet-stream"
        if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
            mime = f"{mime}; charset=utf-8"

        data = target.read_bytes()
        if rel == "index.html":
            # Inject session metadata directly into index.html for seamless frontend bootstrapping
            text = data.decode("utf-8")
            boot_cfg = json.dumps(
                {
                    "token": self.server.token,
                    "basePath": f"/{self.server.token}",
                    "version": __version__,
                    "dryRun": self.server.config_manager.dry_run,
                    "theme": self.server.config_manager.load_theme(),
                },
                ensure_ascii=False,
            )
            text = text.replace("__ARCH_CONFIG_BOOTSTRAP__", boot_cfg)
            data = text.encode("utf-8")
        self._send_bytes(HTTPStatus.OK, data, mime)

    def _handle_sse(self, query: dict[str, list[str]]) -> None:
        client_id = (query.get("client_id") or [secrets.token_hex(6)])[0]
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        self.server.tracker.client_connected(client_id)
        log_q = self.server.logger.subscribe()
        try:
            # Initial hello + recent log history
            init_payload = json.dumps(
                {
                    "client_id": client_id,
                    "version": __version__,
                    "dry_run": self.server.config_manager.dry_run,
                    "logs": self.server.logger.history()[-80:],
                },
                ensure_ascii=False,
            )
            self.wfile.write(f"event: init\ndata: {init_payload}\n\n".encode("utf-8"))
            self.wfile.flush()

            last_ping = time.monotonic()
            while not self.server.stop_event.is_set():
                try:
                    msg = log_q.get(timeout=0.4)
                    ev = msg.get("event", "message")
                    data = json.dumps(msg.get("data", {}), ensure_ascii=False)
                    self.wfile.write(f"event: {ev}\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    if time.monotonic() - last_ping >= 5.0:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.server.logger.unsubscribe(log_q)
            self.server.tracker.client_disconnected(client_id, reason="sse_closed")

    def _handle_api_get(self, subpath: str, query: dict[str, list[str]]) -> None:
        cfg = self.server.config_manager
        try:
            if subpath == "/api/overview":
                self.server.logger.log("HTTP", "GET /api/overview")
                self._send_json(HTTPStatus.OK, {"ok": True, "data": overview.get_overview(cfg)})
            elif subpath == "/api/mirrors":
                self.server.logger.log("HTTP", "GET /api/mirrors")
                self._send_json(HTTPStatus.OK, {"ok": True, "data": mirrors.get_mirrors(cfg)})
            elif subpath == "/api/pacman":
                self.server.logger.log("HTTP", "GET /api/pacman")
                self._send_json(HTTPStatus.OK, {"ok": True, "data": pacman.get_pacman_conf(cfg)})
            elif subpath == "/api/makepkg":
                self.server.logger.log("HTTP", "GET /api/makepkg")
                self._send_json(HTTPStatus.OK, {"ok": True, "data": makepkg.get_makepkg_conf(cfg)})
            elif subpath == "/api/system":
                self.server.logger.log("HTTP", "GET /api/system")
                self._send_json(HTTPStatus.OK, {"ok": True, "data": locale_time.get_system_settings(cfg)})
            elif subpath == "/api/boot":
                self.server.logger.log("HTTP", "GET /api/boot")
                self._send_json(HTTPStatus.OK, {"ok": True, "data": boot.get_boot_config(cfg)})
            elif subpath == "/api/services":
                search = (query.get("search") or [""])[0]
                state = (query.get("state") or ["all"])[0]
                self.server.logger.log("HTTP", "GET /api/services", f"state={state} q={search!r}" if search else f"state={state}")
                data = services.list_services(search=search, state_filter=state)
                data["maintenance"] = services.get_maintenance_info()
                self._send_json(HTTPStatus.OK, {"ok": True, "data": data})
            elif subpath == "/api/backups":
                self.server.logger.log("HTTP", "GET /api/backups")
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "data": {
                            "backups": cfg.list_backups(),
                            "backup_dir": str(cfg.backup_dir),
                            "logs": self.server.logger.history(),
                        },
                    },
                )
            elif subpath == "/api/theme":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": cfg.load_theme()})
            elif subpath == "/api/backups/content":
                bid = (query.get("id") or [""])[0]
                meta, content = cfg.get_backup_content(bid)
                if not meta or content is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "备份不存在"})
                    return
                current = cfg.read_text(meta["path"])
                diff = cfg.preview_write(meta["path"], content)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": {"meta": meta, "content": content, "current": current, "diff": diff}},
                )
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown endpoint: {subpath}"})
        except Exception as exc:
            self.server.logger.log("ERROR", f"API GET 异常: {subpath}", str(exc))
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    def _handle_api_post(self, subpath: str, query: dict[str, list[str]]) -> None:
        cfg = self.server.config_manager
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON: {exc}"})
            return

        preview_only = bool(body.get("preview", False))
        req_dry = body.get("dry_run")
        dry_run = bool(req_dry) if req_dry is not None else None

        try:
            if subpath == "/api/client-leave":
                client_id = body.get("client_id") or (query.get("client_id") or [""])[0]
                if client_id:
                    self.server.tracker.client_disconnected(client_id, reason="beacon")
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if subpath == "/api/shutdown":
                self.server.logger.log("ACTION", "收到来自 Web 界面的退出请求")
                self._send_json(HTTPStatus.OK, {"ok": True, "message": "正在安全退出 arch_config..."})
                threading.Timer(0.15, lambda: self.server.tracker.trigger_manual_shutdown("ui_shutdown")).start()
                return

            if subpath == "/api/settings/dry-run":
                cfg.dry_run = bool(body.get("dry_run", False))
                self.server.logger.log("INFO", f"{'开启' if cfg.dry_run else '关闭'}全局演练模式 (Dry-Run)")
                self._send_json(HTTPStatus.OK, {"ok": True, "dry_run": cfg.dry_run})
                return

            if subpath == "/api/theme":
                saved = cfg.save_theme(body)
                self.server.logger.log("INFO", "已保存界面主题配色", f"mode={saved.get('mode')} accent={saved.get('accent1', '-')}")
                self._send_json(HTTPStatus.OK, {"ok": True, "data": saved})
                return

            if subpath == "/api/mirrors/benchmark":
                urls = body.get("urls", [])
                self.server.logger.log("ACTION", f"开始并发测速 {len(urls)} 个软件源镜像...")
                results = mirrors.benchmark_mirrors(urls)
                ok_cnt = sum(1 for r in results if r["ok"])
                self.server.logger.log("OK", f"镜像测速完成 ({ok_cnt}/{len(results)} 可达)")
                self._send_json(HTTPStatus.OK, {"ok": True, "results": results})
                return

            if subpath == "/api/mirrors/save":
                self.server.logger.log("HTTP", "POST /api/mirrors/save", "preview" if preview_only else "apply")
                res = mirrors.save_mirrors(cfg, body.get("mirrors", []), preview_only=preview_only, dry_run=dry_run)
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/pacman/save":
                self.server.logger.log("HTTP", "POST /api/pacman/save", "preview" if preview_only else "apply")
                res = pacman.save_pacman_conf(
                    cfg,
                    body.get("options", {}),
                    body.get("repos", []),
                    preview_only=preview_only,
                    dry_run=dry_run,
                )
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/makepkg/save":
                self.server.logger.log("HTTP", "POST /api/makepkg/save", "preview" if preview_only else "apply")
                res = makepkg.save_makepkg_conf(cfg, body, preview_only=preview_only, dry_run=dry_run)
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/system/hostname":
                res = locale_time.save_hostname(cfg, body.get("hostname", ""), preview_only=preview_only, dry_run=dry_run)
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/system/time":
                res = locale_time.set_timezone_ntp(
                    cfg,
                    timezone=body.get("timezone"),
                    ntp=body.get("ntp"),
                    dry_run=dry_run,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if subpath == "/api/system/locale-gen":
                res = locale_time.save_locale_gen(
                    cfg,
                    enabled_locales=body.get("enabled_locales", []),
                    run_locale_gen=bool(body.get("run_locale_gen", True)),
                    preview_only=preview_only,
                    dry_run=dry_run,
                )
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/system/locale-conf":
                res = locale_time.save_locale_conf(cfg, body.get("lang", ""), preview_only=preview_only, dry_run=dry_run)
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/system/vconsole":
                res = locale_time.save_vconsole(
                    cfg,
                    keymap=body.get("keymap", "us"),
                    font=body.get("font", ""),
                    preview_only=preview_only,
                    dry_run=dry_run,
                )
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/boot/mkinitcpio":
                res = boot.save_mkinitcpio(
                    cfg,
                    modules=body.get("modules", []),
                    hooks=body.get("hooks", []),
                    compression=body.get("compression", ""),
                    rebuild_initramfs=bool(body.get("rebuild_initramfs", False)),
                    preview_only=preview_only,
                    dry_run=dry_run,
                )
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            if subpath == "/api/services/control":
                res = services.control_service(
                    cfg,
                    unit=body.get("unit", ""),
                    action=body.get("action", ""),
                    dry_run=dry_run,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if subpath == "/api/maintenance/run":
                res = services.run_maintenance_action(cfg, action=body.get("action", ""), dry_run=dry_run)
                self._send_json(HTTPStatus.OK, res)
                return

            if subpath == "/api/backups/restore":
                bid = body.get("id", "")
                meta, content = cfg.get_backup_content(bid)
                if not meta or content is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "备份不存在"})
                    return
                if preview_only:
                    res = cfg.preview_write(meta["path"], content)
                else:
                    res = cfg.apply_write(
                        meta["path"],
                        content,
                        description=f"恢复备份 {bid} -> {meta['path']}",
                        dry_run=dry_run,
                    )
                self._send_json(HTTPStatus.OK, {"ok": res.get("ok", True), **res})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown endpoint: {subpath}"})
        except Exception as exc:
            self.server.logger.log("ERROR", f"API POST 异常: {subpath}", str(exc))
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
