"""The runner that sends each node call to the runner its role resolves to, by role and by host."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["RoleRunner", "host_role_maps", "resolve_provider", "routed_providers"]

ROLE_PROVIDERS = "role_providers"
HOST_PROVIDERS = "host_providers"


def _names(block: object) -> bool:
    return isinstance(block, Mapping) and all(isinstance(v, str) and v for v in block.values())


def host_role_maps(profile: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, str]]] | str:
    """Pure. The profile's `role_providers` (role -> provider) and `host_providers` (host -> role -> provider).
    An absent key is an empty map; a malformed one is the message."""
    roles, hosts = profile.get(ROLE_PROVIDERS), profile.get(HOST_PROVIDERS)
    if roles is not None and not _names(roles):
        return f"provider profile '{ROLE_PROVIDERS}' must map a role to a provider profile file"
    if hosts is not None and not (isinstance(hosts, Mapping) and all(_names(v) for v in hosts.values())):
        return f"provider profile '{HOST_PROVIDERS}' must map a host name to a map of role to provider profile file"
    return (
        {str(k): str(v) for k, v in (roles or {}).items()},
        {str(h): {str(k): str(v) for k, v in m.items()} for h, m in (hosts or {}).items()},
    )


def resolve_provider(
    role: str,
    host: str,
    role_providers: Mapping[str, str],
    host_providers: Mapping[str, Mapping[str, str]],
) -> str | None:
    """Pure. The provider `role` runs on at `host`: the host's own map first, then `role_providers`, else None
    (the default runner). A host is matched by its exact name."""
    return host_providers.get(host, {}).get(role) or role_providers.get(role)


def routed_providers(
    role_providers: Mapping[str, str],
    host_providers: Mapping[str, Mapping[str, str]],
    host: str,
) -> dict[str, str]:
    """Pure. Every role either map names, as role -> the provider it runs on at `host`."""
    roles = [*role_providers, *host_providers.get(host, {})]
    return {role: resolve_provider(role, host, role_providers, host_providers) or "" for role in dict.fromkeys(roles)}


class RoleRunner:
    """One run's runner when the profile routes roles: a routed role runs on its provider's runner, any other on `default`.

    The harness configures its runner after build_runner returns, by `hasattr` then assignment, so a public name reads
    from the first runner that has it (`default` first) and an assignment reaches every runner that has it. `calls` is
    every runner's calls, so a run's cost and evidence count the routed roles too.
    """

    def __init__(self, default: Any, routed: Mapping[str, Any]) -> None:
        object.__setattr__(self, "_default", default)
        object.__setattr__(self, "_routed", dict(routed))
        object.__setattr__(self, "_all", [default, *{id(r): r for r in routed.values() if r is not default}.values()])

    def run(self, *, role: str, **kwargs: Any) -> Any:
        return self._routed.get(role, self._default).run(role=role, **kwargs)

    @property
    def calls(self) -> list[dict[str, Any]]:
        return [call for inner in self._all for call in (getattr(inner, "calls", None) or [])]

    def __getattr__(self, name: str) -> Any:
        if not name.startswith("_"):
            for inner in self._all:
                if hasattr(inner, name):
                    return getattr(inner, name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        holders = [inner for inner in self._all if hasattr(inner, name)] or [self._default]
        for inner in holders:
            setattr(inner, name, value)
