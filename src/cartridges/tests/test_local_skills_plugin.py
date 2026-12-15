"""The demo contract: a clean clone of THIS repo can resolve `local`.

The `local` cartridge is the README's proof that a graph needs no tracker and
no vendor. That proof is only honest if the skills it binds actually ship —
which they did not, for a while: every binding pointed at a `local-skills`
plugin that existed nowhere, and the first thing a clean clone hit was twelve
resolution errors. These tests make that regression impossible to ship again.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from core.cartridge import load
from core.skills import index_from_roots

REPO = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO / "skills-plugins"
PLUGIN = PLUGIN_ROOT / "local-skills"
MARKETPLACE = REPO / ".claude-plugin" / "marketplace.json"


def test_local_cartridge_resolves_against_the_inrepo_plugin() -> None:
    """The exact resolution a clean clone performs, minus nothing."""
    resolved = load("local", REPO / "cartridges", skill_index=index_from_roots([PLUGIN_ROOT]))
    assert resolved["team"] == "local"
    assert resolved["cartridge_sha"]


def test_every_graph_facing_role_is_bound() -> None:
    """`local` exists to run the graphs, so it binds what the graphs ask for.

    The graph repo asks for these roles by name; an unbound one fails at the
    runner, mid-run, which is exactly the too-late failure the loader exists
    to prevent. Kept as a literal list on purpose — if a graph grows a new
    role, adding it here is the reminder to bind and write the skill.
    """
    resolved = load("local", REPO / "cartridges", skill_index=index_from_roots([PLUGIN_ROOT]))
    graph_roles = {
        "plan", "build", "review_charter", "scope_epic", "handoff",
        "review_adversary", "arbitrate", "decompose", "evidence_verify",
        "plan_alternative", "plan_arbitrate", "plan_adversary",
        "triage_classify", "reconcile",
        "validate_chunk", "validate_phase", "retro", "dispatch", "route",
    }
    arm_roles = {"work_state_arm", "work_item_arm", "docs_apply_arm"}
    unbound = (graph_roles | arm_roles) - set(resolved["skills"])
    assert not unbound, f"local leaves graph-facing roles unbound: {sorted(unbound)}"


def test_skill_bodies_are_real_documents_not_stubs() -> None:
    """A body exists, names itself correctly, and carries actual guidance."""
    bodies = sorted(PLUGIN.glob("skills/*/SKILL.md"))
    assert len(bodies) >= 18
    for body in bodies:
        text = body.read_text(encoding="utf-8")
        match = re.match(r"^---\nname: (\S+)\n", text)
        assert match, f"{body}: missing frontmatter name"
        assert match.group(1) == body.parent.name, f"{body}: frontmatter name != directory"
        assert len(text.splitlines()) >= 25, f"{body}: too short to be real guidance"


def test_route_work_checks_the_chair_before_routing_anything() -> None:
    raw = (PLUGIN / "skills" / "route-work" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "cox route chair status" in text
    assert "cox route chair take" in text
    assert "do not re-arm" in text
    assert "naming your own label" in text
    assert "chair lock still names you" in text
    assert "route leader" not in text


def test_route_work_launches_with_the_work_path_and_the_chair_label() -> None:
    raw = (PLUGIN / "skills" / "route-work" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "takes the `work/<id>` path, never the bare initiative id" in text
    assert "routing: no initiative.md at <id>/initiative.md" in text
    assert "`--label <chair label>`" in text


def test_route_work_names_placement_by_the_hosts_table() -> None:
    raw = (PLUGIN / "skills" / "route-work" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "Launch without `--on`" in text
    assert "places the lane by the hosts table" in text
    assert "`placed on <host> (<in use>/<cap>)`" in text
    assert "refuses rather than overfill" in text
    assert "`--on <host>` still pins a host" in text
    assert "`--on local` with `--force` is the only way to exceed" in text


def test_route_work_stops_rather_than_clearing_an_unavailable_leader_check() -> None:
    raw = (PLUGIN / "skills" / "route-work" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "errors or is not yet installed" in text
    assert "say the check is unavailable and stop there too" in text
    assert "do not treat a failed or missing check as a clear lock" in text
    assert "proceed as if no lock exists" not in text


def test_decomposed_intake_is_never_offered_as_new_work() -> None:
    for name in ("dispatch-graphs", "route-work"):
        raw = (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        text = " ".join(raw.split())
        assert "`initiative` field is decomposed, not queued" in text


def test_decompose_names_the_build_grant_as_the_only_commands_a_ticket_may_name() -> None:
    raw = (PLUGIN / "skills" / "decompose-initiative" / "SKILL.md").read_text(encoding="utf-8")
    assert re.search(r"^name: decompose-initiative$", raw, re.MULTILINE)
    text = " ".join(raw.split())
    rule = text[text.index("only what the build role is granted"):]
    rule = rule[: rule.index("- **")]
    for command in ("`pytest`", "`git status`", "`git diff`"):
        assert command in rule
    assert "route lint refuses it" in text


def test_decompose_states_the_contract_fixture_path_rule() -> None:
    raw = (PLUGIN / "skills" / "decompose-initiative" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "tests/fixtures/<interface>_v1.json" in text
    assert "dash_feed_v1.json" in text
    assert re.search(r"^name: decompose-initiative$", raw, re.MULTILINE)


def test_decompose_keeps_real_names_out_of_task_bodies() -> None:
    raw = (PLUGIN / "skills" / "decompose-initiative" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "use placeholders such as host-a and host-b" in text
    assert "Never copy a real name into a task body or a surface" in text


def test_build_in_worktree_requires_neutral_test_data() -> None:
    raw = (PLUGIN / "skills" / "build-in-worktree" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "/" + "home/user" in text
    assert "check_clean" in text
    assert re.search(r"^name: build-in-worktree$", raw, re.MULTILINE)
    assert "tmp_path" in text
    assert "/" + "home/<name>" in text
    assert "/" + "Users/<name>" in text
    assert "~" + "/" in text
    assert "runs the clean check on your patch before review" in text


def test_build_in_worktree_states_the_h10_test_rules() -> None:
    raw = (PLUGIN / "skills" / "build-in-worktree" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "H10" in text
    assert "docs/hardening.md" in text
    assert "A unit test adds no `monkeypatch.setattr`, mock, stub or fake on the code's own seams." in text
    assert "split the logic into a pure function and test that" in text
    assert "literal example inputs and literal expected outputs" in text
    assert "driven through the real store double or a temporary git repository, never a hand-written stand-in" in text
    assert "runs the real installed command and reads its real output" in text
    assert "It never writes the command's output by hand." in text
    assert "A smoke case must be one the phase smoke selects." in text
    assert "reachable only behind the forge mark is not run by the phase check" in text
    assert "`monkeypatch.setenv` for HOME or similar environment is not a seam" in text
    assert "The harness flags an added `monkeypatch.setattr`, `mocker.patch`, `mock.patch` or `@patch` in a test" in text
    assert "unless it patches the clock or the standard library" in text


def test_plan_task_names_tmp_path_for_test_paths() -> None:
    raw = (PLUGIN / "skills" / "plan-task" / "SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    assert "tmp_path" in text
    assert "/" + "home/<name>" in text
    assert "/" + "Users/<name>" in text
    assert re.search(r"^name: plan-task$", raw, re.MULTILINE)


def test_the_index_maps_each_binding_to_exactly_one_body() -> None:
    index = index_from_roots([PLUGIN_ROOT])
    resolved = load("local", REPO / "cartridges", skill_index=index)
    for role, name in resolved["skills"].items():
        assert len(index.get(name, ())) == 1, f"{role} -> {name} is not uniquely resolvable"


def test_the_marketplace_manifest_lists_local_skills_at_a_real_path() -> None:
    """`claude plugin marketplace add` reads this file; a dangling source is silent until install time."""
    manifest = json.loads(MARKETPLACE.read_text(encoding="utf-8"))
    plugins = {plugin["name"]: plugin for plugin in manifest["plugins"]}
    assert "local-skills" in plugins
    source = plugins["local-skills"]["source"]
    marketplace_root = MARKETPLACE.parent.parent
    resolved = (marketplace_root / source).resolve()
    assert resolved.is_dir()
    assert resolved == PLUGIN.resolve()
