"""`cox setup migrate` at its entry point: the installed command plans from a profile that names a repos checkout.

The plan is a dry run, so nothing moves; what is asserted is what the command prints.
"""

from __future__ import annotations


def test_setup_migrate_plans_a_profile_naming_a_repos_checkout_and_leaves_other_hosts_alone(sandbox):
    repos = sandbox.home / "repos" / "coxswain"
    (repos / "src" / "graphs").mkdir(parents=True)
    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(
        "team: smoke\n"
        f"workspace_dir: {sandbox.workspace}\n"
        f"skills_roots: [{repos}/src/cartridges/skills-plugins]\n"
        f"harness_dir: {repos}/src/graphs\n"
        f"umbrella_dir: {repos}\n"
        "lane_hosts:\n  - name: host-a\n    ssh: ssh-a\n    workspace_dir: /old/ws\n",
        encoding="utf-8",
    )
    done = sandbox.cox("setup", "migrate", "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.rstrip().endswith("no changes made; run with --apply to migrate"), done.stdout
    assert "add --hosts to plan them" in done.stdout and "rewrite_host_workspace" not in done.stdout
    assert "already final" not in done.stdout, done.stdout
