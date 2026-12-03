"""Set up live-format SQLite stores through the current persistence contracts."""
from persistence import SessionId
from persistence.conversation.lineage import CompressionChild
from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession
from persistence_assembly import open_persistence, profile_scope


def create_store(home, session_ids=(), *, compressed=False):
    with open_persistence(profile_scope(home=home)) as store:
        for session_id in session_ids:
            store.sessions.create(NewSession(SessionId(session_id), source="cli"))
        if compressed:
            root = SessionId("root")
            holder = "closeout-fixture"
            store.sessions.create(NewSession(root, source="cli"))
            assert store.coordination.try_acquire_compression_lock(session_id=root, holder=holder)
            try:
                store.lineage.publish_compression_child(
                    root, CompressionChild(SessionId("tip"), source="cli"),
                    (NewMessage("system", "Earlier conversation", timestamp=1.0),),
                    compression_lock_holder=holder,
                )
            finally:
                store.coordination.release_compression_lock(session_id=root, holder=holder)
