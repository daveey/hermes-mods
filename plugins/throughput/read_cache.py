"""Bounded UI-only advisory cache; never writes scheduler or hysteresis state."""
from concurrent.futures import Future
import logging
import threading
import time


class ReadCache:
    def __init__(self, ttl=15.0, stale_ttl=300.0, max_entries=64):
        self.ttl, self.stale_ttl, self.max_entries = ttl, stale_ttl, max_entries
        self.lock = threading.Lock()
        self.values, self.flights = {}, {}

    def get(self, key, build):
        with self.lock:
            hit = self.values.get(key)
            age = time.monotonic() - hit[0] if hit is not None else float("inf")
            if hit is not None and age < self.ttl:
                return hit[1]
            stale = hit[1] if hit is not None and age < self.stale_ttl else None
            flight = self.flights.get(key)
            owner = flight is None
            if owner:
                flight = self.flights[key] = Future()
        assert flight is not None
        if owner:
            def refresh():
                try:
                    value = build()
                    with self.lock:
                        self.values[key] = (time.monotonic(), value)
                        while len(self.values) > self.max_entries:
                            del self.values[min(self.values, key=lambda k: self.values[k][0])]
                    flight.set_result(value)
                except BaseException as exc:
                    flight.set_exception(exc)
                    if stale is not None:
                        logging.getLogger(__name__).debug("advisory refresh failed", exc_info=True)
                finally:
                    with self.lock:
                        del self.flights[key]
            try:
                if stale is None:
                    refresh()
                else:
                    threading.Thread(target=refresh, name="throughput-concurrency-refresh", daemon=True).start()
            except BaseException as exc:
                with self.lock:
                    self.flights.pop(key, None)
                flight.set_exception(exc)
                if stale is None:
                    raise
                logging.getLogger(__name__).debug("advisory refresh launch failed", exc_info=True)
        return stale if stale is not None else flight.result()
