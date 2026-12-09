"""`cox proxy`: serve the provider proxy, enroll a host and revoke it."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent_tools import proxy_accounts, proxy_server, proxy_tokens
from agent_tools.proxy_tokens import TokenEntry


def _read_tokens(raw: str) -> tuple[Path, tuple[TokenEntry, ...] | None]:
    """The expanded tokens path and its entries; None, after saying so on stderr, when it is not a tokens file."""
    path = Path(raw).expanduser()
    entries = proxy_tokens.load_tokens(path)
    if entries is None:
        print(f"proxy: tokens file {path} is not a tokens file", file=sys.stderr)
    return path, entries


def _proxy_serve(a: argparse.Namespace) -> int:
    """Edge. Serve until interrupted; 2 when the accounts or tokens file is unusable."""
    accounts, problem = proxy_accounts.load_accounts(Path(a.accounts).expanduser())
    if problem or not accounts:
        print(f"proxy: {problem or f'accounts file {a.accounts} has no accounts'}", file=sys.stderr)
        return 2
    tokens_path, entries = _read_tokens(a.tokens)
    if entries is None:
        return 2
    server = proxy_server.ProxyServer((a.host, a.port), accounts, tokens_path, a.upstream)
    print(f"proxy: listening on http://{a.host}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _proxy_enroll(a: argparse.Namespace) -> int:
    """Edge. Issue `a.host` a token and print it: the file keeps only its hash, so this is the one time it is shown."""
    path, entries = _read_tokens(a.tokens)
    if entries is None:
        return 2
    token = proxy_tokens.new_token()
    proxy_tokens.save_tokens(path, proxy_tokens.issue(entries, a.name, token))
    print(token)
    print(f"proxy: enrolled {a.name}; the token is shown once and is not stored", file=sys.stderr)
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
