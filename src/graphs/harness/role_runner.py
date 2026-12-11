"""The runner that sends each node call to the runner its role resolves to, by role and by host."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from typing import Any

from runner.antigravity_runner import prompt_fits

__all__ = ["RoleRunner", "fallback_note", "host_role_maps", "routed_providers"]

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


def routed_providers(
    role_providers: Mapping[str, str],
    host_providers: Mapping[str, Mapping[str, str]],
    host: str,
) -> dict[str, str]:
    """Pure. Every role either map names, as role -> the provider it runs on at `host`."""
    return {**role_providers, **host_providers.get(host, {})}


def fallback_note(provider: str, full_prompt: str, limit: int | None) -> dict[str, Any] | None:
    """Pure. Why a call routed to `provider` runs on the default runner instead, or None when it fits there.
    `limit` is the routed runner's prompt byte limit (None: it has none); `full_prompt` is all it would send."""
    if limit is None or prompt_fits(full_prompt, limit):
        return None
    size = len(full_prompt.encode("utf-8"))
    return {
        "from": provider,
        "reason": "prompt_over_limit",
        "prompt_bytes": size,
        "limit_bytes": limit,
    }


class _FallbackStore:
    """The default runner's store: a call row written on a thread that is running a fallback carries `fallback`."""

    def __init__(self, store: Any) -> None:
        self._store = store
        self._local = threading.local()

    @property
    def note(self) -> dict[str, Any] | None:
        return getattr(self._local, "note", None)

    @note.setter
    def note(self, value: dict[str, Any] | None) -> None:
        self._local.note = value

    def record_call(self, call: Mapping[str, object], *args: Any, **kwargs: Any) -> Any:
        note = self.note
        return self._store.record_call({**call, "fallback": note} if note else call, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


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
        store = getattr(default, "store", None)
        if store is not None and not isinstance(store, _FallbackStore):
            default.store = _FallbackStore(store)

    def run(self, *, role: str, **kwargs: Any) -> Any:
        """The call on its role's runner; on the default instead when the prompt is over the routed runner's byte
        limit, never truncated, and the default's call row then carries `fallback` saying from where and why."""
        inner = self._routed.get(role, self._default)
        note = self._fallback(inner, role, kwargs) if inner is not self._default else None
        if note is None:
            return inner.run(role=role, **kwargs)
        store = getattr(self._default, "store", None)
        stamped = isinstance(store, _FallbackStore)
        if stamped:
            store.note = note
        try:
            return self._default.run(role=role, **kwargs)
        finally:
            if stamped:
                store.note = None

    @staticmethod
    def _fallback(inner: Any, role: str, kwargs: Mapping[str, Any]) -> dict[str, Any] | None:
        limit = getattr(inner, "max_prompt_bytes", None)
        if limit is None:
            return None
        context: Sequence[str] = kwargs.get("context") or ()
        full = inner.full_prompt(role, str(kwargs.get("prompt") or ""), context)
        return fallback_note(str(getattr(inner, "provider", type(inner).__name__)), full, int(limit))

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
            wrap = name == "store" and inner is self._default and value is not None and not isinstance(value, _FallbackStore)
            setattr(inner, name, _FallbackStore(value) if wrap else value)
