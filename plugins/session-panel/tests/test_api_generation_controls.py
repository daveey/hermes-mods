"""Cheap token-seam positives complement real mounted-generation reload tests."""
import pytest
import test_api_generation_reload as helpers
reloads=helpers.reloads


def test_unmounted_reader_does_not_claim_the_serving_token(reloads,monkeypatch):
    api,loader=reloads
    assert api._API_CLAIMED is False
    monkeypatch.setattr(loader,'api_token',object(),raising=False)
    assert api._api_current() is True
    api._require_current_api()


@pytest.mark.parametrize('current',[True,False])
def test_claimed_api_requires_its_exact_token(reloads,monkeypatch,current):
    api,loader=reloads
    monkeypatch.setattr(api,'_API_CLAIMED',True)
    monkeypatch.setattr(loader,'api_token',api._API_TOKEN if current else object(),raising=False)
    assert api._api_current() is current
    if current:
        api._require_current_api()
    else:
        with pytest.raises(RuntimeError,match='superseded'):
            api._require_current_api()


@pytest.mark.parametrize('current',[True,False])
def test_only_current_emit_transforms_and_broadcasts(reloads,monkeypatch,current):
    from hermes_cli import plugin_events
    api,loader=reloads
    monkeypatch.setattr(api,'_API_CLAIMED',True)
    monkeypatch.setattr(loader,'api_token',api._API_TOKEN if current else object(),raising=False)
    calls=[]
    monkeypatch.setattr(api,'push_payload',lambda payload:calls.append(('transform',payload)) or {'wire':'frozen'})
    monkeypatch.setattr(plugin_events,'broadcast_plugin_event',lambda *args:calls.append(('broadcast',args)))
    api._emit({'session':'example'})
    assert calls==([('transform',{'session':'example'}),('broadcast',('session-panel','changed',{'wire':'frozen'}))] if current else [])
