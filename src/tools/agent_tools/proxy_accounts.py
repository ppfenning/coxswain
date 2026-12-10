"""The provider proxy's accounts file: which credential each provider's requests go out with.

The file is JSON, because the proxy host needs nothing beyond the standard library to read it:

    {"accounts": [{"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "<secret>"},
                  {"id": "claude-b", "provider": "claude", "kind": "oauth", "access_token": "<secret>"}]}

It holds secrets, so a file whose mode grants anything to group or other is refused, naming the path and the mode.
An oauth entry may also carry `refresh_token`, `expires_at` (epoch seconds), `token_url` and `client_id`; the proxy
refreshes a login from them and rewrites the file (see proxy_refresh.py).
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from agent_tools import proxy_refresh

# The one secret field each account kind must carry.
SECRET_FIELD: Mapping[str, str] = {"api_key": "api_key", "oauth": "access_token"}

_REFRESH_TIMEOUT_S = 15.0


@dataclass(frozen=True)
class Account:
    id: str
    provider: str
    kind: str
    secret: str
    expires_at: float | None = None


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
    expires = entry.get("expires_at")
    expires_at = float(expires) if isinstance(expires, (int, float)) and not isinstance(expires, bool) else None
    return Account(
        id=str(values["id"]), provider=str(values["provider"]), kind=str(kind), secret=str(values[field]), expires_at=expires_at,
    )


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


def find_entry(document: object, account_id: str) -> dict[str, object] | None:
    """The raw entry whose id is `account_id` in a parsed accounts document."""
    entries = document.get("accounts") if isinstance(document, dict) else None
    found = [e for e in entries if isinstance(e, dict) and e.get("id") == account_id] if isinstance(entries, list) else []
    return found[0] if found else None


def replace_entry(document: Mapping[str, object], new_entry: Mapping[str, object]) -> dict[str, object]:
    """A new document with the entry of the same id as `new_entry` swapped for it; `document` is not changed."""
    entries = document.get("accounts")
    items = entries if isinstance(entries, list) else []
    swapped = [dict(new_entry) if isinstance(e, dict) and e.get("id") == new_entry.get("id") else e for e in items]
    return {**document, "accounts": swapped}


def write_accounts_atomic(path: Path, document: Mapping[str, object]) -> None:
    """Edge. Write a 0600 temp file beside `path`, then rename it over `path`: a crash leaves the old file whole."""
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(document, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temp)
        raise


class AccountBook:
    """The accounts the proxy holds now, and which oauth logins failed to refresh (kept in memory only)."""

    def __init__(self, path: Path, accounts: tuple[Account, ...]) -> None:
        self.path = path
        self.lock = threading.Lock()  # one refresh at a time, so a second request for the account finds it fresh
        self._accounts = accounts
        self._invalid: dict[str, str] = {}

    def accounts(self) -> tuple[Account, ...]:
        return self._accounts

    def current(self, account_id: str) -> Account | None:
        return next((a for a in self._accounts if a.id == account_id), None)

    def invalid_reason(self, account_id: str) -> str | None:
        return self._invalid.get(account_id)

    def mark_invalid(self, account_id: str, reason: str) -> None:
        self._invalid = {**self._invalid, account_id: reason}

    def replace(self, account: Account) -> None:
        self._accounts = tuple(account if a.id == account.id else a for a in self._accounts)


def _refresh_and_save(path: Path, account: Account, now: float, token_url_flag: str | None) -> Account | str:
    """Edge. Post the refresh for `account`, rewrite the file with the answer, and return the new account or the reason."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"cannot re-read accounts file {path}: {type(exc).__name__}"
    entry = find_entry(document, account.id)
    token = entry.get("refresh_token") if entry else None
    if entry is None or not isinstance(token, str) or not token:
        return f"account {account.id} has no refresh_token in {path}"
    client = entry.get("client_id")
    url_of_entry = entry.get("token_url")
    url = proxy_refresh.token_url(
        url_of_entry if isinstance(url_of_entry, str) else None, token_url_flag, account.provider,
    )
    if url is None:
        return f"no token endpoint is known for provider {account.provider!r}; set token_url on the account"
    body, content_type = proxy_refresh.encode_body(
        account.provider, proxy_refresh.refresh_body(token, client if isinstance(client, str) else None),
    )
    answer = proxy_refresh.post_refresh(url, body, content_type, _REFRESH_TIMEOUT_S)
    if isinstance(answer, str):
        return answer
    merged = proxy_refresh.merge_refresh(entry, answer, now)
    if isinstance(merged, str):
        return merged
    refreshed = _account(merged, 0)
    if isinstance(refreshed, str):
        return refreshed
    try:
        write_accounts_atomic(path, replace_entry(document, merged))
    except OSError as exc:
        return f"cannot save the refreshed login to {path}: {exc.strerror or type(exc).__name__}"
    return refreshed


def credential_for_request(
    book: AccountBook, account: Account, token_url_flag: str | None = None, now: float | None = None,
) -> Account | str:
    """Edge. The account to send a request with: refreshed first when it is an oauth login under 120 seconds from expiry.

    The reason, not an account, when the login is invalid or its refresh fails; no other account stands in.
    Concurrent requests for one account refresh once: the second waits on the lock, then finds the new expiry.
    """
    if account.kind != "oauth":
        return account
    failed = book.invalid_reason(account.id)
    if failed:
        return failed
    moment = time.time() if now is None else now
    if not proxy_refresh.refresh_due(account.expires_at, moment):
        return account
    with book.lock:
        failed = book.invalid_reason(account.id)
        current = book.current(account.id) or account
        if failed:
            return failed
        if not proxy_refresh.refresh_due(current.expires_at, moment):
            return current
        outcome = _refresh_and_save(book.path, current, moment, token_url_flag)
        if isinstance(outcome, str):
            reason = f"login for account {account.id} is invalid: {outcome}"
            book.mark_invalid(account.id, reason)
            return reason
        book.replace(outcome)
        return outcome
