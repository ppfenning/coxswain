"""The provider proxy's accounts file: which credential each provider's requests go out with.

The file is JSON, because the proxy host needs nothing beyond the standard library to read it:

    {"accounts": [{"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "<secret>"},
                  {"id": "claude-b", "provider": "claude", "kind": "oauth", "access_token": "<secret>"}]}

It holds secrets, so a file whose mode grants anything to group or other is refused, naming the path and the mode.
"""

from __future__ import annotations

import json
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# The one secret field each account kind must carry.
SECRET_FIELD: Mapping[str, str] = {"api_key": "api_key", "oauth": "access_token"}


@dataclass(frozen=True)
class Account:
    id: str
    provider: str
    kind: str
    secret: str


def check_mode(path: str, mode: int) -> str | None:
    """Why a file of this mode may not hold secrets, naming the path and the mode; None when only the owner has access."""
    permissions = stat.S_IMODE(mode)
    if permissions & 0o077:
        return f"accounts file {path} has mode {permissions:04o}: it grants access beyond its owner; run chmod 600 {path}"
    return None


def _account(entry: object, position: int) -> Account | str:
    if not isinstance(entry, dict):
        return f"account {position} is not an object"
    kind = entry.get("kind")
    field = SECRET_FIELD.get(kind) if isinstance(kind, str) else None
    if field is None:
        return f"account {position} has kind {kind!r}: expected one of {', '.join(SECRET_FIELD)}"
    values = {name: entry.get(name) for name in ("id", "provider", field)}
    missing = [name for name, value in values.items() if not isinstance(value, str) or not value]
    if missing:
        return f"account {position} is missing {', '.join(missing)}"
    return Account(id=str(values["id"]), provider=str(values["provider"]), kind=str(kind), secret=str(values[field]))


def parse_accounts(text: str) -> tuple[tuple[Account, ...], str | None]:
    """(accounts, problem). A problem leaves the accounts empty; a secret never appears in it."""
    try:
        document = json.loads(text)
    except ValueError as exc:
        return (), f"not JSON: {exc}"
    entries = document.get("accounts") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        return (), 'expected an object with an "accounts" list'
    parsed = [_account(entry, position) for position, entry in enumerate(entries, start=1)]
    problems = [item for item in parsed if isinstance(item, str)]
    if problems:
        return (), problems[0]
    return tuple(item for item in parsed if isinstance(item, Account)), None


def accounts_for(accounts: tuple[Account, ...], provider: str) -> tuple[Account, ...]:
    return tuple(account for account in accounts if account.provider == provider)


def load_accounts(path: Path) -> tuple[tuple[Account, ...], str | None]:
    """Edge. (accounts, problem) for the file at `path`: unreadable, too open, or malformed is a problem."""
    try:
        mode = path.stat().st_mode
    except OSError as exc:
        return (), f"cannot read accounts file {path}: {exc.strerror or exc}"
    too_open = check_mode(str(path), mode)
    if too_open:
        return (), too_open
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return (), f"cannot read accounts file {path}: {exc.strerror or exc}"
    accounts, problem = parse_accounts(text)
    return accounts, f"accounts file {path}: {problem}" if problem else None
