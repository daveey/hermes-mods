"""Read canonical requests across this installation/profile, without chat membership."""
from pathlib import Path


def read(api, context):
    core = api._load('core')
    if core.home().resolve() != Path(context['home']).resolve():
        raise core.ActionError('Inventory profile does not match serving profile', 409)
    st = core.ActionStore(read_only=True)
    if not st.path.exists():
        return []
    # Derive the namespace from the trusted installation, not any stored owner.
    identity = core.server_owner('inventory-read')
    with st._read() as conn:
        sessions = [r[0] for r in conn.execute('SELECT DISTINCT session FROM requests WHERE namespace=?',
                                             (st._ns(identity),)).fetchall()]
    owners = [dict(identity, storedSessionId=sid) for sid in sessions]
    return api._load('kanban_mirror').Presentation(core, st).views(owners, include_withdrawn=True)
