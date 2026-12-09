"""Legacy retained SQLite observers are retired; CP lifecycle snapshots own observation."""


class TrackedObserver:
    def __init__(self, *args, **kwargs):
        raise RuntimeError('Local retained board observers retired; use Aurora CP')
