import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from agent_tools.remote_argv import (
    auth_status_argv,
    decompose_launch_argv,
    doctor_argv,
    env_check_argv,
    git_fetch_argv,
    git_fetch_phase_argv,
    launch_argv,
    login_argv,
    rsync_check_argv,
    rsync_pull_argv,
    rsync_push_argv,
    ssh_argv,
    sync_argv,
    token_status_argv,
)


def test_ssh_argv_joins_the_remote_command_into_one_quoted_word():
    assert ssh_argv("me@box", ["echo", "a b", "it's"]) == [
        "ssh",
        "-o", "ConnectTimeout=30",
        "-o", "ServerAliveInterval=10",
        "-o", "ServerAliveCountMax=3",
        "me@box",
        "echo 'a b' 'it'\"'\"'s'",
    ]


def test_a_gateway_profile_asks_the_token_verb_and_any_other_asks_claude_auth_status():
    assert login_argv(True) == ["cox", "setup", "token", "status"]
    assert login_argv(False) == ["claude", "auth", "status"]


_SSH_HEAD = ["ssh", "-o", "ConnectTimeout=30", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3", "me@box"]
_LOGIN_SCRIPT = "'exec \"${SHELL:-/bin/sh}\" -l -i -c \"$1\"'"


def test_ssh_argv_runs_the_auth_status_command_in_the_login_shell():
    assert ssh_argv("me@box", auth_status_argv()) == [
        *_SSH_HEAD,
        f"/bin/sh -c {_LOGIN_SCRIPT} login-shell 'command claude auth status'",
    ]


def test_a_remote_claude_call_skips_a_shell_function_named_claude_as_a_lane_does():
    """A lane runs the claude binary from cox, never a startup file's claude() wrapper (2026-10-23)."""
    inner = shlex.split(ssh_argv("me@box", auth_status_argv())[-1])[-1]
    assert inner == "command claude auth status"
    script = 'claude() { printf wrapped; }; ' + inner.replace("claude auth status", "printf binary")
    assert subprocess.run(["sh", "-c", script], capture_output=True, text=True).stdout == "binary"


def test_ssh_argv_runs_the_lane_launch_command_in_the_login_shell():
    inner = "cox route launch epic --local --initiative /ws/work/init --run-id r1 --label lbl --no-claim"
    assert ssh_argv("me@box", launch_argv("/ws/work/init", "r1", "lbl")) == [
        *_SSH_HEAD,
        f"/bin/sh -c {_LOGIN_SCRIPT} login-shell '{inner}'",
    ]


def test_ssh_argv_keeps_an_inner_command_with_spaces_and_quotes_intact_in_the_login_shell():
    inner = ["claude", "say", "a b", "it's"]
    word = ssh_argv("me@box", inner)[-1]
    assert word == (
        f"/bin/sh -c {_LOGIN_SCRIPT} login-shell "
        "'command claude say '\"'\"'a b'\"'\"' '\"'\"'it'\"'\"'\"'\"'\"'\"'\"'\"'s'\"'\"''"
    )
    assert shlex.split(word)[-1] == shlex.join(["command", *inner])


def test_ssh_argv_leaves_a_non_claude_command_unwrapped():
    assert ssh_argv("me@box", env_check_argv("X"))[-1] == "printenv X"


def test_ssh_argv_bounds_the_connect_and_a_silent_connection_without_batch_mode():
    argv = ssh_argv("me@box", ["true"])
    assert argv[1:3] == ["-o", "ConnectTimeout=30"]
    assert "ServerAliveInterval=10" in argv
    assert "ServerAliveCountMax=3" in argv
    assert not any("BatchMode" in word for word in argv)


def test_doctor_argv_is_the_cox_setup_doctor_command():
    assert doctor_argv() == ["cox", "setup", "doctor"]


def test_token_status_argv_is_the_cox_setup_token_status_command():
    assert token_status_argv() == ["cox", "setup", "token", "status"]
    assert token_status_argv(True) == ["cox", "setup", "token", "status", "--probe"]


def test_ssh_argv_runs_the_token_status_command_bare_without_a_login_shell():
    argv = ssh_argv("u@h", token_status_argv(True))
    assert argv[-2:] == ["u@h", "cox setup token status --probe"]
    assert "/bin/sh" not in argv
    assert not any("login-shell" in word for word in argv)


def _command_layers(ssh_command: list[str]) -> tuple[list[str], list[str]]:
    """The remote command split once, and the command inside the login shell split again.

    login_shell_argv joins the whole command into one word, so one split leaves
    `env NAME=value cox route launch ...` unsplit and no word starts with an assignment."""
    remote = shlex.split(ssh_command[-1])
    inner = shlex.split(remote[-1]) if remote[:1] == ["/bin/sh"] else []
    return remote, inner


def _assignments_in(ssh_command: list[str]) -> list[str]:
    """Every NAME=value word of the remote command at both layers. The ssh -o options are not in it."""
    remote, inner = _command_layers(ssh_command)
    return [word for word in [*remote, *inner] if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", word)]


def test_assignments_in_finds_an_env_prefix_hidden_in_the_login_shell_word():
    """The launch check below can fail: it sees a token assignment inside the joined login-shell command."""
    argv = ssh_argv("u@h", ["env", "FOO_TOKEN=secret", "cox", "route", "launch", "epic"])
    assert _assignments_in(argv) == ["FOO_TOKEN=secret"]
    assert "route" in _command_layers(argv)[1]


@pytest.mark.parametrize("courier", [None, "me@chair"])
def test_no_ssh_argv_for_a_launch_carries_the_token(courier):
    launches = [
        launch_argv("init-x", "run-7", "lane-a", chair_courier=courier),
        decompose_launch_argv("/ws/intake.md", "init-x", "run-7", "lane-a", chair_courier=courier),
    ]
    for remote in launches:
        argv = ssh_argv("u@h", remote)
        remote_words, inner_words = _command_layers(argv)
        assert "route" in inner_words
        every_word = [*argv, *remote_words, *inner_words]
        assert not any("CLAUDE_CODE_OAUTH_TOKEN" in word for word in every_word)
        assert not any(re.search(r"(TOKEN|KEY|SECRET|PASSWORD)\w*=", word, re.I) for word in every_word)
        assert _assignments_in(argv) == ([f"COX_CHAIR_COURIER={courier}"] if courier else [])


def test_env_check_argv_is_printenv_of_the_variable():
    assert env_check_argv("MY_API_KEY") == ["printenv", "MY_API_KEY"]


def test_launch_argv_places_each_value_after_its_flag():
    assert launch_argv("init-x", "run-7", "lane-a") == [
        "cox", "route", "launch", "epic", "--local",
        "--initiative", "init-x",
        "--run-id", "run-7",
        "--label", "lane-a",
        "--no-claim",
    ]


def test_launch_argvs_end_in_the_ceilings_when_given_and_carry_neither_flag_otherwise():
    flags = ["--tier-ceiling", "standard", "--effort-ceiling", "low"]
    fitted = [*flags, "--fit-ceilings"]
    assert launch_argv("init-x", "run-7", "lane-a", tier_ceiling="standard", effort_ceiling="low")[-4:] == flags
    assert launch_argv("init-x", "run-7", "lane-a", tier_ceiling="standard", effort_ceiling="low", fit_ceilings=True)[-5:] == fitted
    assert decompose_launch_argv("/ws/i.md", "init-x", "run-7", "lane-a", tier_ceiling="standard", effort_ceiling="low")[-4:] == flags
    assert decompose_launch_argv(
        "/ws/i.md", "init-x", "run-7", "lane-a", tier_ceiling="standard", effort_ceiling="low", fit_ceilings=True
    )[-5:] == fitted
    assert launch_argv("init-x", "run-7", "lane-a")[-1] == "--no-claim"
    assert decompose_launch_argv("/ws/i.md", "init-x", "run-7", "lane-a")[-1] == "--no-claim"


def test_decompose_launch_argv_detaches_right_after_local_and_the_epic_argv_does_not():
    argv = decompose_launch_argv("/ws/intake.md", "init-x", "run-7", "lane-a")
    assert argv[argv.index("--local") + 1] == "--detach"
    assert "--detach" not in launch_argv("init-x", "run-7", "lane-a")


def test_rsync_push_argv_has_one_trailing_slash_each_and_no_delete():
    assert rsync_push_argv("/tmp/src/", "me@box:/srv/dest") == [
        "rsync", "-a", "--timeout=30", "-e", "ssh -o ConnectTimeout=30", "/tmp/src/", "me@box:/srv/dest/",
    ]


def test_rsync_push_argv_deletes_at_the_destination_only_when_mirroring():
    assert rsync_push_argv("/tmp/src", "me@box:/srv/dest", mirror=True) == [
        "rsync", "-a", "--timeout=30", "-e", "ssh -o ConnectTimeout=30", "--delete", "/tmp/src/", "me@box:/srv/dest/",
    ]


def test_rsync_check_argv_is_a_dry_run_checksum_itemized_compare():
    assert rsync_check_argv("/tmp/src/", "me@box:/srv/dest/") == [
        "rsync", "-a", "--timeout=30", "-e", "ssh -o ConnectTimeout=30",
        "--dry-run", "--checksum", "--itemize-changes", "--delete", "/tmp/src/", "me@box:/srv/dest/",
    ]


def test_rsync_check_argv_normalises_trailing_slashes_like_push():
    expected = rsync_check_argv("/tmp/src/", "me@box:/srv/dest/")
    assert rsync_check_argv("/tmp/src", "me@box:/srv/dest") == expected
    assert rsync_check_argv("/tmp/src///", "me@box:/srv/dest//") == expected


def test_rsync_pull_argv_passes_the_locations_through():
    assert rsync_pull_argv("me@box:/srv/run/out.json", "/tmp/here") == [
        "rsync", "-a", "--timeout=30", "-e", "ssh -o ConnectTimeout=30", "me@box:/srv/run/out.json", "/tmp/here",
    ]


def test_rsync_argvs_carry_the_io_timeout_and_a_bounded_ssh_transport():
    for argv in (rsync_push_argv("/s", "me@box:/d"), rsync_pull_argv("me@box:/d", "/s")):
        assert "--timeout=30" in argv
        assert argv[argv.index("-e") + 1] == "ssh -o ConnectTimeout=30"


def test_git_fetch_argv_maps_the_run_branches_onto_themselves():
    assert git_fetch_argv("me@box:/srv/repo", "r9", "box") == [
        "git", "fetch", "me@box:/srv/repo",
        "refs/heads/agents/r9/*:refs/heads/agents/r9/*",
        "+refs/heads/epic/r9/*:refs/coxswain/incoming/box/epic/r9/*",
    ]


def test_git_fetch_argv_also_brings_back_the_initiative_phase_branch():
    assert git_fetch_argv("host-a:/r", "init-a-2", "host-a") == [
        "git", "fetch", "host-a:/r",
        "refs/heads/agents/init-a-2/*:refs/heads/agents/init-a-2/*",
        "+refs/heads/epic/init-a/*:refs/coxswain/incoming/host-a/epic/init-a/*",
    ]


def test_git_fetch_phase_argv_fetches_one_branch_whose_initiative_differs_from_the_run_prefix():
    assert git_fetch_phase_argv("host-a:/r", "epic/other-init/phase-2", "host-a") == [
        "git",
        "fetch",
        "host-a:/r",
        "+refs/heads/epic/other-init/phase-2:refs/coxswain/incoming/host-a/epic/other-init/phase-2",
    ]


def test_sync_argv_is_the_sync_argv_s_text():
    assert sync_argv("/some/repo") == [
        "bash",
        "-c",
        'cd "$1" 2>/dev/null || { echo "sync: cannot enter $1" >&2; exit 1; }\n'
        "top=$(git rev-parse --show-toplevel 2>/dev/null)\n"
        '[ "$top" = "$(pwd -P)" ] || { echo "sync: $1 is not the root of a git checkout" >&2; exit 1; }\n'
        "default=$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's#^origin/##')\n"
        "default=${default:-main}\n"
        "current=$(git symbolic-ref --short -q HEAD)\n"
        '[ "$current" = "$default" ] || '
        '{ echo "sync: checkout is on ${current:-a detached HEAD}, not $default" >&2; exit 1; }\n'
        '[ -z "$(git status --porcelain --untracked-files=no)" ] || '
        '{ echo "sync: tracked changes in the working tree" >&2; exit 1; }\n'
        'git fetch origin && git merge --ff-only "origin/$default"',
        "sync",
        "/some/repo",
    ]


@pytest.fixture
def behind(tmp_path, monkeypatch):
    """A clone on main, one commit behind origin, plus the seed checkout that pushed ahead."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{key}_NAME", "t")
        monkeypatch.setenv(f"{key}_EMAIL", "t@t")
    origin, seed, clone = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "clone"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(seed))
    (seed / "f").write_text("1")
    _git(seed, "add", "f")
    _git(seed, "commit", "-qm", "one")
    _git(seed, "push", "-q", "origin", "main")
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    (seed / "f").write_text("2")
    _git(seed, "commit", "-qam", "two")
    _git(seed, "push", "-q", "origin", "main")
    return clone, seed


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _sync(repo: Path, cwd: Path) -> subprocess.CompletedProcess:
    """Runs the command string ssh would hand the remote login shell."""
    remote = ssh_argv("host", sync_argv(str(repo)))[-1]
    return subprocess.run(["sh", "-c", remote], cwd=cwd, capture_output=True, text=True)


def test_sync_fast_forwards_a_clean_checkout_and_ignores_untracked_files(behind):
    clone, seed = behind
    (clone / "scratch").write_text("untracked")
    assert _sync(clone, clone.parent).returncode == 0
    assert _git(clone, "rev-parse", "HEAD") == _git(seed, "rev-parse", "HEAD")


def test_sync_falls_back_to_main_without_origin_head(behind):
    clone, seed = behind
    _git(clone, "remote", "set-head", "origin", "-d")
    assert _sync(clone, clone.parent).returncode == 0
    assert _git(clone, "rev-parse", "HEAD") == _git(seed, "rev-parse", "HEAD")


def test_sync_refuses_a_checkout_off_the_default_branch(behind):
    clone, _ = behind
    _git(clone, "checkout", "-qb", "side")
    result = _sync(clone, clone.parent)
    assert (result.returncode, result.stderr) == (1, "sync: checkout is on side, not main\n")


def test_sync_refuses_tracked_changes(behind):
    clone, _ = behind
    before = _git(clone, "rev-parse", "HEAD")
    (clone / "f").write_text("edited")
    result = _sync(clone, clone.parent)
    assert (result.returncode, result.stderr) == (1, "sync: tracked changes in the working tree\n")
    assert _git(clone, "rev-parse", "HEAD") == before


def test_sync_of_a_missing_path_leaves_the_starting_repository_alone(behind):
    clone, _ = behind
    before = _git(clone, "rev-parse", "HEAD")
    gone = clone.parent / "gone"
    result = _sync(gone, cwd=clone)
    assert (result.returncode, result.stderr) == (1, f"sync: cannot enter {gone}\n")
    assert _git(clone, "rev-parse", "HEAD") == before


def test_sync_of_a_plain_directory_inside_a_checkout_refuses(behind):
    clone, _ = behind
    before = _git(clone, "rev-parse", "HEAD")
    (clone / "sub").mkdir()
    result = _sync(clone / "sub", cwd=clone)
    assert (result.returncode, result.stderr) == (1, f"sync: {clone / 'sub'} is not the root of a git checkout\n")
    assert _git(clone, "rev-parse", "HEAD") == before
