"""Independent real-provider probes with populated explicit home and poisoned ambient home."""
from test_explicit_home_acquisition import (api, worlds, tripwires, ctx_for, load_module,
    ROOT, payload_for, launch_label_read)


def test_actual_populated_provider_poisoned_process_home(api, worlds, tripwires, monkeypatch, tmp_path):
    home = worlds['explicit']
    provider = load_module(ROOT / 'dashboard' / 'producer_provider.py', '_review_real_provider')
    with launch_label_read(tripwires):
        produced = provider.open_provider({'home_context': ctx_for(home)})
    sentinel = tmp_path / 'unreadable-process-home'
    sentinel.write_text('not a directory')
    for name in ('HERMES_HOME', 'HERMES_KANBAN_HOME', 'HERMES_HUB_STATE'):
        monkeypatch.setenv(name, str(sentinel))
    try:
        import pytest
        with pytest.raises(api._home_context_mod().UnsupportedHomeAdapter) as refused:
            produced.readers.user_step_requests('chat', ['chat'])
        assert refused.value.scope == 'user_steps'
        wire = produced(payload_for(['chat']))
        assert tripwires == []
        text = wire.decode() if isinstance(wire, bytes) else str(wire)
        assert 'EXPLICIT-DATA' in text
    finally:
        produced.close()
