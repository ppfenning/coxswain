"""`cox proxy enroll` and `serve` gate on the store's lane host list, run as the installed commands.

Enroll refuses a host the store does not list, and one whose store is not the proxy's, and issues no token. A running
proxy answers 403 for an enrolled host once the store no longer lists it and its 30-second host cache has lapsed.
"""

from __future__ import annotations

import time

from smoke.test_proxy_forward import (
    BODY,
    CHUNKS,
    _accounts_file,
    _cox,
    _enroll,
    _fake_upstream,
    _post,
    _serving,
    listed_env,
)

CACHE_LAPSE_S = 32


def _store(sandbox, *args: str):
    done = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", *args)
    assert done.returncode == 0, done.stdout + done.stderr
    return done


def _enroll_with(sandbox, env, tokens, name: str, *extra: str):
    return _cox(sandbox.install, env, "proxy", "enroll", name, "--tokens", str(tokens), *extra)


def test_enroll_of_an_unlisted_host_or_one_on_another_store_issues_no_token(sandbox, tmp_path):
    env, tokens = listed_env(sandbox), tmp_path / "tokens.json"
    unlisted = _enroll_with(sandbox, env, tokens, "host-b", "--host-store", sandbox.store_url)
    assert unlisted.returncode != 0 and unlisted.stdout == ""
    assert "host-b" in unlisted.stderr and "not a listed lane host" in unlisted.stderr, unlisted.stderr
    other_store = sandbox.store_url.rsplit("/", 1)[0] + "/another_store"
    differs = _enroll_with(sandbox, env, tokens, "host-a", "--host-store", other_store)
    assert differs.returncode != 0 and differs.stdout == ""
    assert "host-a" in differs.stderr and "store differs" in differs.stderr, differs.stderr
    unverified = _enroll_with(sandbox, env, tokens, "host-a")
    assert unverified.returncode != 0 and unverified.stdout == ""
    assert "host-a" in unverified.stderr and "store unverified" in unverified.stderr, unverified.stderr
    assert not tokens.exists()


def test_a_host_removed_from_the_store_gets_a_403_once_the_cache_lapses(sandbox, tmp_path):
    env, tokens = listed_env(sandbox), tmp_path / "tokens.json"
    token = _enroll(sandbox, env, tokens)
    accounts = _accounts_file(tmp_path, 0o600)
    with _fake_upstream() as upstream, _serving(sandbox.install, env, accounts, tokens, upstream.url) as port:
        upstream.release.set()
        listed = _post(port, token)
        assert listed.status == 200 and listed.read() == b"".join(CHUNKS)
        _store(sandbox, "set-state", "host-a", "draining", "--by", "smoke")
        _store(sandbox, "delete", "host-a")
        time.sleep(CACHE_LAPSE_S)
        removed = _post(port, token)
        assert removed.status == 403 and b"host-a" in removed.read()
        assert len(upstream.requests) == 1 and upstream.requests[0]["body"] == BODY
