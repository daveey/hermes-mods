"""The always-on backend must not serialize app startup behind projection warming."""
import threading
import time

import pytest


def test_backend_default_starts_warm_without_waiting(gate, monkeypatch):
    monkeypatch.setenv("HERMES_ALWAYS_ON_BACKEND", "9148")
    monkeypatch.delenv("ASK_GATE_WARM_JOIN_S", raising=False)
    assert gate._warm_join_s() == 0.0


@pytest.mark.parametrize("backend,expected", [(None, 4.0), ("0", 4.0), ("true", 4.0),
                                               ("1", 0.0), ("9148", 0.0), ("65535", 0.0),
                                               ("65536", 4.0), ("-1", 4.0), ("9" * 5000, 4.0)])
def test_only_backend_port_selects_nonblocking_default(gate, monkeypatch, backend, expected):
    monkeypatch.delenv("ASK_GATE_WARM_JOIN_S", raising=False)
    if backend is None:
        monkeypatch.delenv("HERMES_ALWAYS_ON_BACKEND", raising=False)
    else:
        monkeypatch.setenv("HERMES_ALWAYS_ON_BACKEND", backend)
    assert gate._warm_join_s() == expected


@pytest.mark.parametrize("backend", ["0", "1"])
@pytest.mark.parametrize("override,expected", [("0", 0.0), ("0.3", 0.3), ("4", 4.0), ("-1", 0.0)])
def test_explicit_join_override_keeps_precedence_and_negative_clamp(gate, monkeypatch, backend, override, expected):
    monkeypatch.setenv("HERMES_ALWAYS_ON_BACKEND", backend)
    monkeypatch.setenv("ASK_GATE_WARM_JOIN_S", override)
    assert gate._warm_join_s() == expected


@pytest.mark.parametrize("backend,expected", [("0", 4.0), ("9148", 0.0)])
@pytest.mark.parametrize("override", ["", "broken"])
def test_invalid_override_uses_surface_default(gate, monkeypatch, backend, override, expected):
    monkeypatch.setenv("HERMES_ALWAYS_ON_BACKEND", backend)
    monkeypatch.setenv("ASK_GATE_WARM_JOIN_S", override)
    assert gate._warm_join_s() == expected


class _Context:
    def __init__(self):
        self.hooks = {}

    def get_config(self, key, default=None):
        return default

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def on_unload(self, fn):
        pass


def test_backend_register_never_starts_a_consumer_producer(gate, monkeypatch):
    monkeypatch.setenv("HERMES_ALWAYS_ON_BACKEND", "9148")
    monkeypatch.delenv("ASK_GATE_NO_PREWARM", raising=False)
    monkeypatch.setattr(gate.core, "warm_projection", lambda: pytest.fail('consumer warm producer'))
    ctx = _Context()
    began = time.monotonic()
    gate.register(ctx)
    assert time.monotonic() - began < 0.5
    assert ctx.hooks == {"pre_llm_call": gate.pre_llm_call, "post_tool_call": gate.post_tool_call,
                         "pre_tool_call": gate.pre_tool_call, "pre_final_gate": gate.pre_final_gate}


def test_immediate_backend_turn_unknown_until_publication_then_recovers(gate, monkeypatch, tmp_path):
    from persisted_fixture import publish_boards
    monkeypatch.setenv("HERMES_ALWAYS_ON_BACKEND", "9148")
    gate.register(_Context())
    assert gate.core.linked_state('chat') == ([], False)
    assert 'coverage unknown' in gate.core.l1_block('chat', None)
    publish_boards(gate, 'chat', [])
    began = time.monotonic()
    assert gate.core.linked_state('chat') == ([], True)
    assert time.monotonic() - began < 0.5
    assert gate.core.l1_block('chat', None) is None
