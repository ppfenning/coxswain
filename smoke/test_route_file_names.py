"""`cox route file` under a names rule: the installed command, run with COXSWAIN_CLEAN_DENY set to a made-up pattern.

The unit tests of `route_names` pass strings. Here the environment variable, the flag and the written intake must agree:
a denied name is refused with nothing written, `--placeholder-names` files each name's stable placeholder in its place, and
with the variable unset filing is as it was and says the rule is off. The edit command is covered in test_route_edit_names.py.
"""

from dataclasses import replace

from agent_tools.route_names import placeholder_for_name

ACME, GLOBEX = placeholder_for_name("acme-box"), placeholder_for_name("globex-node")
DENY = "acme-box|globex-node"
BODY = "The run failed on globex-node after acme-box took the job.\nacme-box again.\n"


def _file(launchable, repo, tmp_path, name, *extra, deny=DENY):
    """`route file --intake` of BODY under `deny`, from a profile that names a cartridges dir as filing needs."""
    sandbox = launchable.sandbox
    body = tmp_path / f"{name}.md"
    body.write_text(BODY, encoding="utf-8")
    env = {**sandbox.env, "COXSWAIN_CLEAN_DENY": deny} if deny else sandbox.env
    return replace(sandbox, env=env).cox(
        "route", "file", "--intake", "--title", f"Fix the {name} run", "--repo", str(repo.path), "--body", str(body), *extra
    )


def _intakes(launchable):
    return sorted((launchable.sandbox.workspace / "intake").glob("*.md"))


def test_a_denied_name_is_refused_and_no_intake_is_written(launchable, repo, tmp_path):
    done = _file(launchable, repo, tmp_path, "first")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "acme-box, globex-node" in done.stdout and "host-a" in done.stdout, done.stdout
    assert _intakes(launchable) == []


def test_placeholder_names_files_the_stable_placeholders_in_their_place(launchable, repo, tmp_path):
    done = _file(launchable, repo, tmp_path, "second", "--placeholder-names")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"{ACME} for acme-box" in done.stdout and f"{GLOBEX} for globex-node" in done.stdout, done.stdout
    [written] = _intakes(launchable)
    text = written.read_text(encoding="utf-8")
    assert f"The run failed on {GLOBEX} after {ACME} took the job." in text, text
    assert "acme-box" not in text and "globex-node" not in text, text


def test_a_bad_pattern_files_nothing_even_with_the_flag(launchable, repo, tmp_path):
    done = _file(launchable, repo, tmp_path, "fifth", "--placeholder-names", deny="acme(")
    assert done.returncode == 2 and "not a usable regex" in done.stdout, done.stdout
    assert _intakes(launchable) == []


def test_with_the_variable_unset_the_name_is_filed_as_written(launchable, repo, tmp_path):
    done = _file(launchable, repo, tmp_path, "sixth", deny="")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "names rule skipped: COXSWAIN_CLEAN_DENY is not set" in done.stderr, done.stderr
    [written] = _intakes(launchable)
    assert "acme-box" in written.read_text(encoding="utf-8")
