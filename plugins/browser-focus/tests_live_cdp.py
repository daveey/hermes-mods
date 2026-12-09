"""Real loopback HTTP+WebSocket tests for plugins/browser-focus/live_cdp.py and reveal status."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import pathlib
import socket
import struct
import threading
import time
import unittest
from urllib.parse import unquote
from unittest import mock

_DIR = pathlib.Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


live_cdp = _load("live_cdp_test_mod", "live_cdp.py")
bf = _load("browser_focus_live_test_mod", "__init__.py")

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class FakeCDPServer:
    """Minimal real TCP HTTP + RFC-6455 WebSocket server mimicking Chrome DevTools Protocol."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._stop = False
        self._lock = threading.Lock()
        self.tabs: list[dict] = [
            {
                "id": "tab-1",
                "type": "page",
                "title": "Example Home",
                "url": "https://example.com/",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/tab-1",
            },
            {
                "id": "tab-2",
                "type": "page",
                "title": "Sign in - Test",
                "url": "https://accounts.google.com/signin",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/tab-2",
            },
            {
                "id": "devtools-1",
                "type": "page",
                "title": "DevTools",
                "url": "devtools://devtools/bundled/inspector.html",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/devtools-1",
            },
            {
                "id": "ext-1",
                "type": "page",
                "title": "Extension",
                "url": "chrome-extension://abcdef/bg.html",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/ext-1",
            },
        ]
        self.http_requests: list[tuple[str, str]] = []
        self.cdp_commands: list[tuple[str, str, dict]] = []  # (tab_id, method, params)
        self.ws_connections: dict[str, socket.socket] = {}
        self.ws_closed_events: list[str] = []
        self.history = [
            {"id": 10, "url": "https://first.example/"},
            {"id": 11, "url": "https://example.com/"},
            {"id": 12, "url": "https://next.example/"},
        ]
        self.history_index = 1
        self._next_frame_id = 1
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
            t.start()

    def _ws_send_text(self, conn: socket.socket, text: str) -> None:
        data = text.encode("utf-8")
        n = len(data)
        if n < 126:
            hdr = bytes([0x81, n])
        elif n < 65536:
            hdr = bytes([0x81, 126]) + struct.pack(">H", n)
        else:
            hdr = bytes([0x81, 127]) + struct.pack(">Q", n)
        conn.sendall(hdr + data)

    def push_frame(self, tab_id: str, payload_bytes: bytes = b"\xff\xd8FAKEJPEG", width: int = 1280, height: int = 800) -> int:
        with self._lock:
            conn = self.ws_connections.get(tab_id)
            sid = self._next_frame_id
            self._next_frame_id += 1
        if conn is None:
            raise RuntimeError(f"no ws connection for {tab_id}")
        ev = {
            "method": "Page.screencastFrame",
            "params": {
                "data": base64.b64encode(payload_bytes).decode("ascii"),
                "metadata": {"deviceWidth": width, "deviceHeight": height},
                "sessionId": sid,
            },
        }
        self._ws_send_text(conn, json.dumps(ev))
        return sid

    def _recv_exact(self, conn: socket.socket, buf: bytearray, n: int) -> bytes:
        while len(buf) < n:
            chunk = conn.recv(65536)
            if not chunk:
                raise ConnectionError("EOF")
            buf.extend(chunk)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    def _handle_conn(self, conn: socket.socket) -> None:
        conn.settimeout(2.0)
        buf = bytearray()
        try:
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
            sep = buf.index(b"\r\n\r\n")
            head = bytes(buf[:sep]).decode("iso-8859-1")
            del buf[: sep + 4]
            lines = head.split("\r\n")
            parts = lines[0].split(" ")
            method, path = parts[0], parts[1]
            headers = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("upgrade", "").lower() == "websocket":
                key = headers["sec-websocket-key"]
                accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                tab_id = path.rsplit("/", 1)[-1]
                self._serve_ws(conn, buf, tab_id)
                return

            with self._lock:
                self.http_requests.append((method, path))

            if path == "/json/list":
                with self._lock:
                    body = json.dumps(self.tabs).encode("utf-8")
                self._send_http(conn, 200, body)
            elif path.startswith("/json/activate/"):
                tid = path.split("/json/activate/", 1)[1]
                with self._lock:
                    idx = next((i for i, t in enumerate(self.tabs) if t["id"] == tid), None)
                    if idx is not None:
                        t = self.tabs.pop(idx)
                        self.tabs.insert(0, t)
                self._send_http(conn, 200, b"Target activated")
            elif path.startswith("/json/close/"):
                tid = path.split("/json/close/", 1)[1]
                with self._lock:
                    self.tabs = [t for t in self.tabs if t["id"] != tid]
                self._send_http(conn, 200, b"Target is closing")
            elif path.startswith("/json/new"):
                qs = path.split("?", 1)[1] if "?" in path else "about:blank"
                url = unquote(qs)
                new_id = f"tab-new-{len(self.tabs) + 1}"
                tab = {
                    "id": new_id,
                    "type": "page",
                    "title": "New Tab",
                    "url": url,
                    "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/{new_id}",
                }
                with self._lock:
                    self.tabs.insert(0, tab)
                self._send_http(conn, 200, json.dumps(tab).encode("utf-8"))
            else:
                self._send_http(conn, 404, b"not found")
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _send_http(self, conn: socket.socket, status: int, body: bytes) -> None:
        resp = (
            f"HTTP/1.1 {status} OK\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        conn.sendall(resp)

    def _serve_ws(self, conn: socket.socket, buf: bytearray, tab_id: str) -> None:
        with self._lock:
            self.ws_connections[tab_id] = conn
        conn.settimeout(0.5)
        try:
            while not self._stop:
                try:
                    b0, b1 = self._recv_exact(conn, buf, 2)
                except socket.timeout:
                    continue
                length = b1 & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self._recv_exact(conn, buf, 2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._recv_exact(conn, buf, 8))[0]
                mask = self._recv_exact(conn, buf, 4) if (b1 & 0x80) else None
                payload = self._recv_exact(conn, buf, length) if length else b""
                if mask:
                    payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                opcode = b0 & 0x0F
                if opcode == 0x8:
                    break
                if opcode != 0x1:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                mid = msg.get("id")
                method = msg.get("method", "")
                params = msg.get("params") or {}
                with self._lock:
                    self.cdp_commands.append((tab_id, method, params))
                result: dict = {}
                if method == "Page.getNavigationHistory":
                    result = {"currentIndex": self.history_index, "entries": list(self.history)}
                elif method == "Page.navigate":
                    result = {"frameId": "main-frame"}
                self._ws_send_text(conn, json.dumps({"id": mid, "result": result}))
                if method == "Page.startScreencast":
                    self.push_frame(
                        tab_id,
                        payload_bytes=f"FRAME-{tab_id}-1".encode(),
                        width=int(params.get("maxWidth") or 1280),
                        height=int(params.get("maxHeight") or 800),
                    )
        except Exception:
            pass
        finally:
            with self._lock:
                if self.ws_connections.get(tab_id) is conn:
                    self.ws_connections.pop(tab_id, None)
                self.ws_closed_events.append(tab_id)

    def close(self) -> None:
        self._stop = True
        with self._lock:
            for c in list(self.ws_connections.values()):
                try:
                    c.close()
                except Exception:
                    pass
        try:
            self._sock.close()
        except Exception:
            pass


class TestLiveCDP(unittest.TestCase):
    def setUp(self) -> None:
        self.cdp = FakeCDPServer()
        self.bridge = live_cdp.LiveBrowserBridge(
            override_base=self.cdp.base_url,
            idle_timeout_s=25.0,
            reaper_interval_s=0.1,
        )

    def tearDown(self) -> None:
        self.bridge.stop()
        self.cdp.close()

    def test_tabs_filter_out_devtools_and_extensions(self) -> None:
        res = self.bridge.get_tabs()
        self.assertTrue(res["available"])
        self.assertEqual([t["id"] for t in res["tabs"]], ["tab-1", "tab-2"])
        self.assertEqual(res["active_tab_id"], "tab-1")

    def test_screencast_frame_delivery_ack_and_since_long_poll(self) -> None:
        f1 = self.bridge.get_frame(since=0, width=1024, height=768, timeout=2.0)
        self.assertTrue(f1["available"])
        self.assertEqual(f1["tab_id"], "tab-1")
        self.assertEqual(f1["seq"], 1)
        self.assertEqual(f1["width"], 1024)
        self.assertEqual(f1["height"], 768)
        self.assertTrue(f1["image"].startswith("data:image/jpeg;base64,"))
        decoded = base64.b64decode(f1["image"].split(",", 1)[1])
        self.assertEqual(decoded, b"FRAME-tab-1-1")

        # Verify Page.screencastFrameAck was sent back immediately
        deadline = time.time() + 1.0
        while time.time() < deadline:
            acks = [c for c in self.cdp.cdp_commands if c[1] == "Page.screencastFrameAck"]
            if acks:
                break
            time.sleep(0.02)
        acks = [c for c in self.cdp.cdp_commands if c[1] == "Page.screencastFrameAck"]
        self.assertGreaterEqual(len(acks), 1)
        self.assertEqual(acks[0][2]["sessionId"], 1)

        # Long-poll since=1 wakes immediately when a new frame arrives
        holder: dict = {}

        def waiter() -> None:
            holder["f2"] = self.bridge.get_frame(since=1, width=1024, height=768, timeout=3.0)

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.08)
        self.cdp.push_frame("tab-1", payload_bytes=b"FRAME-tab-1-2", width=1024, height=768)
        t.join(timeout=2.0)
        self.assertIn("f2", holder)
        self.assertEqual(holder["f2"]["seq"], 2)
        decoded2 = base64.b64decode(holder["f2"]["image"].split(",", 1)[1])
        self.assertEqual(decoded2, b"FRAME-tab-1-2")

    def test_input_mouse_wheel_key_enter_text_navigate_and_history(self) -> None:
        self.bridge.get_frame(since=0, timeout=2.0)
        self.cdp.cdp_commands.clear()

        self.assertTrue(self.bridge.send_input({"kind": "mouse", "action": "click", "x": 120, "y": 240})["ok"])
        self.assertTrue(self.bridge.send_input({"kind": "wheel", "x": 120, "y": 240, "deltaX": 0, "deltaY": 180})["ok"])
        self.assertTrue(self.bridge.send_input({"kind": "key", "key": "Enter"})["ok"])
        self.assertTrue(self.bridge.send_input({"kind": "text", "text": "hello world"})["ok"])
        nav = self.bridge.send_input({"kind": "navigate", "url": "openai.com/login"})
        self.assertTrue(nav["ok"])
        self.assertEqual(nav["url"], "https://openai.com/login")
        back = self.bridge.send_input({"kind": "back"})
        self.assertTrue(back["ok"] and back["moved"])
        fwd = self.bridge.send_input({"kind": "forward"})
        self.assertTrue(fwd["ok"] and fwd["moved"])
        self.assertTrue(self.bridge.send_input({"kind": "reload"})["ok"])

        methods = [m for _, m, _ in self.cdp.cdp_commands]
        self.assertIn("Input.dispatchMouseEvent", methods)
        self.assertIn("Input.dispatchKeyEvent", methods)
        self.assertIn("Input.insertText", methods)
        self.assertIn("Page.navigate", methods)
        self.assertIn("Page.getNavigationHistory", methods)
        self.assertIn("Page.navigateToHistoryEntry", methods)
        self.assertIn("Page.reload", methods)

        # Chrome 156 Enter fix: rawKeyDown omits `key` and includes text="\r"
        enter_downs = [
            p for _, m, p in self.cdp.cdp_commands
            if m == "Input.dispatchKeyEvent" and p.get("type") == "rawKeyDown" and p.get("code") == "Enter"
        ]
        self.assertEqual(len(enter_downs), 1)
        self.assertNotIn("key", enter_downs[0])
        self.assertEqual(enter_downs[0]["text"], "\r")
        self.assertEqual(enter_downs[0]["windowsVirtualKeyCode"], 13)

    def test_tab_actions_activate_new_and_close(self) -> None:
        self.bridge.get_frame(since=0, timeout=2.0)

        act = self.bridge.send_input({"kind": "activate_tab", "tab_id": "tab-2"})
        self.assertTrue(act["ok"])
        f_tab2 = self.bridge.get_frame(since=0, tab_id="tab-2", timeout=2.0)
        self.assertEqual(f_tab2["tab_id"], "tab-2")

        created = self.bridge.send_input({"kind": "new_tab", "url": "example.org"})
        self.assertTrue(created["ok"])
        new_id = created["tab_id"]
        self.assertTrue(new_id)

        closed = self.bridge.send_input({"kind": "close_tab", "tab_id": new_id})
        self.assertTrue(closed["ok"])
        tabs_after = self.bridge.get_tabs()["tabs"]
        self.assertNotIn(new_id, [t["id"] for t in tabs_after])

    def test_idle_auto_stop_detaches_screencast(self) -> None:
        short_bridge = live_cdp.LiveBrowserBridge(
            override_base=self.cdp.base_url,
            idle_timeout_s=0.3,
            reaper_interval_s=0.05,
        )
        try:
            f = short_bridge.get_frame(since=0, timeout=2.0)
            self.assertTrue(f["available"])
            self.assertIsNotNone(short_bridge._ws)

            deadline = time.time() + 2.0
            while time.time() < deadline and short_bridge._ws is not None:
                time.sleep(0.05)
            self.assertIsNone(short_bridge._ws)
            stop_cmds = [c for c in self.cdp.cdp_commands if c[1] == "Page.stopScreencast"]
            self.assertGreaterEqual(len(stop_cmds), 1)
        finally:
            short_bridge.stop()

    def test_reveal_propagation_in_status(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.object(bf, "_hermes_home", return_value=home), \
             mock.patch.object(bf, "agent_chromes", return_value=[]), \
             mock.patch.object(bf, "remote_cdp", return_value=self.cdp.base_url), \
             mock.patch.object(bf, "_chrome_agent_cli", return_value=None), \
             mock.patch.object(bf, "_tab_ledger_dir", return_value=None), \
             mock.patch.object(bf, "_quiet", return_value=False):
            bf._reveal_seq = 0
            bf._reveal_request = None
            st_before = bf.status()
            self.assertFalse(st_before["available"])
            self.assertTrue(st_before["cdp_available"])
            self.assertTrue(st_before["live_available"])
            self.assertIsNone(st_before["reveal"])

            res = bf.focus(match="accounts.google.com")
            self.assertTrue(res["focused"])

            st_after = bf.status()
            self.assertIsNotNone(st_after["reveal"])
            self.assertEqual(st_after["reveal"]["seq"], 1)
            self.assertEqual(st_after["reveal"]["tab_id"], "tab-2")
            self.assertIn("accounts.google.com", st_after["reveal"]["url"])

            # Cross-process simulation: clear in-memory state (as in hermes-always-on-backend)
            bf._reveal_seq = 0
            bf._reveal_request = None
            st_other_proc = bf.status()
            self.assertIsNotNone(st_other_proc["reveal"])
            self.assertEqual(st_other_proc["reveal"]["seq"], 1)
            self.assertEqual(st_other_proc["reveal"]["tab_id"], "tab-2")

            # Subsequent focus increments monotonically past persisted seq
            res2 = bf.focus(match="example.com")
            self.assertTrue(res2["focused"])
            self.assertEqual(bf.status()["reveal"]["seq"], 2)

    def test_resize_under_incoming_frames_no_deadlock_and_concurrent_attach_no_leak(self) -> None:
        # Concurrent initial attaches serialize cleanly and leave a single active WS
        results: list[dict] = []
        threads = [
            threading.Thread(target=lambda: results.append(self.bridge.get_frame(since=0, width=1024, height=768, timeout=2.0)))
            for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r["available"] for r in results))
        self.assertEqual(len(self.cdp.ws_connections), 1)

        # Resize while frames are pushed from the server thread does not deadlock
        stop_push = threading.Event()

        def pusher() -> None:
            while not stop_push.is_set():
                try:
                    self.cdp.push_frame("tab-1", payload_bytes=b"PUSH", width=1024, height=768)
                except Exception:
                    pass
                time.sleep(0.01)

        pt = threading.Thread(target=pusher, daemon=True)
        pt.start()
        try:
            resized = self.bridge.get_frame(since=0, width=1440, height=900, timeout=2.0)
            self.assertTrue(resized["available"])
        finally:
            stop_push.set()
            pt.join(timeout=1.0)
        stop_cmds = [c for c in self.cdp.cdp_commands if c[1] == "Page.stopScreencast"]
        self.assertGreaterEqual(len(stop_cmds), 1)


if __name__ == "__main__":
    unittest.main()
