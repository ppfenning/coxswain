"""`cox route priority` pins an initiative and the no-flag listing shows it, through the installed `cox`.

Two initiatives, `alpha` at a low priority and `beta` at a higher one. The listing starts in priority order. After
`--pin` on alpha it lists alpha first with the mark, and after `--unpin` the mark is gone and the order is back.
Nothing is stubbed.
"""

from smoke import plan


def _ok(done):
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def _seed(sandbox) -> None:
    for name in ("alpha", "beta"):
        sandbox.write(f"work/{name}/initiative.md", plan.work_item_text({"id": name, "title": name.title()}, "An initiative."))
        fields = {"state": "ready", "title": "Task", "id": "t1", "phase": "p1", "repo": "app"}
        sandbox.write(f"work/{name}/p1/t1.md", plan.work_item_text(fields, "Task body."))
    _ok(sandbox.cox("route", "import"))
    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + f"cartridges_dir: {sandbox.workspace / 'cartridges'}\n", encoding="utf-8")
    for name, priority in (("alpha", "1"), ("beta", "5")):
        _ok(sandbox.cox("route", "priority", name, "--set", priority))


def _listing(sandbox) -> list[str]:
    return _ok(sandbox.cox("route", "priority")).splitlines()


def test_a_pinned_initiative_lists_first_with_the_mark_and_the_unpin_restores_priority_order(sandbox):
    _seed(sandbox)
    assert _listing(sandbox) == ["5  beta  1", "1  alpha  1"]

    pinned = _ok(sandbox.cox("route", "priority", "alpha", "--pin"))
    assert _listing(sandbox) == ["1  alpha  1  [pinned]", "5  beta  1"], pinned
    assert plan.front_matter((sandbox.workspace / "work/alpha/p1/t1.md").read_text(encoding="utf-8"))["pinned"] == "true"

    unpinned = _ok(sandbox.cox("route", "priority", "alpha", "--unpin"))
    assert _listing(sandbox) == ["5  beta  1", "1  alpha  1"], unpinned
