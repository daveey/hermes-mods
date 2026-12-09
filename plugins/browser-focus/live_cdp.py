"""Live interactive Chrome streaming & input bridge over CDP (pure Python stdlib).

Streams the gateway's agent Chrome (via CDP `Page.startScreencast`) to Hermes Desktop's
Live Chrome pane and forwards mouse, wheel, keyboard, text, navigation, and tab actions.
Auto-detaches after 25s of inactivity so there is zero idle CPU/bandwidth when the pane
is closed.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

log = logging.getLogger("browser-focus.live-cdp")

DEFAULT_IDLE_TIMEOUT_S = 25.0
DEFAULT_CDP_FALLBACK = "http://127.0.0.1:9333"

# Key metadata for CDP Input.dispatchKeyEvent: key -> (code, windowsVirtualKeyCode, text)
_SPECIAL_KEYS: dict[str, tuple[str, int, str]] = {
    "Enter": ("Enter", 13, "\r"),
    "Return": ("Enter", 13, "\r"),
    "Backspace": ("Backspace", 8, ""),
    "Tab": ("Tab", 9, "\t"),
    "Escape": ("Escape", 27, ""),
    "Esc": ("Escape", 27, ""),
    "Space": ("Space", 32, " "),
    " ": ("Space", 32, " "),
    "ArrowUp": ("ArrowUp", 38, ""),
    "ArrowDown": ("ArrowDown", 40, ""),
    "ArrowLeft": ("ArrowLeft", 37, ""),
    "ArrowRight": ("ArrowRight", 39, ""),
    "Delete": ("Delete", 46, ""),
    "Home": ("Home", 36, ""),
    "End": ("End", 35, ""),
    "PageUp": ("PageUp", 33, ""),
    "PageDown": ("PageDown", 34, ""),
    "Insert": ("Insert", 45, ""),
    "F1": ("F1", 112, ""),
    "F2": ("F2", 113, ""),
    "F3": ("F3", 114, ""),
    "F4": ("F4", 115, ""),
    "F5": ("F5", 116, ""),
    "F6": ("F6", 117, ""),
    "F7": ("F7", 118, ""),
    "F8": ("F8", 119, ""),
    "F9": ("F9", 120, ""),
    "F10": ("F10", 121, ""),
    "F11": ("F11", 122, ""),
    "F12": ("F12", 123, ""),
}

_EXCLUDED_TAB_PREFIXES = ("devtools://", "chrome-extension://")


def _http_json(url: str, *, method: str = "GET", timeout: float = 2.0) -> Any:
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _normalize_cdp_base(raw: str | None) -> str | None:
    s = (raw or "").strip()
    if not s:
        return None
    m = re.match(r"^(?:https?|wss?)://([^/\s?#]+)", s)
    if m:
        return f"http://{m.group(1)}"
    if re.match(r"^[A-Za-z0-9._-]+:\d+$", s):
        return f"http://{s}"
    return None


def _candidate_cdp_bases(
    *,
    override_base: str | None = None,
    remote_cdp_fn: Callable[[], str | None] | None = None,
    agent_chromes_fn: Callable[[], list[tuple[int, int]]] | None = None,
) -> list[str]:
    candidates: list[str] = []

    def add(raw: str | None) -> None:
        base = _normalize_cdp_base(raw)
        if base and base not in candidates:
            candidates.append(base)

    if override_base:
        add(override_base)
        return candidates

    add(os.environ.get("BROWSER_CDP_URL"))

    if agent_chromes_fn is not None:
        try:
            for _, port in agent_chromes_fn():
                add(f"http://127.0.0.1:{port}")
        except Exception:
            pass

    if remote_cdp_fn is not None:
        try:
            add(remote_cdp_fn())
        except Exception:
            pass

    hss_port = (os.environ.get("HSS_CDP_PORT") or "").strip()
    if hss_port.isdigit():
        add(f"http://127.0.0.1:{hss_port}")

    add(DEFAULT_CDP_FALLBACK)
    return candidates


def discover_cdp_base(
    *,
    override_base: str | None = None,
    remote_cdp_fn: Callable[[], str | None] | None = None,
    agent_chromes_fn: Callable[[], list[tuple[int, int]]] | None = None,
    timeout: float = 1.5,
) -> str | None:
    """Return the first reachable Chrome DevTools HTTP base URL, or None."""
    for base in _candidate_cdp_bases(
        override_base=override_base,
        remote_cdp_fn=remote_cdp_fn,
        agent_chromes_fn=agent_chromes_fn,
    ):
        try:
            data = _http_json(f"{base}/json/list", timeout=timeout)
            if isinstance(data, list):
                return base
        except Exception:
            continue
    return None


def cdp_available(
    *,
    override_base: str | None = None,
    remote_cdp_fn: Callable[[], str | None] | None = None,
    agent_chromes_fn: Callable[[], list[tuple[int, int]]] | None = None,
    timeout: float = 1.0,
) -> bool:
    return discover_cdp_base(
        override_base=override_base,
        remote_cdp_fn=remote_cdp_fn,
        agent_chromes_fn=agent_chromes_fn,
        timeout=timeout,
    ) is not None


def filter_page_tabs(raw_tabs: list[dict]) -> list[dict]:
    """Filter CDP /json/list entries to interactive page targets."""
    pages = [t for t in raw_tabs if isinstance(t, dict) and t.get("type") == "page"]
    filtered = [
        t for t in pages
        if not str(t.get("url", "")).startswith(_EXCLUDED_TAB_PREFIXES)
    ]
    chosen = filtered if filtered else pages
    out: list[dict] = []
    for t in chosen:
        tid = str(t.get("id") or "").strip()
        if not tid:
            continue
        out.append({
            "id": tid,
            "title": str(t.get("title") or "")[:200],
            "url": str(t.get("url") or "")[:1000],
            "ws_url": str(t.get("webSocketDebuggerUrl") or ""),
        })
    return out


def _rewrite_ws_url(ws_url: str, cdp_base: str) -> str:
    """Ensure the WebSocket URL connects to the discovered CDP host:port."""
    if not ws_url:
        return ""
    u_ws = urlparse(ws_url)
    u_base = urlparse(cdp_base)
    if not u_base.hostname:
        return ws_url
    scheme = "wss" if u_base.scheme == "https" else "ws"
    netloc = f"{u_base.hostname}:{u_base.port}" if u_base.port else u_base.hostname
    path = u_ws.path or "/"
    if u_ws.query:
        path = f"{path}?{u_ws.query}"
    return f"{scheme}://{netloc}{path}"


def normalize_navigation_url(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", s):
        return s
    return f"https://{s}"


class _CDPWebSocket:
    """Minimal thread-safe RFC-6455 WebSocket client for Chrome DevTools Protocol."""

    def __init__(
        self,
        ws_url: str,
        *,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        on_close: Callable[[], None] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.ws_url = ws_url
        self._on_event = on_event
        self._on_close = on_close
        self._send_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._next_id = 0
        self._closed = False
        self._buf = b""

        u = urlparse(ws_url)
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "wss" else 80)
        path = u.path or "/"
        if u.query:
            path = f"{path}?{u.query}"

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        try:
            if u.scheme == "wss":
                ctx = ssl.create_default_context()
                raw_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            raw_sock.settimeout(timeout)
            self._sock = raw_sock

            key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host}:{port}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                f"Sec-WebSocket-Version: 13\r\n\r\n"
            )
            self._sock.sendall(req.encode("ascii"))

            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self._sock.recv(4096)
                if not chunk:
                    raise ConnectionError("websocket handshake closed")
                head += chunk
                if len(head) > 65536:
                    raise ConnectionError("websocket handshake too large")

            status_line = head.split(b"\r\n", 1)[0]
            if b" 101 " not in status_line:
                raise ConnectionError(f"websocket handshake refused: {status_line[:80]!r}")

            self._buf = head.split(b"\r\n\r\n", 1)[1]
            # Switch to blocking reads with a short poll timeout so close() unwinds cleanly.
            self._sock.settimeout(1.0)
        except BaseException:
            try:
                raw_sock.close()
            except Exception:
                pass
            raise
        self._reader = threading.Thread(
            target=self._read_loop, name="live-cdp-reader", daemon=True
        )
        self._reader.start()

    @property
    def closed(self) -> bool:
        return self._closed

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        n = len(payload)
        b0 = 0x80 | (opcode & 0x0F)
        if n < 126:
            hdr = bytes([b0, 0x80 | n])
        elif n < 65536:
            hdr = bytes([b0, 0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr = bytes([b0, 0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            if self._closed:
                raise ConnectionError("websocket closed")
            self._sock.sendall(hdr + mask + masked)

    def send_async(self, method: str, params: dict[str, Any] | None = None) -> int:
        with self._pending_lock:
            self._next_id += 1
            mid = self._next_id
        body = json.dumps({"id": mid, "method": method, "params": params or {}}).encode("utf-8")
        self._send_frame(0x1, body)
        return mid

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        ev = threading.Event()
        box: dict[str, Any] = {}
        with self._pending_lock:
            if self._closed:
                raise ConnectionError("websocket closed")
            self._next_id += 1
            mid = self._next_id
            self._pending[mid] = (ev, box)
        try:
            body = json.dumps({"id": mid, "method": method, "params": params or {}}).encode("utf-8")
            self._send_frame(0x1, body)
            if not ev.wait(timeout):
                raise TimeoutError(f"CDP call timed out: {method}")
            if "closed" in box:
                raise ConnectionError(f"CDP websocket closed during {method}")
            if "error" in box:
                raise RuntimeError(f"CDP {method} failed: {box['error']}")
            return box.get("result") or {}
        finally:
            with self._pending_lock:
                self._pending.pop(mid, None)

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            if self._closed:
                raise ConnectionError("websocket closed")
            try:
                chunk = self._sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("websocket EOF")
            self._buf += chunk
        out = self._buf[:n]
        self._buf = self._buf[n:]
        return out

    def _recv_message(self) -> str:
        parts: list[bytes] = []
        while True:
            b0, b1 = self._recv_exact(2)
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if (b1 & 0x80) else None
            payload = self._recv_exact(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            opcode = b0 & 0x0F
            if opcode == 0x8:  # close
                raise ConnectionError("websocket closed by peer")
            if opcode == 0x9:  # ping -> pong
                try:
                    self._send_frame(0xA, payload)
                except Exception:
                    pass
                continue
            if opcode == 0xA:  # pong
                continue
            parts.append(payload)
            if b0 & 0x80:
                return b"".join(parts).decode("utf-8", errors="replace")

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                raw = self._recv_message()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if "id" in msg:
                    mid = msg["id"]
                    with self._pending_lock:
                        waiter = self._pending.get(mid)
                    if waiter is not None:
                        ev, box = waiter
                        if "error" in msg:
                            box["error"] = msg["error"]
                        else:
                            box["result"] = msg.get("result", {})
                        ev.set()
                elif "method" in msg and self._on_event is not None:
                    try:
                        self._on_event(str(msg["method"]), msg.get("params") or {})
                    except Exception as exc:
                        log.debug("live-cdp event handler error: %s", exc)
        except Exception:
            pass
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass
        with self._pending_lock:
            for ev, box in self._pending.values():
                box["closed"] = True
                ev.set()
            self._pending.clear()
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass


def _key_params(
    key: str,
    *,
    code: str | None = None,
    vk: int | None = None,
    modifiers: int = 0,
    text: str | None = None,
) -> dict[str, Any]:
    """Build CDP Input.dispatchKeyEvent parameters with Chrome 156 Enter compatibility."""
    k = str(key or "")
    if k in _SPECIAL_KEYS:
        sp_code, sp_vk, sp_text = _SPECIAL_KEYS[k]
        eff_code = code or sp_code
        eff_vk = sp_vk if vk is None else int(vk)
        eff_text = sp_text if text is None else text
    elif len(k) == 1:
        ch = k
        up = ch.upper()
        if "A" <= up <= "Z":
            eff_code = code or f"Key{up}"
            eff_vk = ord(up) if vk is None else int(vk)
        elif "0" <= ch <= "9":
            eff_code = code or f"Digit{ch}"
            eff_vk = ord(ch) if vk is None else int(vk)
        else:
            eff_code = code or ""
            eff_vk = ord(ch) if vk is None else int(vk)
        eff_text = ch if text is None else text
    else:
        eff_code = code or k
        eff_vk = 0 if vk is None else int(vk)
        eff_text = "" if text is None else text

    params: dict[str, Any] = {
        "code": eff_code,
        "windowsVirtualKeyCode": eff_vk,
        "nativeVirtualKeyCode": eff_vk,
        "modifiers": int(modifiers or 0),
    }
    # Chrome 156 fix: omit `key` for Enter and pass `text: "\r"` so forms submit reliably.
    if k in ("Enter", "Return"):
        params["text"] = "\r"
    else:
        if k:
            params["key"] = k
        if eff_text:
            params["text"] = eff_text
    return params


class LiveBrowserBridge:
    """Thread-safe singleton managing a CDP Page.startScreencast session and input dispatch."""

    def __init__(
        self,
        *,
        override_base: str | None = None,
        remote_cdp_fn: Callable[[], str | None] | None = None,
        agent_chromes_fn: Callable[[], list[tuple[int, int]]] | None = None,
        idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
        reaper_interval_s: float = 1.0,
    ) -> None:
        self._override_base = override_base
        self._remote_cdp_fn = remote_cdp_fn
        self._agent_chromes_fn = agent_chromes_fn
        self._idle_timeout_s = max(0.2, float(idle_timeout_s))
        self._reaper_interval_s = max(0.05, float(reaper_interval_s))

        self._lock = threading.RLock()
        self._attach_lock = threading.Lock()
        self._frame_cond = threading.Condition(self._lock)

        self._ws: _CDPWebSocket | None = None
        self._cdp_base: str | None = None
        self._tab_id: str | None = None
        self._tab_url: str = ""
        self._tab_title: str = ""
        self._width: int = 1280
        self._height: int = 800
        self._quality: int = 70
        self._seq: int = 0
        self._frame: dict[str, Any] | None = None
        self._last_access: float = 0.0
        self._reaper_started = False

    def _ensure_reaper(self) -> None:
        if self._reaper_started:
            return
        self._reaper_started = True
        t = threading.Thread(target=self._reaper_loop, name="live-cdp-idle-reaper", daemon=True)
        t.start()

    def _reaper_loop(self) -> None:
        while True:
            time.sleep(self._reaper_interval_s)
            should_stop = False
            with self._lock:
                if self._ws is not None and not self._ws.closed:
                    if time.monotonic() - self._last_access >= self._idle_timeout_s:
                        should_stop = True
            if should_stop:
                log.debug("live-cdp: idle timeout reached, stopping screencast")
                self.stop()

    def _discover_base(self) -> str | None:
        return discover_cdp_base(
            override_base=self._override_base,
            remote_cdp_fn=self._remote_cdp_fn,
            agent_chromes_fn=self._agent_chromes_fn,
        )

    def _list_tabs_for_base(self, base: str) -> list[dict[str, Any]]:
        raw = _http_json(f"{base}/json/list", timeout=2.0)
        if not isinstance(raw, list):
            return []
        return filter_page_tabs(raw)

    def _public_tabs(self, tabs: list[dict[str, Any]], active_id: str | None) -> list[dict[str, Any]]:
        return [
            {
                "id": t["id"],
                "title": t["title"],
                "url": t["url"],
                "active": t["id"] == active_id,
            }
            for t in tabs
        ]

    def get_tabs(self) -> dict[str, Any]:
        base = self._discover_base()
        if not base:
            return {"available": False, "tabs": [], "active_tab_id": None, "error": "Chrome CDP not reachable"}
        try:
            tabs = self._list_tabs_for_base(base)
        except Exception as exc:
            return {"available": False, "tabs": [], "active_tab_id": None, "error": str(exc)[:200]}
        with self._lock:
            cur = self._tab_id if any(t["id"] == self._tab_id for t in tabs) else (tabs[0]["id"] if tabs else None)
        return {
            "available": True,
            "tabs": self._public_tabs(tabs, cur),
            "active_tab_id": cur,
        }

    def _on_cdp_event(self, ws: _CDPWebSocket, tab_id: str, method: str, params: dict[str, Any]) -> None:
        if method == "Page.screencastFrame":
            session_id = params.get("sessionId")
            if session_id is not None:
                try:
                    ws.send_async("Page.screencastFrameAck", {"sessionId": session_id})
                except Exception:
                    pass
            data_b64 = params.get("data") or ""
            meta = params.get("metadata") or {}
            dev_w = int(meta.get("deviceWidth") or self._width or 1280)
            dev_h = int(meta.get("deviceHeight") or self._height or 800)
            with self._frame_cond:
                if self._ws is not ws or self._tab_id != tab_id:
                    return
                self._seq += 1
                self._frame = {
                    "seq": self._seq,
                    "image": f"data:image/jpeg;base64,{data_b64}" if data_b64 else None,
                    "width": dev_w,
                    "height": dev_h,
                    "device_width": dev_w,
                    "device_height": dev_h,
                    "url": self._tab_url,
                    "title": self._tab_title,
                    "tab_id": tab_id,
                    "ts": time.time(),
                }
                self._frame_cond.notify_all()
        elif method == "Page.frameNavigated":
            frame = params.get("frame") or {}
            if not frame.get("parentId") and frame.get("url"):
                with self._lock:
                    if self._ws is ws and self._tab_id == tab_id:
                        self._tab_url = str(frame["url"])[:1000]
                        if self._frame is not None:
                            self._frame["url"] = self._tab_url

    def _on_ws_close(self, ws: _CDPWebSocket) -> None:
        with self._frame_cond:
            if self._ws is ws:
                self._ws = None
                self._frame_cond.notify_all()

    def _detach_locked(self) -> None:
        ws = self._ws
        self._ws = None
        self._tab_id = None
        if ws is not None:
            try:
                if not ws.closed:
                    ws.send_async("Page.stopScreencast", {})
            except Exception:
                pass
            try:
                ws.close()
            except Exception:
                pass

    def _ensure_attached(
        self,
        base: str,
        target_tab: dict[str, Any],
        width: int,
        height: int,
    ) -> _CDPWebSocket:
        tab_id = target_tab["id"]
        ws_url = _rewrite_ws_url(target_tab.get("ws_url") or "", base)
        if not ws_url:
            ws_url = _rewrite_ws_url(f"ws://127.0.0.1/devtools/page/{tab_id}", base)

        with self._attach_lock:
            restart_ws: _CDPWebSocket | None = None
            quality = self._quality
            with self._lock:
                self._ensure_reaper()
                self._last_access = time.monotonic()
                same_target = (
                    self._ws is not None
                    and not self._ws.closed
                    and self._cdp_base == base
                    and self._tab_id == tab_id
                )
                dims_changed = abs(self._width - width) > 40 or abs(self._height - height) > 40
                if same_target:
                    self._tab_url = target_tab.get("url") or self._tab_url
                    self._tab_title = target_tab.get("title") or self._tab_title
                    ws_existing = self._ws
                    if dims_changed:
                        self._width, self._height = width, height
                        restart_ws = ws_existing
                        quality = self._quality
                    else:
                        return ws_existing

            if restart_ws is not None:
                try:
                    restart_ws.call("Page.stopScreencast", {}, timeout=2.0)
                    restart_ws.call(
                        "Page.startScreencast",
                        {
                            "format": "jpeg",
                            "quality": quality,
                            "maxWidth": width,
                            "maxHeight": height,
                            "everyNthFrame": 1,
                        },
                        timeout=3.0,
                    )
                except Exception:
                    pass
                return restart_ws

            with self._lock:
                self._detach_locked()
                self._cdp_base = base
                self._tab_id = tab_id
                self._tab_url = target_tab.get("url") or ""
                self._tab_title = target_tab.get("title") or ""
                self._width = width
                self._height = height
                self._frame = None

            ws_ref: list[_CDPWebSocket | None] = [None]

            def on_ev(method: str, params: dict[str, Any]) -> None:
                if ws_ref[0] is not None:
                    self._on_cdp_event(ws_ref[0], tab_id, method, params)

            def on_cl() -> None:
                if ws_ref[0] is not None:
                    self._on_ws_close(ws_ref[0])

            ws = _CDPWebSocket(ws_url, on_event=on_ev, on_close=on_cl, timeout=5.0)
            ws_ref[0] = ws

            with self._lock:
                if self._ws is not None and self._ws is not ws:
                    self._detach_locked()
                self._ws = ws
                self._tab_id = tab_id
                self._cdp_base = base
                self._last_access = time.monotonic()

            try:
                ws.call("Page.enable", {}, timeout=3.0)
                ws.call(
                    "Page.startScreencast",
                    {
                        "format": "jpeg",
                        "quality": self._quality,
                        "maxWidth": width,
                        "maxHeight": height,
                        "everyNthFrame": 1,
                    },
                    timeout=3.0,
                )
            except Exception:
                with self._lock:
                    if self._ws is ws:
                        self._detach_locked()
                    else:
                        try:
                            ws.close()
                        except Exception:
                            pass
                raise
            return ws

    def get_frame(
        self,
        *,
        since: int = 0,
        tab_id: str | None = None,
        width: int = 1280,
        height: int = 800,
        timeout: float = 1.5,
    ) -> dict[str, Any]:
        width = max(320, min(2560, int(width or 1280)))
        height = max(240, min(1600, int(height or 800)))
        timeout = max(0.0, min(10.0, float(timeout if timeout is not None else 1.5)))
        since = max(0, int(since or 0))

        with self._lock:
            self._last_access = time.monotonic()

        base = self._discover_base()
        if not base:
            return {
                "available": False,
                "seq": 0,
                "image": None,
                "width": width,
                "height": height,
                "url": "",
                "title": "",
                "tab_id": None,
                "tabs": [],
                "error": "Chrome CDP not reachable",
            }

        try:
            tabs = self._list_tabs_for_base(base)
        except Exception as exc:
            return {
                "available": False,
                "seq": 0,
                "image": None,
                "width": width,
                "height": height,
                "url": "",
                "title": "",
                "tab_id": None,
                "tabs": [],
                "error": str(exc)[:200],
            }

        if not tabs:
            return {
                "available": True,
                "seq": 0,
                "image": None,
                "width": width,
                "height": height,
                "url": "",
                "title": "",
                "tab_id": None,
                "tabs": [],
                "error": "No open Chrome tabs",
            }

        target_tab = None
        if tab_id:
            target_tab = next((t for t in tabs if t["id"] == tab_id), None)
        if target_tab is None:
            with self._lock:
                cur_id = self._tab_id
            if cur_id:
                target_tab = next((t for t in tabs if t["id"] == cur_id), None)
        if target_tab is None:
            target_tab = tabs[0]

        target_id = target_tab["id"]
        try:
            self._ensure_attached(base, target_tab, width, height)
        except Exception as exc:
            return {
                "available": False,
                "seq": 0,
                "image": None,
                "width": width,
                "height": height,
                "url": target_tab.get("url") or "",
                "title": target_tab.get("title") or "",
                "tab_id": target_id,
                "tabs": self._public_tabs(tabs, target_id),
                "error": str(exc)[:200],
            }

        deadline = time.monotonic() + timeout
        with self._frame_cond:
            self._last_access = time.monotonic()
            while True:
                frame = self._frame
                ready = (
                    frame is not None
                    and frame.get("tab_id") == target_id
                    and (since == 0 or int(frame.get("seq", 0)) > since)
                )
                if ready:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._frame_cond.wait(timeout=remaining)
            frame = dict(self._frame) if (self._frame and self._frame.get("tab_id") == target_id) else None
            seq = int(frame["seq"]) if frame else self._seq
            cur_url = (frame.get("url") if frame else "") or target_tab.get("url") or ""
            cur_title = (frame.get("title") if frame else "") or target_tab.get("title") or ""

        return {
            "available": True,
            "seq": seq,
            "image": frame.get("image") if frame else None,
            "width": frame.get("width", width) if frame else width,
            "height": frame.get("height", height) if frame else height,
            "device_width": frame.get("device_width", width) if frame else width,
            "device_height": frame.get("device_height", height) if frame else height,
            "url": cur_url,
            "title": cur_title,
            "tab_id": target_id,
            "tabs": self._public_tabs(tabs, target_id),
        }

    def _require_ws(self, tab_id: str | None = None) -> tuple[_CDPWebSocket, str]:
        base = self._discover_base()
        if not base:
            raise RuntimeError("Chrome CDP not reachable")
        with self._lock:
            self._last_access = time.monotonic()
            if (
                self._ws is not None
                and not self._ws.closed
                and self._cdp_base == base
                and (not tab_id or self._tab_id == tab_id)
            ):
                return self._ws, base
        tabs = self._list_tabs_for_base(base)
        if not tabs:
            raise RuntimeError("No open Chrome tabs")
        target = next((t for t in tabs if t["id"] == tab_id), None) if tab_id else None
        if target is None:
            with self._lock:
                cur_id = self._tab_id
            target = next((t for t in tabs if t["id"] == cur_id), None) or tabs[0]
        ws = self._ensure_attached(base, target, self._width, self._height)
        return ws, base

    def send_input(self, payload: dict[str, Any]) -> dict[str, Any]:
        payload = payload or {}
        kind = str(payload.get("kind") or payload.get("type") or "").strip().lower()
        tab_id = str(payload.get("tab_id") or "").strip() or None

        with self._lock:
            self._last_access = time.monotonic()

        if kind in ("new_tab", "activate_tab", "close_tab"):
            base = self._discover_base()
            if not base:
                return {"ok": False, "error": "Chrome CDP not reachable"}

            if kind == "new_tab":
                url = normalize_navigation_url(str(payload.get("url") or "about:blank"))
                qs = urllib.parse.quote(url, safe=":/?&=#%+~")
                new_url = f"{base}/json/new?{qs}"
                try:
                    created = _http_json(new_url, method="PUT", timeout=3.0)
                except urllib.error.HTTPError as exc:
                    if exc.code == 405:
                        created = _http_json(new_url, method="GET", timeout=3.0)
                    else:
                        raise
                new_tid = str(created.get("id") or "") if isinstance(created, dict) else ""
                if new_tid:
                    try:
                        _http_json(f"{base}/json/activate/{new_tid}", timeout=2.0)
                    except Exception:
                        pass
                    tabs = self._list_tabs_for_base(base)
                    target = next((t for t in tabs if t["id"] == new_tid), None)
                    if target is not None:
                        self._ensure_attached(base, target, self._width, self._height)
                return {"ok": True, "tab_id": new_tid or None, "tab": created if isinstance(created, dict) else None}

            if kind == "activate_tab":
                if not tab_id:
                    return {"ok": False, "error": "tab_id is required"}
                _http_json(f"{base}/json/activate/{tab_id}", timeout=2.0)
                tabs = self._list_tabs_for_base(base)
                target = next((t for t in tabs if t["id"] == tab_id), None)
                if target is not None:
                    self._ensure_attached(base, target, self._width, self._height)
                return {"ok": True, "tab_id": tab_id}

            if kind == "close_tab":
                if not tab_id:
                    return {"ok": False, "error": "tab_id is required"}
                _http_json(f"{base}/json/close/{tab_id}", timeout=2.0)
                with self._lock:
                    if self._tab_id == tab_id:
                        self._detach_locked()
                        self._frame = None
                return {"ok": True, "tab_id": tab_id}

        ws, _ = self._require_ws(tab_id=tab_id)

        if kind == "mouse":
            action = str(payload.get("action") or "click").strip().lower()
            x = float(payload.get("x", 0))
            y = float(payload.get("y", 0))
            button = str(payload.get("button") or "left")
            modifiers = int(payload.get("modifiers") or 0)
            click_count = int(payload.get("clickCount") or payload.get("click_count") or 1)
            if action == "move":
                ws.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": x, "y": y, "button": "none", "modifiers": modifiers},
                )
            elif action == "down":
                ws.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mousePressed", "x": x, "y": y, "button": button, "clickCount": click_count, "modifiers": modifiers},
                )
            elif action == "up":
                ws.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": x, "y": y, "button": button, "clickCount": click_count, "modifiers": modifiers},
                )
            elif action == "click":
                ws.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mousePressed", "x": x, "y": y, "button": button, "clickCount": 1, "modifiers": modifiers},
                )
                ws.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": x, "y": y, "button": button, "clickCount": 1, "modifiers": modifiers},
                )
            elif action == "dblclick":
                for cnt in (1, 2):
                    ws.call(
                        "Input.dispatchMouseEvent",
                        {"type": "mousePressed", "x": x, "y": y, "button": button, "clickCount": cnt, "modifiers": modifiers},
                    )
                    ws.call(
                        "Input.dispatchMouseEvent",
                        {"type": "mouseReleased", "x": x, "y": y, "button": button, "clickCount": cnt, "modifiers": modifiers},
                    )
            else:
                return {"ok": False, "error": f"unknown mouse action: {action}"}
            return {"ok": True}

        if kind == "wheel":
            x = float(payload.get("x", 0))
            y = float(payload.get("y", 0))
            dx = float(payload.get("deltaX", payload.get("delta_x", 0)))
            dy = float(payload.get("deltaY", payload.get("delta_y", 0)))
            modifiers = int(payload.get("modifiers") or 0)
            ws.call(
                "Input.dispatchMouseEvent",
                {"type": "mouseWheel", "x": x, "y": y, "deltaX": dx, "deltaY": dy, "modifiers": modifiers},
            )
            return {"ok": True}

        if kind == "key":
            key = str(payload.get("key") or "")
            if not key:
                return {"ok": False, "error": "key is required"}
            params = _key_params(
                key,
                code=payload.get("code"),
                vk=payload.get("windowsVirtualKeyCode"),
                modifiers=int(payload.get("modifiers") or 0),
                text=payload.get("text"),
            )
            action = str(payload.get("action") or "press").strip().lower()
            if action in ("press", "down"):
                ws.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", **params})
            if action in ("press", "up"):
                up_params = {k: v for k, v in params.items() if k != "text"}
                ws.call("Input.dispatchKeyEvent", {"type": "keyUp", **up_params})
            return {"ok": True}

        if kind == "text":
            text = str(payload.get("text") or "")
            if text:
                ws.call("Input.insertText", {"text": text})
            return {"ok": True}

        if kind == "navigate":
            url = normalize_navigation_url(str(payload.get("url") or ""))
            if not url:
                return {"ok": False, "error": "url is required"}
            res = ws.call("Page.navigate", {"url": url})
            return {"ok": True, "url": url, "frameId": res.get("frameId")}

        if kind in ("back", "forward"):
            hist = ws.call("Page.getNavigationHistory", {})
            entries = hist.get("entries") or []
            cur_idx = int(hist.get("currentIndex", -1))
            next_idx = cur_idx - 1 if kind == "back" else cur_idx + 1
            if 0 <= next_idx < len(entries):
                ws.call("Page.navigateToHistoryEntry", {"entryId": entries[next_idx]["id"]})
                return {"ok": True, "moved": True, "url": entries[next_idx].get("url")}
            return {"ok": True, "moved": False}

        if kind == "reload":
            ws.call("Page.reload", {"ignoreCache": bool(payload.get("ignore_cache", False))})
            return {"ok": True}

        return {"ok": False, "error": f"unknown input kind: {kind}"}

    def stop(self) -> dict[str, Any]:
        with self._frame_cond:
            self._detach_locked()
            self._frame = None
            self._frame_cond.notify_all()
        return {"stopped": True}


_bridge_lock = threading.Lock()
_bridge: LiveBrowserBridge | None = None


def get_bridge(
    *,
    remote_cdp_fn: Callable[[], str | None] | None = None,
    agent_chromes_fn: Callable[[], list[tuple[int, int]]] | None = None,
) -> LiveBrowserBridge:
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = LiveBrowserBridge(
                remote_cdp_fn=remote_cdp_fn,
                agent_chromes_fn=agent_chromes_fn,
            )
        else:
            if remote_cdp_fn is not None and _bridge._remote_cdp_fn is None:
                _bridge._remote_cdp_fn = remote_cdp_fn
            if agent_chromes_fn is not None and _bridge._agent_chromes_fn is None:
                _bridge._agent_chromes_fn = agent_chromes_fn
        return _bridge
