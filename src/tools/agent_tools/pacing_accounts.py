"""Pure naming of the provider account a lane host spends. An account key is `provider:label`, never a secret."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_tools.lane_hosts import LaneHost

__all__ = ["DEFAULT_ACCOUNT", "AccountRefusal", "accounts_by_host", "host_account", "parse_account_key"]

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
