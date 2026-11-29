"""Immutable explicit-home inputs for the canonical panel reconciliation writer.

Local reconciliation uses the existing Mirror state machine. Enabled remote
acquisition uses captured installation sources with authenticated home-local
membership, owner hydration and receipt observation. Missing or disabled
acquisition cannot borrow the process courier or certify source departure.
"""
from pathlib import Path
import json
import re
import uuid


def _config(home):
    path = home / 'config.yaml'
    try:
        text = path.read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        from ruamel.yaml import YAML
        value = YAML(typ='safe').load(text)
    if not isinstance(value, dict):
        raise ValueError('Explicit configuration must be a mapping')
    return value


class RemoteUnavailable:
    """No ambient reads and no disappearance authority from disabled acquisition."""
    def __init__(self, mirror, sync):
        self.mirror = mirror
        self.sync = sync

    def membership_capture(self, owner):
        return None  # no successful-work memo may stand in for missing acquisition

    def input_stamp(self, path):
        return None

    def gateway(self):
        value = self.sync.get('gateway')
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', value):
            raise OSError('Explicit courier gateway unavailable')
        return value

    def reconcile(self, owner):
        if self.sync.get('enabled', False):
            raise OSError('Explicit remote reconciliation acquisition unavailable')
        # Disabling a source does not authorize withdrawal of its old asks.
        mirror = self.mirror
        with mirror.store._read() as c:
            held = c.execute(
                "SELECT 1 FROM kanban_projections WHERE namespace=? "
                "AND json_type(snapshot,'$.remote')='object' LIMIT 1",
                (mirror.store._ns(owner),)).fetchone()
        if held:
            raise OSError('Explicit remote source disabled with retained bindings')
        return True


def create(core, mirror_module, home, store, *, install_id, profile, memo_scope=None,
           remote_sources=None):
    home = Path(home).resolve()
    cfg = _config(home)
    kanban = cfg.get('kanban', {})
    if not isinstance(kanban, dict):
        raise ValueError('Explicit kanban configuration must be a mapping')
    sync = kanban.get('sync', {})
    if not isinstance(sync, dict):
        raise ValueError('Explicit sync configuration must be a mapping')
    if 'enabled' in sync and not isinstance(sync['enabled'], bool):
        raise ValueError('Explicit sync enabled must be boolean')
    from hermes_cli.kanban_release import default_runs
    # No reuse without a caller-supplied incarnation. It is deliberately absent
    # from canonical owner/request IDs: changing cache custody is not a new ask.
    scope = (str(home), install_id, profile,
             memo_scope if memo_scope is not None else uuid.uuid4().hex)
    def remote_factory(mirror):
        if not sync.get('enabled', False) or remote_sources is None:
            return RemoteUnavailable(mirror, dict(sync))
        remote_module = mirror_module._remote_module()
        module = remote_module.load_file(Path(__file__).with_name('bound_remote.py'))
        sources = module.Sources(core, remote_module, home, cfg, remote_sources, profile)
        return remote_module.Remote(mirror, cards=sources.cards, courier=sources,
                                    gateway=sources.gateway)

    return mirror_module.Mirror(
        core, store, boards=core.kanban_boards(root=home),
        state_path=home / 'state.db', memo_scope=scope,
        remote_factory=remote_factory,
        release_runs=default_runs(cfg=cfg))
