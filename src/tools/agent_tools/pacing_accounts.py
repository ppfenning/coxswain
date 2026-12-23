"""Pure naming of the provider account a lane host spends. An account key is `provider:label`, never a secret."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_tools.lane_hosts import LaneHost
    from agent_tools.pacing import AccountVerdict

__all__ = [
    "DEFAULT_ACCOUNT", "AccountRefusal", "accounts_by_host", "host_account", "own_account", "parse_account_key",
    "standing_lines",
]

DEFAULT_ACCOUNT = "claude:default"

_KEY = re.compile(r"[a-z0-9_-]+:[a-z0-9_-]+")


@dataclass(frozen=True)
class AccountRefusal:
    reason: str


def parse_account_key(text: object) -> str | AccountRefusal:
    """The key itself when it is a provider, a colon and a label of lowercase letters, digits, dash or underscore."""
    if not isinstance(text, str):
        return AccountRefusal("account must be text like claude:work")
    if _KEY.fullmatch(text):
        return text
    return AccountRefusal(
        f"account {text!r} must be provider:label in lowercase letters, digits, dash or underscore; no secret belongs in a label"
    )


def own_account(raw: object) -> str:
    """The key a machine's own lanes spend, from its profile's raw `account`: the parsed key, else `claude:default`.
    The worker reads its own profile with this. The chair reads the local machine through `host_account`, which falls
    back to the same default; a remote host the chair's profile does not name stays None, because the chair cannot see
    that host's own profile."""
    key = parse_account_key(raw)
    return key if isinstance(key, str) else DEFAULT_ACCOUNT


def standing_lines(verdicts: Mapping[str, AccountVerdict]) -> list[str]:
    """One line per account, sorted by key: its figure and its stop in the account's own unit, and whether it is stopped."""
    return [
        f"account {key}: figure {'unmeasured' if v.figure is None else f'{v.figure.used:g}'}, "
        f"stop {v.stop.stop:g} {v.stop.unit}, {'STOPPED' if v.stopped else 'open'}"
        for key, v in sorted(verdicts.items())
    ]


def host_account(host_name: str, profile_hosts: Sequence[LaneHost], local_name: str, local_account: str | None) -> str | None:
    """The key `host_name` spends: the local machine's own account, else the same-named profile host's. The local
    machine falls back to the default; a remote host the profile does not name is None, never a guessed default.
    `local_account` must already have passed `parse_account_key`; the edge refuses a malformed one."""
    named = next((h.account for h in profile_hosts if h.name == host_name), None)
    if host_name != local_name:
        return named
    return local_account or named or DEFAULT_ACCOUNT


def accounts_by_host(
    host_names: Sequence[str], profile_hosts: Sequence[LaneHost], local_name: str, local_account: str | None
) -> dict[str, str | None]:
    """`{host name: host_account}` for each name, in order."""
    return {name: host_account(name, profile_hosts, local_name, local_account) for name in host_names}
