import json

from devtools import cli, release_check, release_check_cli, release_check_manifest, release_check_notes
from devtools.release_check import Drift, facts_plan, render, run_checks, to_json


def test_run_checks_concatenates_every_check_over_the_same_facts():
    def a(facts):
        return [Drift("a", "x", 1, "y", None, "fix a")]

    def b(facts):
        return [Drift("b", "p", None, "q", 2, "fix b")]

    assert run_checks({}, (a, b)) == [
        Drift("a", "x", 1, "y", None, "fix a"),
        Drift("b", "p", None, "q", 2, "fix b"),
    ]


def test_render_of_one_drift_shows_both_sides_and_the_correction():
    d = Drift("manifest", "manifest.toml", 3, "docs/components/cox.md", None, "bump docs to 0.2.0")
    assert render([d], 1) == "manifest: manifest.toml:3 <-> docs/components/cox.md — bump docs to 0.2.0"


def test_render_of_no_drifts_says_so():
    assert render([], 0) == "no checks registered: nothing measured"
    assert render([], 2) == "no drift (2 checks)"


def test_to_json_of_one_drift_is_a_plain_dict():
    d = Drift("cli_surface", "cli.py", 10, "README.md", 20, "add cox dev release-check")
    assert to_json([d]) == [{
        "check": "cli_surface", "a_file": "cli.py", "a_line": 10,
        "b_file": "README.md", "b_line": 20, "correction": "add cox dev release-check",
    }]


def test_facts_plan_reads_the_checkout_and_finds_dash_beside_it():
    manifest = {"coxswain": {"version": "2026.10.0"}, "components": {"dash": {"repo": "x"}}}
    facts = facts_plan("/repos/coxswain", manifest, {"dash": "/repos/dash"})
    assert facts["umbrella"] == "/repos/coxswain"
    assert facts["component_dirs"] == {"dash": "/repos/dash"}
    assert facts["component_docs"] == {"dash": "/repos/coxswain/docs/components/dash/index.md"}
    assert facts["release_notes"] == "/repos/coxswain/docs/releases/2026.10.0.md"
    assert facts["readmes"] == {"tools": "/repos/coxswain/src/tools/README.md",
                                "graphs": "/repos/coxswain/src/graphs/README.md",
                                "cartridges": "/repos/coxswain/src/cartridges/README.md",
                                "crew": "/repos/coxswain/crew/README.md", "dash": "/repos/dash/README.md"}


def test_component_dirs_for_takes_an_override_else_the_checkouts_parent():
    manifest = {"components": {"dash": {"repo": "x"}}}
    assert release_check.component_dirs_for("/repos/coxswain", manifest) == {"dash": "/repos/dash"}
    assert release_check.component_dirs_for("/repos/coxswain", manifest, {"dash": "/d"}) == {"dash": "/d"}
    assert release_check.component_dirs_for("/repos/coxswain", manifest, None, "/elsewhere") == {"dash": "/elsewhere/dash"}


def test_cli_release_check_with_a_component_missing_its_docs_finds_the_manifest_drift(tmp_path, capsys):
    umbrella = tmp_path / "coxswain"
    umbrella.mkdir()
    manifest_path = umbrella / "manifest.toml"
    manifest_path.write_text('[coxswain]\nversion = "2026.10.0"\n[components.dash]\ntag = "v0.42.0"\n')
    rc = cli.main(["release-check", "--manifest", str(manifest_path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"add {umbrella / 'docs' / 'components' / 'dash' / 'index.md'} for dash" in out
    assert f"add {umbrella / 'docs' / 'releases' / '2026.10.0.md'}" in out


def test_cli_release_check_with_a_flat_component_page_and_notes_reports_no_manifest_drift(tmp_path, capsys):
    # A tmp_path umbrella, not the live repository: the result must not move with manifest.toml or a dash checkout.
    umbrella = tmp_path / "coxswain"
    (umbrella / "docs" / "components").mkdir(parents=True)
    (umbrella / "docs" / "releases").mkdir()
    manifest_path = umbrella / "manifest.toml"
    manifest_path.write_text('[coxswain]\nversion = "2026.10.0"\n[components.dash]\ntag = "v0.42.0"\n')
    (umbrella / "docs" / "components" / "dash.md").write_text("dash is at v0.42.0")
    (umbrella / "docs" / "releases" / "2026.10.0.md").write_text("dash landed in this release")
    rc = cli.main(["release-check", "--json", "--manifest", str(manifest_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert [d for d in out["drifts"] if d["check"] == "manifest"] == []


def test_check_versions_is_silent_when_manifest_component_and_umbrella_all_agree():
    facts = {
        "expected_version": "0.2.0",
        "umbrella_pyproject": {"project": {"version": "0.2.0"}},
        "component_pyprojects": {"cox": {"project": {"version": "0.2.0"}}},
    }
    assert release_check.check_versions(facts) == []


def test_check_versions_drifts_on_a_component_pyproject_below_the_manifest_version():
    facts = {
        "expected_version": "0.2.0",
        "manifest_path": "manifest.toml",
        "umbrella_pyproject": {"project": {"version": "0.2.0"}},
        "component_pyprojects": {"cox": {"project": {"version": "0.1.0"}}},
        "pyprojects": {"cox": "/root/cox/pyproject.toml"},
    }
    drifts = release_check.check_versions(facts)
    assert len(drifts) == 1
    d = drifts[0]
    assert d.check == "versions"
    assert d.b_file == "/root/cox/pyproject.toml"
    assert "cox" in d.correction and "0.1.0" in d.correction and "0.2.0" in d.correction
    assert "devtools release 0.2.0" in d.correction


def test_check_versions_reads_the_version_from_a_cargo_toml_fixture_for_a_component_with_no_pyproject():
    facts = {
        "expected_version": "0.2.0",
        "manifest_path": "manifest.toml",
        "umbrella_pyproject": {"project": {"version": "0.2.0"}},
        "component_pyprojects": {"harness": {}},
        "component_cargos": {"harness": {"package": {"version": "0.1.0"}}},
        "pyprojects": {"harness": "/root/harness/pyproject.toml"},
    }
    drifts = release_check.check_versions(facts)
    assert len(drifts) == 1
    d = drifts[0]
    assert d.check == "versions"
    assert d.b_file == "/root/harness/Cargo.toml"
    assert d.correction == ("harness Cargo.toml is 0.1.0, manifest wants 0.2.0 "
                            "(devtools release 0.2.0 performs the bump)")


def test_check_versions_drifts_advisory_on_a_lockstep_false_component_past_its_pinned_tag():
    facts = {
        "expected_version": "0.9.0",
        "manifest_path": "manifest.toml",
        "components": {"crew": {"tag": "v0.7.0", "lockstep": False}},
        "umbrella_pyproject": {"project": {"version": "0.9.0"}},
        "component_pyprojects": {"crew": {"project": {"version": "0.8.0"}}},
        "pyprojects": {"crew": "/root/crew/pyproject.toml"},
    }
    drifts = release_check.check_versions(facts)
    assert len(drifts) == 1
    d = drifts[0]
    assert d.check == "lockstep"
    assert d.b_file == "/root/crew/pyproject.toml"
    assert "crew" in d.correction and "v0.7.0" in d.correction and "0.8.0" in d.correction


def test_check_versions_is_silent_on_a_lockstep_false_component_still_at_its_pinned_tag():
    facts = {
        "expected_version": "0.9.0",
        "manifest_path": "manifest.toml",
        "components": {"crew": {"tag": "v0.7.0", "lockstep": False}},
        "umbrella_pyproject": {"project": {"version": "0.9.0"}},
        "component_pyprojects": {"crew": {"project": {"version": "0.7.0"}}},
        "pyprojects": {"crew": "/root/crew/pyproject.toml"},
    }
    assert release_check.check_versions(facts) == []


def test_check_versions_treats_a_component_tagged_before_the_manifest_version_as_pinned():
    facts = {
        "expected_version": "0.9.0",
        "manifest_path": "manifest.toml",
        "components": {"crew": {"tag": "v0.7.0"}, "cox": {"tag": "v0.9.0"}},
        "umbrella_pyproject": {"project": {"version": "0.9.0"}},
        "component_pyprojects": {"crew": {"project": {"version": "0.7.0"}}, "cox": {"project": {"version": "0.9.0"}}},
        "pyprojects": {"crew": "/root/crew/pyproject.toml"},
    }
    assert release_check.check_versions(facts) == []


def test_gather_version_facts_reads_each_component_and_the_umbrella_pyproject_off_disk(tmp_path):
    (tmp_path / "cox").mkdir()
    (tmp_path / "cox" / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    (tmp_path / "coxswain").mkdir()
    (tmp_path / "coxswain" / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    manifest = {"coxswain": {"version": "0.2.0"}, "components": {"cox": {"tag": "v0.2.0"}}}
    facts = release_check.gather_version_facts(
        manifest, "manifest.toml", {"cox": str(tmp_path / "cox")}, str(tmp_path / "coxswain")
    )
    assert facts["expected_version"] == "0.2.0"
    assert facts["components"] == {"cox": {"tag": "v0.2.0"}}
    assert facts["component_pyprojects"] == {"cox": {"project": {"version": "0.1.0"}}}
    assert facts["umbrella_pyproject"] == {"project": {"version": "0.2.0"}}


def test_gather_version_facts_reads_each_components_cargo_toml_off_disk_empty_when_absent(tmp_path):
    (tmp_path / "dash").mkdir()
    (tmp_path / "dash" / "Cargo.toml").write_text('[package]\nname = "coxswain-dash"\nversion = "0.1.0"\n')
    (tmp_path / "cox").mkdir()
    (tmp_path / "cox" / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    (tmp_path / "coxswain").mkdir()
    manifest = {"coxswain": {"version": "0.2.0"}, "components": {"dash": {"tag": "v0.2.0"}, "cox": {"tag": "v0.2.0"}}}
    facts = release_check.gather_version_facts(
        manifest, "manifest.toml", {"dash": str(tmp_path / "dash"), "cox": str(tmp_path / "cox")}, str(tmp_path / "coxswain")
    )
    assert facts["component_cargos"] == {
        "dash": {"package": {"name": "coxswain-dash", "version": "0.1.0"}},
        "cox": {},
    }


def test_cli_release_check_reports_a_real_versions_drift_from_disk(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(release_check_cli, "gather_cli_facts", lambda root: {})
    monkeypatch.setattr(release_check_manifest, "gather_manifest_facts", lambda *a: {})
    monkeypatch.setattr(release_check_notes, "gather_notes_facts", lambda *a, **k: {})
    manifest_path = tmp_path / "manifest.toml"
    manifest_path.write_text('[coxswain]\nversion = "0.2.0"\n[components.cox]\ntag = "v0.2.0"\n')
    (tmp_path / "cox").mkdir()
    (tmp_path / "cox" / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    rc = cli.main(["release-check", "--root", str(tmp_path), "--manifest", str(manifest_path), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    versions_drifts = [d for d in payload["drifts"] if d["check"] == "versions"]
    assert len(versions_drifts) == 1
    assert "cox" in versions_drifts[0]["correction"] and "devtools release 0.2.0" in versions_drifts[0]["correction"]


def test_cli_release_check_with_a_valid_manifest_exits_zero_and_reports_no_drift(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(release_check_cli, "gather_cli_facts", lambda root: {})
    manifest_path = tmp_path / "manifest.toml"
    manifest_path.write_text('[coxswain]\nversion = "0.1.0"\n[components.cox]\ntag = "v0.1.0"\n')
    monkeypatch.setattr(release_check_manifest, "gather_manifest_facts", lambda *a: {})
    monkeypatch.setattr(release_check_notes, "gather_notes_facts", lambda *a, **k: {})
    rc = cli.main(["release-check", "--root", str(tmp_path), "--manifest", str(manifest_path)])
    assert rc == 0
    assert "no drift (7 checks)" in capsys.readouterr().out


def test_cli_release_check_renders_a_drift_from_a_registered_check(tmp_path, capsys, monkeypatch):
    def stub(facts):
        return [Drift("stub", "a", 1, "b", 2, "fix it")]

    monkeypatch.setattr(release_check, "CHECKS", (stub,))
    monkeypatch.setattr(release_check_cli, "gather_cli_facts", lambda root: {})
    manifest_path = tmp_path / "manifest.toml"
    manifest_path.write_text('[coxswain]\nversion = "0.1.0"\n')
    rc = cli.main(["release-check", "--root", str(tmp_path), "--manifest", str(manifest_path)])
    assert rc == 0
    assert "stub: a:1 <-> b:2 — fix it" in capsys.readouterr().out


def test_cli_release_check_with_a_missing_manifest_refuses_and_names_it(tmp_path, capsys):
    manifest_path = tmp_path / "manifest.toml"
    rc = cli.main(["release-check", "--root", str(tmp_path), "--manifest", str(manifest_path)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "refusing: no manifest" in out and str(manifest_path) in out
    assert "no drift" not in out


def test_cli_release_check_json_flag_prints_a_json_list(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(release_check_cli, "gather_cli_facts", lambda root: {})
    monkeypatch.setattr(release_check_manifest, "gather_manifest_facts", lambda *a: {})
    monkeypatch.setattr(release_check_notes, "gather_notes_facts", lambda *a, **k: {})
    manifest_path = tmp_path / "manifest.toml"
    manifest_path.write_text('[coxswain]\nversion = "0.1.0"\n')
    rc = cli.main(["release-check", "--root", str(tmp_path), "--manifest", str(manifest_path), "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {"checks_run": 7, "drifts": []}


def test_release_check_checkout_override_resolves_the_named_directory_not_the_coxswain_prefix_fallback(tmp_path, capsys):
    manifest_path = tmp_path / "manifest.toml"
    manifest_path.write_text(
        '[coxswain]\nversion = "0.2.0"\n\n'
        '[components.graphs]\nrepo = "org/graphs"\ntag = "v0.2.0"\n'
    )
    override_dir = tmp_path / "custom-graphs-checkout"
    override_dir.mkdir()
    (override_dir / "pyproject.toml").write_text('[project]\nversion = "0.1.5"\n')
    rc = cli.main(["release-check", "--manifest", str(manifest_path), "--root", str(tmp_path),
                   "--checkout", f"graphs={override_dir}", "--json"])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    versions_drift = next(d for d in payload["drifts"] if d["check"] == "versions" and "0.1.5" in d["correction"])
    assert "0.2.0" in versions_drift["correction"]
    assert versions_drift["b_file"] == str(override_dir / "pyproject.toml")
