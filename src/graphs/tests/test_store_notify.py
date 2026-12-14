"""Focused regression tests for `harness.store_notify`."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness import store_notify
from harness.store_dialect import POSTGRES


def test_listen_closes_connection_when_listen_statement_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """BUG-116: `store_notify.listen` must close `conn` if `LISTEN` fails instead of leaking it."""
    closed: list[bool] = []

    class _BadRaw:
        notifies = staticmethod(lambda **_kw: iter(()))

        def execute(self, _sql: str) -> None:
            raise RuntimeError("LISTEN failed")

    fake_conn = SimpleNamespace(dialect=POSTGRES, raw=_BadRaw(), close=lambda: closed.append(True))
    monkeypatch.setattr(store_notify, "connect", lambda _url: fake_conn)

    with pytest.raises(RuntimeError, match="LISTEN failed"):
        store_notify.listen("postgresql://user:pass@localhost/db")
    assert closed == [True]
