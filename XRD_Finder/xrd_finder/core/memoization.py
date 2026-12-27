"""Optional caller-scoped memoization for numerical functions."""
from contextvars import ContextVar
from functools import lru_cache, wraps


# Worker threads may share immutable numerical memo entries, never the active
# workflow, SQLite connection or mutable state of the owner.
memo_store = ContextVar("scientific_memos", default=None)


def memoized(*, maxsize):
    """Reuse immutable values only when the caller provides a memo store."""
    def decorate(function):
        @wraps(function)
        def cached(*args, **kwargs):
            bank = memo_store.get()
            if bank is None:
                return function(*args, **kwargs)
            memo = bank.get(function)
            if memo is None:
                memo = bank.setdefault(function, lru_cache(maxsize=maxsize)(function))
            return memo(*args, **kwargs)
        return cached
    return decorate
