"""`cox setup migrate` at its entry point: the installed command plans from a profile that names a repos checkout.

The plan is a dry run, so nothing moves; what is asserted is what the command prints.
"""

from __future__ import annotations

from pathlib import Path


def test_setup_migrate_plans_a_profile_naming_a_repos_checkout_into_the_install_checkout(sandbox):
    checkout = Path(
        sandbox.python_json(
            "import json; from agent_tools import home, setup_install;"
            " print(json.dumps(setup_install.layout(home.resolve_here().installs).checkout))"
        )
    )
    checkout.mkdir(parents=True)
    repos = sandbox.home / "repos" / "coxswain"
    (repos / "src" / "graphs").mkdir(parents=True)
    cartridges = sandbox.home / "cartridges"
    cartridges.mkdir()
    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(
        "team: smoke\n"
        f"workspace_dir: {sandbox.workspace}\n"
        f"cartridges_dir: {cartridges}\n"
        f"skills_roots: [{repos}/src/cartridges/skills-plugins]\n"
        f"harness_dir: {repos}/src/graphs\n"
        f"umbrella_dir: {repos}\n"
        "lane_hosts:\n  - name: host-a\n    ssh: ssh-a\n    workspace_dir: /old/ws\n",
        encoding="utf-8",
    )
    done = sandbox.cox("setup", "migrate", "--dry-run", "--to", "v0.47.0")
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert done.stdout.rstrip().endswith("no changes made; run with --apply to migrate"), done.stdout
    assert "already final" not in done.stdout, done.stdout
    # the host plan is gated on --hosts, so another machine's host row is never proposed here
    assert "add --hosts to plan them" in done.stdout and "rewrite_host_workspace" not in done.stdout
    for key in ("skills_roots", "harness_dir", "umbrella_dir"):
        assert any(
            f"rewrite_profile_key {key} " in line and " -> " in line and str(checkout) in line.split(" -> ")[-1]
            for line in lines
        ), done.stdout
    assert not [line for line in lines if " -> " in line and str(repos) in line.split(" -> ")[-1]], done.stdout
