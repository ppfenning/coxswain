"""`cox proxy`: serve the provider proxy, enroll a host and revoke it."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

from agent_tools import proxy_accounts, proxy_hosts, proxy_server, proxy_tokens, run_store
from agent_tools.cli_runs import _leader_runs_dir_or_refuse
from agent_tools.proxy_tokens import TokenEntry


def _runs_dir_of(a: argparse.Namespace) -> Path | int:
    """Edge. The runs directory the routing profile names, whose store lists the lane hosts; 2 when the profile gives none."""
    _, runs_dir, refusal = _leader_runs_dir_or_refuse(a)
    if runs_dir is None:
        return refusal or 2
    return runs_dir


def _read_tokens(raw: str) -> tuple[Path, tuple[TokenEntry, ...] | None]:
    """The expanded tokens path and its entries; None, after saying so on stderr, when it is not a tokens file."""
    path = Path(raw).expanduser()
    entries = proxy_tokens.load_tokens(path)
    if entries is None:
        print(f"proxy: tokens file {path} is not a tokens file", file=sys.stderr)
    return path, entries


def _usage_recorder(runs_dir: Path) -> Callable[[dict[str, str | int | float]], str | None]:
    """Edge. Writes a metered row to the store `runs_dir` names; the problem when the store refuses it, else None."""
    url = run_store.store_url_for(runs_dir)

    def record(row: dict[str, str | int | float]) -> str | None:
        api = run_store.harness_store_api()
        done = api.record_proxy_usage(url, row, str(row["used_at"]))
        if isinstance(done, api.Failed):
            return done.detail
        return done.reason if isinstance(done, api.NotAvailable) else None

    return record


def _spend_reader(runs_dir: Path) -> Callable[[str, str], float | None]:
    """Edge. The USD the store's meter holds for an account from a time on; None when the store cannot say."""
    url = run_store.store_url_for(runs_dir)

    def read(account_id: str, since: str) -> float | None:
        api = run_store.harness_store_api()
        spent = api.proxy_spend(url, account_id, since)
        return None if isinstance(spent, (api.Failed, api.NotAvailable)) else spent

    return read


def _proxy_serve(a: argparse.Namespace) -> int:
    """Edge. Serve until interrupted; 2 when the accounts or tokens file is unusable."""
    accounts, problem = proxy_accounts.load_accounts(Path(a.accounts).expanduser())
    if problem or not accounts:
        print(f"proxy: {problem or f'accounts file {a.accounts} has no accounts'}", file=sys.stderr)
        return 2
    tokens_path, entries = _read_tokens(a.tokens)
    if entries is None:
        return 2
    runs_dir = _runs_dir_of(a)
    if isinstance(runs_dir, int):
        return runs_dir
    server = proxy_server.ProxyServer(
        (a.host, a.port), proxy_accounts.AccountBook(Path(a.accounts).expanduser(), accounts), tokens_path, a.upstream,
        lambda: run_store.hosts(runs_dir), a.token_url, _usage_recorder(runs_dir),
        _spend_reader(runs_dir),
    )
    print(f"proxy: listening on http://{a.host}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _proxy_enroll(a: argparse.Namespace) -> int:
    """Edge. Issue `a.name` a token and print it: the file keeps only its hash, so this is the one time it is shown.

    Refused, with no token issued, when the store does not list the host or `--host-store` is not the proxy's store.
    """
    path, entries = _read_tokens(a.tokens)
    if entries is None:
        return 2
    runs_dir = _runs_dir_of(a)
    if isinstance(runs_dir, int):
        return runs_dir
    reason = (
        None if proxy_hosts.is_listed_host(a.name, run_store.hosts(runs_dir)) else "not a listed lane host"
    ) or proxy_hosts.store_mismatch(run_store.store_url_for(runs_dir), a.host_store)
    if reason:
        print(f"proxy: refused {a.name}: {reason}", file=sys.stderr)
        return 1
    token = proxy_tokens.new_token()
    proxy_tokens.save_tokens(path, proxy_tokens.issue(entries, a.name, token))
    print(token)
    print(f"proxy: enrolled {a.name}; the token is shown once and is not stored", file=sys.stderr)
    return 0


def _proxy_probe(a: argparse.Namespace) -> int:
    """Edge. Print this host's proxy record as one JSON object, as its beat would store it; 0 whatever it says.

    The chair runs this on a lane host to read the proxy now and not as the last beat saw it."""
    from agent_tools import cli_host

    print(json.dumps(cli_host._proxy_record(os.environ) or {"configured": False}, sort_keys=True))
    return 0


def _proxy_revoke(a: argparse.Namespace) -> int:
    """Edge. Remove `a.name`'s token; 1 when that host holds none."""
    path, entries = _read_tokens(a.tokens)
    if entries is None:
        return 2
    if not proxy_tokens.is_enrolled(entries, a.name):
        print(f"proxy: {a.name} is not enrolled", file=sys.stderr)
        return 1
    proxy_tokens.save_tokens(path, proxy_tokens.revoke(entries, a.name))
    print(f"proxy: revoked {a.name}")
    return 0
