"""Per-host proxy tokens. The tokens file keeps each host's name and the SHA-256 of its token, never the token.

A token is 32 random bytes in hex. It is a high-entropy secret rather than a password, so a plain hash is the right
store; the compare is constant time and visits every entry, so a match's position does not leak.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TokenEntry:
    host: str
    digest: str


def new_token() -> str:
    """Edge: a fresh random token, 32 bytes as 64 hex characters."""
    return secrets.token_hex(32)


def digest_of(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue(entries: tuple[TokenEntry, ...], host: str, token: str) -> tuple[TokenEntry, ...]:
    """`entries` with `host` holding the digest of `token`; a host enrolled twice keeps only its newest token."""
    return (*(entry for entry in entries if entry.host != host), TokenEntry(host=host, digest=digest_of(token)))


def revoke(entries: tuple[TokenEntry, ...], host: str) -> tuple[TokenEntry, ...]:
    return tuple(entry for entry in entries if entry.host != host)


def is_enrolled(entries: tuple[TokenEntry, ...], host: str) -> bool:
    return any(entry.host == host for entry in entries)


def verify(entries: tuple[TokenEntry, ...], presented: str) -> str | None:
    """The host `presented` belongs to; None for an unknown or revoked token."""
    digest = digest_of(presented)
    hosts = [entry.host for entry in entries if hmac.compare_digest(entry.digest, digest)]
    return hosts[0] if hosts else None


def render_tokens(entries: tuple[TokenEntry, ...]) -> str:
    return json.dumps({"tokens": [{"host": entry.host, "sha256": entry.digest} for entry in entries]}, indent=2) + "\n"


def parse_tokens(text: str) -> tuple[TokenEntry, ...] | None:
    """The entries in `text`; None when it is not a tokens file. Empty text is a file with no tokens yet."""
    if not text.strip():
        return ()
    try:
        document = json.loads(text)
    except ValueError:
        return None
    rows = document.get("tokens") if isinstance(document, dict) else None
    if not isinstance(rows, list):
        return None
    pairs = [(row.get("host"), row.get("sha256")) if isinstance(row, dict) else (None, None) for row in rows]
    if not all(isinstance(host, str) and isinstance(digest, str) for host, digest in pairs):
        return None
    return tuple(TokenEntry(host=str(host), digest=str(digest)) for host, digest in pairs)


def load_tokens(path: Path) -> tuple[TokenEntry, ...] | None:
    """Edge. The entries in the file at `path`; none when it does not exist yet; None when it cannot be read as one."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    return parse_tokens(text)


def save_tokens(path: Path, entries: tuple[TokenEntry, ...]) -> None:
    """Edge. Write the file at mode 0600 from its first byte, then rename it over `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, scratch = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(render_tokens(entries))
        os.replace(scratch, path)
    except BaseException:
        Path(scratch).unlink(missing_ok=True)
        raise
