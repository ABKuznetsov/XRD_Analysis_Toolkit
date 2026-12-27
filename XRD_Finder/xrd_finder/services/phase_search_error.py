"""Local query failures shared by the reader and scoring workers."""
import sqlite3


class LocalPhaseSearchError(sqlite3.OperationalError, RuntimeError):
    """The local query failed; an empty result must not imply completeness."""

    def __init__(self, error: sqlite3.OperationalError) -> None:
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if code == sqlite3.SQLITE_INTERRUPT:
            detail = "timed out"
        elif code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            detail = "failed because the database is locked"
        else:
            detail = f"failed: {error}"
        super().__init__(
            f"Local phase search {detail}. Results are incomplete. "
            "Refine the search or try again."
        )
