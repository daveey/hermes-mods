"""Bounded CP SSE invalidation transport; no canonical data or action writes."""
from __future__ import annotations

import json
import socket
import threading
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TOPICS = ('cards', 'lanes', 'workers', 'sessions')
MAX_FRAME = 65536


def frames(response):
    """Decode bounded SSE frames, ignoring comments and unknown fields."""
    event, ident, data, size = 'message', None, [], 0
    while True:
        raw = response.readline(MAX_FRAME + 1)
        if not raw:
            return  # an incomplete final frame does not advance the cursor
        size += len(raw)
        if size > MAX_FRAME:
            raise ValueError('CP event frame exceeds limit')
        line = raw.decode('utf-8').rstrip('\r\n')
        if not line:
            if data:
                yield event, ident, json.loads('\n'.join(data))
            event, ident, data, size = 'message', None, [], 0
            continue
        field, _, value = line.partition(':')
        value = value[1:] if value.startswith(' ') else value
        if field == 'event':
            event = value
        elif field == 'id':
            ident = value
        elif field == 'data':
            data.append(value)


class EventStream:
    """One reconnecting stream per feed, with a cursor committed after delivery.

    Socket timeouts bound both half-open connections and generation retirement.
    A reconnect resync is itself an invalidation, including retention gaps.
    """
    def __init__(self, base_url, token, on_event, *, opener=urlopen, refusal=None, on_health=None):
        if refusal:
            raise RuntimeError(refusal)
        self.url, self.token = base_url.rstrip('/'), token
        self.on_event, self.opener = on_event, opener
        self.cursor = None
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.response = None
        self.healthy = False
        self.on_health = on_health
        self._delivered = False
        self.thread = threading.Thread(target=self.run, name='session-panel-aurora-sse', daemon=True)

    def _health(self, healthy):
        if self.healthy != healthy:
            self.healthy = healthy
            if self.on_health is not None:
                self.on_health(healthy)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        with self.lock:
            response = self.response
        # shutdown interrupts readline without acquiring BufferedReader's lock.
        try:
            response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
        except (AttributeError, OSError):
            pass

    def consume(self, response):
        for event, ident, body in frames(response):
            if self.stop.is_set():
                return
            if not isinstance(body, dict):
                raise ValueError('CP event data must be an object')
            if event not in ('change', 'resync'):
                continue
            topic = body.get('topic') if event == 'change' else None
            if event == 'change' and topic not in TOPICS:
                raise ValueError('unexpected CP event topic')
            cursor = str(ident) if ident is not None else ''
            if not cursor.isdecimal():
                raise ValueError('CP event cursor missing or invalid')
            self.on_event(topic, body.get('entity_id'))
            self.cursor = cursor
            self._delivered = True
            self._health(True)

    def run(self):
        delay = 1.0
        while not self.stop.is_set():
            params = {'topics': ','.join(TOPICS)}
            if self.cursor is not None:
                params['cursor'] = self.cursor
            headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'text/event-stream'}
            if self.cursor is not None:
                headers['Last-Event-ID'] = self.cursor
            request = Request(self.url + '/v1/events?' + urlencode(params), headers=headers)
            self._delivered = False
            try:
                with self.opener(request, timeout=20) as response:
                    if 'text/event-stream' not in response.headers.get('Content-Type', ''):
                        raise ValueError('CP did not return an event stream')
                    with self.lock:
                        self.response = response
                    if self.stop.is_set():
                        return
                    self.consume(response)
            except Exception:
                # Never log request headers or server bodies (may contain secrets).
                pass
            finally:
                self._health(False)
                with self.lock:
                    self.response = None
            # Opening a socket is not recovery: only an accepted invalidation
            # resets backoff, even when the server then immediately closes.
            if self._delivered:
                delay = 1.0
            if self.stop.wait(delay):
                break
            delay = min(30.0, delay * 2)
