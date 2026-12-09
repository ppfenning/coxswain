"""`cox worker`: run the phase worker on this machine, or look at the phase queue and the workers.

`run` claims and runs phases until interrupted; `once` makes one claim pass and runs what it claimed to its end;
`status` prints the queue and the registry; `reopen` retries a phase that finished failed (`harness.phase_reopen`);
`checkout` clones a repository through this machine's mirror (`harness.worktree.clone_worktree`), so a machine
joining as a worker gets the checkout its `repo:` token needs.
The handlers are thin: the loop is `worker.py`, the effects `worker_ports.py`, the store `harness.store_phases`.
There is no service unit yet: the CLI is the whole surface.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import socket
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from agent_tools import worker, worker_ports, worker_restart
from harness import phase_pick, phase_reopen, repo_cache, store_phases, worker_identity, worktree


def claim_of(row: Mapping[str, object], now: str) -> dict[str, object] | None:
    """Pure. A claimed row's claim as of the store's `now`: who holds it, at which epoch, until when, and the run it
    started; and whether it lapsed (nobody renewed it and nobody has claimed it since), with how many seconds ago and
    whether the chair has marked its run lost (`phase_pick.lost_reason`). None for a row nobody claims."""
    if row.get("state") != "claimed":
        return None
    epoch = row.get("claim_epoch")
    holder, until = str(row.get("claimed_by") or ""), str(row.get("lease_until") or "")
    lapsed = not phase_pick.fenced(row, holder, epoch if isinstance(epoch, int) else -1, now)
    try:
        ago: int | None = phase_pick.seconds(until, now) if lapsed else None
    except ValueError:
        ago = None
    marked = lapsed and str(row.get("reason") or "") == phase_pick.lost_reason(row)
    return {"holder": holder, "epoch": epoch, "lease_until": until, "run_id": str(row.get("run_id") or ""),
            "lapsed": lapsed, "lapsed_s": ago, "marked_lost": marked}


def _held(row: Mapping[str, object], now: str) -> str:
    claim = claim_of(row, now) or {}
    if not claim.get("lapsed"):
        return f"held by {claim.get('holder')} until {claim.get('lease_until')}"
    ago = f", {claim['lapsed_s']}s ago" if isinstance(claim.get("lapsed_s"), int) else ""
    run = f"; run {claim['run_id']} lost" if claim.get("run_id") else ""
    marked = " (the chair marked it)" if claim.get("marked_lost") else ""
    was = f"was {claim.get('holder')}'s, epoch {claim.get('epoch')}"
    return f"lapsed at {claim.get('lease_until')}{ago} ({was}){run}{marked}, claimable"


def draining_claims(
    workers: Sequence[Mapping[str, object]], reading: worker_restart.Reading | None, local: str, machine: str,
) -> dict[str, int | None]:
    """Pure. For each worker whose host row is `draining`, the claims left on that host (`worker_restart.claims_held`); None when unknown.

    A worker's host is its own name, except a worker registered by this machine (`machine` is its id): that is `local`,
    whatever `--name` it was started with."""
    states = {str(h.get("name")): h.get("state") for h in (reading.hosts if reading else [])}
    hosts = {str(w.get("name")): local if machine and w.get("machine_id") == machine else str(w.get("name")) for w in workers}
    return {n: worker_restart.claims_held(h, local, reading) for n, h in hosts.items() if states.get(h) == "draining"}


def host_lines(reading: worker_restart.Reading | None, local: str) -> list[str]:
    """Pure. One `worker_restart.status_line` per hosts row; none when the store could not be read."""
    hosts = reading.hosts if reading else []
    return [worker_restart.status_line(h, worker_restart.claim_runs(str(h.get("name")), local, reading) or []) for h in hosts]


def host_rows(reading: worker_restart.Reading | None, local: str) -> list[dict[str, object]]:
    """Pure. The `--json` form of `host_lines`: each host's name, state and claim run names (None when unknown)."""
    hosts = reading.hosts if reading else []
    return [{"name": h.get("name"), "state": h.get("state"), "claims": worker_restart.claim_runs(str(h.get("name")), local, reading)}
            for h in hosts]


def status_lines(
    phases: Sequence[Mapping[str, object]], workers: Sequence[Mapping[str, object]], now: str,
    draining: Mapping[str, int | None] | None = None,
) -> list[str]:
    """Pure. One line per queued phase, then one per worker, as of the store's `now`. A worker in `draining` (name to the
    live lanes still on its host) shows `draining` and those lanes in place of its row state and lane limit."""
    lines: list[str] = []
    for row in phases:
        state = str(row.get("state"))
        raw = row.get("requires_json")
        requires = ", ".join(str(t) for t in cast("list[object]", raw)) if isinstance(raw, list) else ""
        where = {
            "claimed": _held(row, now),
            "finished": f"{row.get('outcome')}: {row.get('reason')}",
            "ready": f"claimable from {row.get('ready_at')}" if str(row.get("ready_at") or "") > now else "claimable",
        }.get(state, "")
        lines.append(
            f"{row.get('initiative')}/{row.get('phase')}: {state}, epoch {row.get('claim_epoch')}, "
            f"{row.get('attempts')} attempt(s), needs [{requires}]" + (f"; {where}" if where else "")
            + (f"; run {row.get('run_id')}" if row.get("run_id") and not (claim_of(row, now) or {}).get("lapsed") else "")
        )
    if not phases:
        lines.append("the phase queue is empty")
    lines.append("")
    for row in workers:
        caps = row.get("capabilities_json")
        left = draining or {}
        name = str(row.get("name"))
        if name not in left:
            shown = f"{row.get('state')}, {row.get('lanes')} lane(s)"
        else:
            shown = "draining, claims unknown" if left[name] is None else f"draining, {left[name]} claim(s) left"
        lines.append(f"worker {row.get('name')}: {shown}, "
                     f"[{', '.join(str(c) for c in caps) if isinstance(caps, list) else ''}], beat {row.get('beat_at')}"
                     + (f", machine {row.get('machine_id')}" if row.get("machine_id") else ""))
    if not workers:
        lines.append("no worker has registered")
    return lines


def _workspace(a: argparse.Namespace) -> Path | None:
    from agent_tools import cli

    profile: dict[str, object] | None = cli._courier_profile(a)
    return None if profile is None else Path(str(profile["workspace_dir"])).expanduser()


def _version() -> str:
    from agent_tools.version_info import package_version

    try:
        return package_version()
    except Exception:  # a version that cannot be read names nothing; the worker runs all the same
        return ""


def _run(a: argparse.Namespace, *, once: bool) -> int:
    ws = _workspace(a)
    if ws is None:
        return 2
    bad = phase_pick.bad_tokens(a.capability or [])
    if bad:
        print(f"worker: not a capability token (lowercase `name` or `key:value`): {', '.join(bad)}")
        return 2
    given = getattr(a, "lease_s", None)
    lease_s = given if isinstance(given, int) else phase_pick.LEASE_S
    if problem := phase_pick.lease_problem(lease_s):
        print(f"worker: --lease-s {lease_s}: {problem}; a lease runs from {phase_pick.MIN_LEASE_S}s to "
              f"{phase_pick.MAX_LEASE_S}s")
        return 2
    name = a.name or socket.gethostname()
    # Two machines on one default host name would share one worker: the row records the machine, and a live row of
    # the name from another machine refuses this worker (`worker_identity.takeover`).
    machine = worker_identity.machine_id(ws)
    ports, store = worker_ports.build(ws, name=name, declared=list(a.capability or []), lanes=a.lanes, version=_version(),
                                      machine_id=machine, lease_s=lease_s)
    if not once:
        print(f"worker: {name} on {ws} (machine {machine}); heartbeat every {ports.timings.heartbeat_s}s, "
              f"lease {lease_s}s", flush=True)
    # SIGTERM (a service manager's stop) is handled as SIGINT is: stop every run, confirm it is gone, give claims back.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        return worker.run(ports, once=once)
    except worker.NameTaken as exc:
        print(str(exc), flush=True)
        return 3
    finally:
        store.close()


def cmd_run(a: argparse.Namespace) -> int:
    return _run(a, once=False)


def cmd_once(a: argparse.Namespace) -> int:
    return _run(a, once=True)


def cmd_status(a: argparse.Namespace) -> int:
    ws = _workspace(a)
    if ws is None:
        return 2
    store = worker_ports.Store(ws / "runs")
    try:
        phases, workers, now = store.call(worker_ports.status)
    finally:
        store.close()
    reading, local = worker_ports.read_claims(ws / "runs"), socket.gethostname()
    if a.json:
        shown = [{**row, "claim": claim_of(row, now)} for row in phases]
        print(json.dumps({"now": now, "phases": shown, "workers": workers, "hosts": host_rows(reading, local)}, indent=2, default=str))
    else:
        draining = draining_claims(workers, reading, local, worker_identity.machine_id(ws))
        hosts = host_lines(reading, local)
        print("\n".join(status_lines(phases, workers, now, draining) + (["", *hosts] if hosts else [])))
    return 0


def cmd_forget(a: argparse.Namespace) -> int:
    """`cox worker forget NAME`: mark a dead worker's row stopping, so the next start of that name takes it over.
    Exit 0 when the row is stopping afterwards (forgotten now, or already not up), 1 when nothing was changed."""
    ws = _workspace(a)
    if ws is None:
        return 2
    store = worker_ports.Store(ws / "runs")
    try:
        done = store.call(lambda c: store_phases.forget_worker(c, a.name, force=bool(a.force)))
    finally:
        store.close()
    print(worker_identity.forget_note(a.name, done.verdict, done.prior))
    return 0 if done.verdict in ("forget", "already") else 1


def _os_user() -> str:
    """Edge. The OS user's name, or `operator` when the system cannot say (no login name, no passwd entry)."""
    try:
        return getpass.getuser() or "operator"
    except (OSError, KeyError):
        return "operator"


def cmd_reopen(a: argparse.Namespace) -> int:
    """`cox worker reopen INITIATIVE/PHASE --reason WHY`: put a phase that finished failed back to ready
    (`store_phases.reopen_phase`). Exit 0 when it is ready afterwards (reopened now, or ready already), 1 when it was
    refused, 2 on a bad target or no profile."""
    key = phase_reopen.target(str(a.target))
    if key is None:
        print(f"worker: {a.target!r} is not INITIATIVE/PHASE; nothing changed")
        return 2
    ws = _workspace(a)
    if ws is None:
        return 2
    by = str(a.by or _os_user())
    store = worker_ports.Store(ws / "runs")
    try:
        done = store.call(lambda c: store_phases.reopen_phase(c, *key, by, str(a.reason), dry_run=bool(a.dry_run)))
    finally:
        store.close()
    if a.dry_run and done.verdict == "reopen":
        print(f"worker: dry run: {key[0]}/{key[1]} is finished {(done.prior or {}).get('outcome')}; it would be "
              f"ready with 0 attempts, \"{phase_reopen.reason(by, str(a.reason))}\"; nothing written")
    else:
        print(phase_reopen.note(*key, done.verdict, done.prior, done.after))
    return 0 if done.verdict in ("reopen", "already") else 1


def cmd_checkout(a: argparse.Namespace) -> int:
    """Clone `a.url` into `a.dest` through the mirror under the worker's cache directory, and say what it cost."""
    url, dest = str(a.url), Path(str(a.dest)).expanduser()
    root = repo_cache.cache_root(os.environ, os.path.expanduser("~"))
    cloned = worktree.clone_worktree(url, dest, cache_root=root, branch=a.branch, base=a.base)
    if a.json:
        print(json.dumps({**cloned._asdict(), "url": url, "dest": str(dest), "cache_root": str(root)}, indent=2))
    else:
        print(cloned.trace(url))
        if not cloned.ok:
            print(f"worker: checkout failed: {cloned.detail}")
    return 0 if cloned.ok else 1
