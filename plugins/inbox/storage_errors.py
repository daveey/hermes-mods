"""Backend-neutral database errors and mapping-row marker; no local database driver."""
class Error(RuntimeError):
    pass

class DatabaseError(Error):
    pass

class OperationalError(DatabaseError):
    pass

class IntegrityError(DatabaseError):
    pass

class ProgrammingError(DatabaseError):
    pass

# DB-API adapters use this marker to request their own mapping row implementation.
Row = object()
