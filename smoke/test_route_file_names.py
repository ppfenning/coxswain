"""`cox route file` and `cox route edit` under a names rule: the installed command, run with COXSWAIN_CLEAN_DENY set to a made-up pattern.

The unit tests of `route_names` pass strings. Here the environment variable, the flag and the written intake must agree:
a denied name is refused with nothing written, `--placeholder-names` files host-a and host-b in its place, an edit
body or note naming one is refused, and with the variable unset filing is as it was.
"""

from dataclasses import replace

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


def test_placeholder_names_files_host_a_and_host_b_in_their_place(launchable, repo, tmp_path):
    done = _file(launchable, repo, tmp_path, "second", "--placeholder-names")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "host-a for acme-box" in done.stdout and "host-b for globex-node" in done.stdout, done.stdout
    [written] = _intakes(launchable)
    text = written.read_text(encoding="utf-8")
    assert "The run failed on host-b after host-a took the job." in text, text
    assert "acme-box" not in text and "globex-node" not in text, text


def _edit_refused(launchable, repo, tmp_path, *option):
    """Files BODY with the variable unset, then runs `route edit` with `option` under DENY: the refusal and the intake text."""
    sandbox = launchable.sandbox
    assert _file(launchable, repo, tmp_path, "edited", deny="").returncode == 0
    [written] = _intakes(launchable)
    before = written.read_text(encoding="utf-8")
    done = replace(sandbox, env={**sandbox.env, "COXSWAIN_CLEAN_DENY": DENY}).cox("route", "edit", written.stem, *option)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "acme-box, globex-node" in done.stdout and "pass --placeholder-names" in done.stdout, done.stdout  # edit offers the flag too
    assert written.read_text(encoding="utf-8") == before


def test_edit_body_naming_a_denied_name_is_refused_and_changes_nothing(launchable, repo, tmp_path):
    _edit_refused(launchable, repo, tmp_path, "--body", "now seen on globex-node and acme-box")


def test_edit_note_naming_a_denied_name_is_refused_and_changes_nothing(launchable, repo, tmp_path):
    _edit_refused(launchable, repo, tmp_path, "--note", "also seen on globex-node and acme-box")


def test_a_bad_pattern_files_nothing_even_with_the_flag(launchable, repo, tmp_path):
    done = _file(launchable, repo, tmp_path, "fifth", "--placeholder-names", deny="acme(")
    assert done.returncode == 2 and "not a usable regex" in done.stdout, done.stdout
    assert _intakes(launchable) == []


def test_with_the_variable_unset_the_name_is_filed_as_written(launchable, repo, tmp_path):
    done = _file(launchable, repo, tmp_path, "sixth", deny="")
    assert done.returncode == 0, done.stdout + done.stderr
    [written] = _intakes(launchable)
    assert "acme-box" in written.read_text(encoding="utf-8")
