"""Historical custody readers are retired, not a hidden local SQL fallback."""
from unittest.mock import Mock
import pytest
from throughput_under_test import value_generation as codec, preserve_value_source as preserve

@pytest.mark.parametrize('operation', ['inventory', 'reconstruct', 'capture', 'preserve'])
def test_retired_generation_entrypoints_do_not_touch_files_or_cp(tmp_path, monkeypatch, operation):
    source = tmp_path / 'value.sqlite'
    source.write_bytes(b'immutable retained generation')
    request = Mock(side_effect=AssertionError('must not contact CP'))
    monkeypatch.setattr(preserve, 'call', request)
    with pytest.raises(RuntimeError, match='retired'):
        if operation == 'inventory': codec.inventory(tmp_path)
        elif operation == 'reconstruct': codec.reconstruct({}, {})
        elif operation == 'capture': codec.capture(source, host='host', home=str(tmp_path), source_id='source')
        else: preserve.preserve(source, identity_home=tmp_path, source_id='source', host='host',
                                url='http://example.invalid', token='fixture', expected_sha256='unused', commit=True)
    assert source.read_bytes() == b'immutable retained generation'
    request.assert_not_called()
