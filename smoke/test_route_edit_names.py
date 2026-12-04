"""`cox route edit` under a names rule: the installed command, run with COXSWAIN_CLEAN_DENY set to a made-up pattern.

The unit tests pass strings to `apply_edit`. Here the environment variable, the flag, the file and the store row must
agree: an edit that names a denied host is refused with exit 2 and neither the file nor the row changes,
`--placeholder-names` applies it with each name's stable placeholder in place of the name, and with the variable
unset the edit is as it was.
"""

from dataclasses import replace

from agent_tools.route_names import placeholder_for_name
from smoke import plan

DENY = "acme-box|globex-node"
NAMED = "The run failed on globex-node after acme-box took the job.\nacme-box again."
ACME, GLOBEX = placeholder_for_name("acme-box"), placeholder_for_name("globex-node")
PLACED = f"The run failed on {GLOBEX} after {ACME} took the job.\n{ACME} again."
TASK_FILE = "work/ship/p1/t1.md"
INTAKE_FILE = "intake/n1.md"
TASK = {"state": "todo", "title": "First task", "id": "t1", "phase": "p1", "repo": "app"}


def _imported(sandbox):
    """A task ticket of `ship` and a queued intake, both in the store and on disk; the two files' paths."""
    ticket = sandbox.write(TASK_FILE, plan.work_item_text(TASK, "Task body"))
    intake = sandbox.write(INTAKE_FILE, plan.work_item_text({"title": "An idea", "repo": "app"}, "Build the idea."))
    done = sandbox.cox("route", "import")
    assert done.returncode == 0, done.stdout + done.stderr
    return ticket, intake


def _denying(sandbox, deny=DENY):
    return replace(sandbox, env={**sandbox.env, "COXSWAIN_CLEAN_DENY": deny})


def _refused(sandbox, row_key, path, *argv):
    """Runs `cox route edit` under DENY, which must exit 2 and leave `path` and the store row as they were."""
    before, row = path.read_text(encoding="utf-8"), sandbox.store_row(*row_key)
    done = _denying(sandbox).cox("route", "edit", *argv)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "acme-box, globex-node" in done.stdout and "--placeholder-names" in done.stdout, done.stdout
    assert path.read_text(encoding="utf-8") == before
    assert sandbox.store_row(*row_key) == row


def test_a_queued_intake_body_naming_a_denied_host_is_refused_and_unchanged(sandbox):
    _, intake = _imported(sandbox)
    _refused(sandbox, ("intake", "n1"), intake, "n1", "--body", NAMED)


def test_a_queued_intake_title_naming_a_denied_host_is_refused_even_on_a_dry_run(sandbox):
    _, intake = _imported(sandbox)
    _refused(sandbox, ("intake", "n1"), intake, "n1", "--title", "Fix acme-box and globex-node", "--dry-run")


def test_a_task_ticket_body_title_and_note_naming_a_denied_host_are_each_refused_and_unchanged(sandbox):
    ticket, _ = _imported(sandbox)
    for option in (("--body", NAMED), ("--title", "Fix globex-node and acme-box"), ("--note", NAMED)):
        _refused(sandbox, ("ship", "t1"), ticket, "t1", "--initiative", "ship", *option)


def test_placeholder_names_applies_a_task_edit_with_the_stable_placeholders(sandbox):
    ticket, _ = _imported(sandbox)
    done = _denying(sandbox).cox("route", "edit", "t1", "--title", "Fix acme-box", "--body", NAMED, "--placeholder-names")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"{ACME} for acme-box" in done.stdout and f"{GLOBEX} for globex-node" in done.stdout, done.stdout
    text = ticket.read_text(encoding="utf-8")
    assert f"title: Fix {ACME}" in text and PLACED in text, text
    assert "acme-box" not in text and "globex-node" not in text, text
    assert PLACED in sandbox.store_row("ship", "t1")["body"]


def test_placeholder_names_appends_a_note_with_each_name_in_its_placeholder(sandbox):
    ticket, _ = _imported(sandbox)
    done = _denying(sandbox).cox("route", "edit", "t1", "--note", NAMED, "--placeholder-names")
    assert done.returncode == 0, done.stdout + done.stderr
    assert PLACED in ticket.read_text(encoding="utf-8") and "acme-box" not in ticket.read_text(encoding="utf-8")


def test_placeholder_names_gives_a_name_the_same_placeholder_alone_and_beside_another(sandbox):
    ticket, _ = _imported(sandbox)
    alone = _denying(sandbox).cox("route", "edit", "t1", "--body", "only acme-box", "--placeholder-names")
    both = _denying(sandbox).cox("route", "edit", "t1", "--body", NAMED, "--placeholder-names")
    assert alone.returncode == 0 and both.returncode == 0, alone.stdout + both.stdout
    assert f"{ACME} for acme-box" in alone.stdout and f"{ACME} for acme-box" in both.stdout, alone.stdout + both.stdout
    assert PLACED in ticket.read_text(encoding="utf-8")


def test_placeholder_names_applies_an_intake_edit_with_the_stable_placeholders(sandbox):
    _, intake = _imported(sandbox)
    done = _denying(sandbox).cox("route", "edit", "n1", "--body", NAMED, "--placeholder-names")
    assert done.returncode == 0, done.stdout + done.stderr
    text = intake.read_text(encoding="utf-8")
    assert PLACED in text and "acme-box" not in text and "globex-node" not in text, text


def test_with_the_variable_unset_the_edit_keeps_the_name_as_written(sandbox):
    ticket, _ = _imported(sandbox)
    done = sandbox.cox("route", "edit", "t1", "--body", NAMED)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "names rule skipped: COXSWAIN_CLEAN_DENY is not set" in done.stderr, done.stderr
    assert NAMED in ticket.read_text(encoding="utf-8")
