"""Workflow completion provides no artifact acceptance evidence."""
from test_closeout import core


def test_legacy_closeout_never_infers_artifact_acceptance():
    prompt = core.closeout_prompt({'batch': ['t_one']}, {'t_one': {'status': 'done', 'summary': 'Looks delivered'}})
    assert 'artifact acceptance: unspecified' in prompt
