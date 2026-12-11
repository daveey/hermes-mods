"""``hermes throttle`` and ``hermes value``: parse, set and show fleet pacing from a terminal."""
import argparse
import types

import pytest

from throughput_under_test import cli as C
from throughput_under_test import store as ST


@pytest.fixture
def home(tmp_path, monkeypatch, sqlite_stores):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def test_amounts():
    assert C.parse_per_min("150k") == 150_000
    assert C.parse_per_min("1.5M") == 1_500_000
    assert C.parse_per_min("90") == 90_000  # a plain number is thousands, as in the panel
    assert C.parse_per_min("0") == 0
    for word in ("off", "None", "auto", "budget"):
        assert C.parse_per_min(word) is None
    for bad in ("-5k", "lots", "5g", ""):
        with pytest.raises(ValueError):
            C.parse_per_min(bad)


def _run(*argv):
    parser = argparse.ArgumentParser(prog="hermes throttle")
    C.setup(parser)
    return C.handler(parser.parse_args(list(argv)))


def test_set_stores_a_manual_cap_in_hermes_llm_pacing_and_status_shows_it(home, capsys):
    assert _run("set", "120k") == 0
    assert ST._fixture_llm.pacing["mode"] == "manual_cap"
    assert ST._fixture_llm.pacing["manual_tok_per_min"] == 120_000
    out = capsys.readouterr().out
    assert "token cap set to 120.0k/min" in out and "cap in force:   120.0k/min" in out
    assert "your cap:       120.0k/min" in out


def test_set_off_removes_the_cap_and_a_bad_amount_changes_nothing(home, capsys):
    _run("set", "60k")
    assert _run("set", "off") == 0
    assert ST._fixture_llm.pacing["mode"] == "auto_budget"
    before = dict(ST._fixture_llm.pacing)
    assert _run("set", "lots") == 2
    assert ST._fixture_llm.pacing == before
    assert "not a token amount" in capsys.readouterr().err


def test_plain_status_is_the_default(home, capsys):
    assert _run() == 0
    assert "cap in force:   none" in capsys.readouterr().out


def test_register_adds_the_throttle_cli_command(monkeypatch, tmp_path):
    import throughput_under_test as plugin
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_VALUE_SCORER_OFF", "1")
    commands = []
    ctx = types.SimpleNamespace(register_cli_command=lambda name, help, setup, handler: commands.append(
        (name, setup, handler)))
    monkeypatch.setattr(plugin, "_advisory_lifecycle", lambda action: None)
    plugin.register(ctx)
    assert [(n, s, h) for n, s, h in commands] == [
        ("throttle", C.setup, C.handler),
        ("value", C.setup_value, C.handler_value),
    ]
