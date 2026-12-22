"""Search and lookup over directory users, as `GET /api/users` returns them."""

from collections.abc import Mapping, Sequence


def search_users(users: Sequence[Mapping], query: str, limit: int) -> list[Mapping]:
    """The first `limit` users, in input order, whose name, an email or an address contains
    `query`, ignoring case."""
    if not query.strip():
        raise ValueError("query must not be empty")
    if limit < 1:
        raise ValueError("limit must be at least 1")
    needle = query.strip().casefold()
    return [user for user in users if _mentions(user, needle)][:limit]


def find_by_email(users: Sequence[Mapping], email: str) -> Mapping | None:
    """The first user holding `email` (trimmed, ignoring case), or None."""
    wanted = email.strip().casefold()
    if not wanted:
        return None
    return next((user for user in users if wanted in _folded(user, "emails")), None)


def _mentions(user: Mapping, needle: str) -> bool:
    texts = [(user.get("name") or "").casefold(), *_folded(user, "emails")]
    return any(needle in text for text in texts + _folded(user, "addresses"))


def _folded(user: Mapping, field: str) -> list[str]:
    """The user's values in a list field, case-folded; a missing list or value is skipped."""
    return [value.casefold() for value in user.get(field) or [] if value]
