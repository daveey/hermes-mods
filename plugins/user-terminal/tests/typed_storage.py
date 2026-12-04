"""Real typed repository reads, projected through core's canonical gateway row codec."""

def list_session_admissions(store, *, session_id, pending_only=True):
    from gateway.session_authority import admission_row
    return [admission_row(row) for row in store.admissions.list(
        session_id=session_id, pending_only=pending_only)]
