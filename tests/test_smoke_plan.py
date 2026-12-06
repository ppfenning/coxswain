"""The smoke suite's pure core (smoke/plan.py): example inputs in, outputs checked. No I/O, no mocks."""

import re
from pathlib import Path

import pytest
import yaml

from smoke import plan


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("", False), ("0", False), ("false", False), ("No", False), ("1", True), ("yes", True)])
def test_is_required_reads_a_flag(value, expected):
    assert plan.is_required(value) is expected


def test_a_missing_prerequisite_skips_unless_the_run_requires_the_suite():
    assert plan.unavailable("no docker", required=False) == plan.Skip("no docker")
    assert plan.unavailable("no docker", required=True) == plan.Fail("no docker")


def test_a_skip_fails_a_required_run_unless_its_reason_is_allowed():
    allowed = next(iter(plan.ALLOWED_SKIPS))
    imported = "could not import 'psycopg': No module named 'psycopg'"
    assert plan.skip_refusal(imported, required=False) is None
    assert imported in plan.skip_refusal(imported, required=True)
    assert "no gh on PATH" in plan.skip_refusal("Skipped: no gh on PATH", required=True)
    assert plan.skip_refusal(f"Skipped: {allowed}", required=True) is None


def test_every_allowed_skip_says_why():
    assert plan.ALLOWED_SKIPS and all(why.strip() for why in plan.ALLOWED_SKIPS.values())


def test_an_environment_url_on_loopback_is_used_as_is():
    url = "postgresql://postgres:pw@127.0.0.1:5432/postgres"
    assert plan.postgres_source(url, None, False, required=True) == plan.UseUrl(url)
    assert plan.postgres_source("postgres://u@localhost/db", None, False, required=False) == plan.UseUrl("postgres://u@localhost/db")


@pytest.mark.parametrize("url", ["postgresql://u:p@db.example.com:5432/x", "postgresql://u:p@10.0.0.5/x", "sqlite:///x.db", "nonsense"])
def test_an_environment_url_off_loopback_or_not_postgres_fails_even_when_not_required(url):
    decision = plan.postgres_source(url, "/usr/bin/docker", True, required=False)
    assert isinstance(decision, plan.Fail)
    assert plan.URL_ENV in decision.reason


def test_the_warm_url_falls_back_to_a_container_when_it_does_not_answer():
    assert plan.postgres_source(plan.WARM_URL, "/usr/bin/docker", True, required=True, reachable=False) == plan.StartContainer()
    no_docker = plan.postgres_source(plan.WARM_URL, None, False, required=False, reachable=False)
    assert isinstance(no_docker, plan.Skip) and "warm server" in no_docker.reason
    assert plan.postgres_source(plan.WARM_URL, None, False, required=True, reachable=True) == plan.UseUrl(plan.WARM_URL)


def test_an_explicit_url_that_does_not_answer_fails():
    url = "postgresql://postgres:pw@127.0.0.1:5432/postgres"
    decision = plan.postgres_source(url, "/usr/bin/docker", True, required=False, reachable=False)
    assert isinstance(decision, plan.Fail) and plan.URL_ENV in decision.reason


def test_only_no_url_or_a_silent_warm_url_needs_a_container():
    assert plan.needs_container(None, False)
    assert plan.needs_container(plan.WARM_URL, False)
    assert not plan.needs_container(plan.WARM_URL, True)
    assert not plan.needs_container("postgresql://u@localhost/db", False)


def test_url_address():
    assert plan.url_address(plan.WARM_URL) == ("127.0.0.1", 55432)
    assert plan.url_address("postgresql://u@localhost/db") == ("localhost", 5432)


def test_without_a_url_docker_decides():
    assert plan.postgres_source(None, "/usr/bin/docker", True, required=False) == plan.StartContainer()
    assert isinstance(plan.postgres_source(None, None, False, required=False), plan.Skip)
    assert isinstance(plan.postgres_source(None, None, False, required=True), plan.Fail)


def test_a_docker_whose_daemon_does_not_answer_fails_unless_the_host_opts_out():
    no_daemon = plan.postgres_source(None, "/usr/bin/docker", False, required=False)
    assert isinstance(no_daemon, plan.Fail) and "daemon" in no_daemon.reason and plan.BROKEN_DOCKER_OK_ENV in no_daemon.reason
    opted_out = plan.postgres_source(None, "/usr/bin/docker", False, required=False, broken_docker_ok=True)
    assert isinstance(opted_out, plan.Skip) and plan.BROKEN_DOCKER_OK_ENV in opted_out.reason
    # a required run fails even with the opt-out set
    assert isinstance(plan.postgres_source(None, "/usr/bin/docker", False, required=True, broken_docker_ok=True), plan.Fail)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u@localhost/db?host=live.example.com",
        "postgresql://u@localhost/db?HOST=live.example.com",
        "postgresql://u@localhost/db?hostaddr=10.1.2.3",
        "postgresql://u@localhost/db?sslmode=disable&host=%2Fvar%2Frun%2Fpostgresql",
        "postgresql://u@localhost/db?service=live",
        "postgresql://u@localhost:5432,live.example.com:5432/db",
        "postgresql://u@live.example.com:5432,localhost:5432/db",
        "postgresql://u@localhost,localhost/db",
        "postgresql:///db",
        "postgresql://u@[::1/db",
    ],
)
def test_the_loopback_guard_refuses_a_url_that_could_reach_another_host(url):
    assert plan.loopback_refusal(url) is not None
    assert isinstance(plan.postgres_source(url, None, False, required=False), plan.Fail)


@pytest.mark.parametrize(
    "url", ["postgresql://u:p@localhost:5432/db?sslmode=disable", "postgresql://u@[::1]:5432/db", "postgres://127.0.0.1/db"]
)
def test_the_loopback_guard_takes_a_plain_loopback_url(url):
    assert plan.loopback_refusal(url) is None


def test_the_container_is_throwaway_labelled_pinned_and_published_on_loopback_only():
    argv = plan.docker_run_argv("s1", 1000)
    assert argv[:2] == ["docker", "run"]
    assert "--rm" in argv and "127.0.0.1::5432" in argv and plan.POSTGRES_IMAGE in argv
    assert "@sha256:" in plan.POSTGRES_IMAGE
    labels = [argv[i + 1] for i, token in enumerate(argv) if token == "--label"]
    assert labels == [plan.CONTAINER_LABEL, f"{plan.SESSION_LABEL}=s1", f"{plan.STARTED_LABEL}=1000"]
    assert plan.docker_remove_argv("a", "b") == ["docker", "rm", "--force", "a", "b"]
    assert f"label={plan.CONTAINER_LABEL}" in plan.docker_list_argv()


def test_only_containers_past_the_threshold_are_stale():
    listing = "old 1000\nfresh 9000\nunlabelled \nbad notanumber\n\n"
    assert plan.stale_containers(listing, now=10_000, stale_after=3600) == ["old"]
    assert plan.stale_containers(listing, now=10_000, stale_after=10_000) == []
    assert plan.stale_containers("", now=10_000) == []


def test_package_data_patterns_follow_their_package_folders():
    dirs = {"agent_tools": ("src/tools/agent_tools", "agent_tools"), "providers": ("src/cartridges/providers", "providers")}
    data = {"providers": ["catalog.yaml"], "agent_tools": ["extras-requirements.txt", "*.json"], "elsewhere": ["x.txt"]}
    assert plan.package_data(data, dirs) == [
        ("src/tools/agent_tools", "agent_tools", "extras-requirements.txt"),
        ("src/tools/agent_tools", "agent_tools", "*.json"),
        ("src/cartridges/providers", "providers", "catalog.yaml"),
    ]
    assert plan.docker_remove_argv("abc") == ["docker", "rm", "--force", "abc"]
    assert plan.docker_ready_argv("abc")[-2:] == ["--host", "127.0.0.1"]


@pytest.mark.parametrize(("output", "port"), [("127.0.0.1:32768\n", 32768), ("0.0.0.0:5001\n[::]:5001\n", 5001)])
def test_parse_published_port(output, port):
    assert plan.parse_published_port(output) == port


def test_parse_published_port_refuses_output_with_no_port():
    with pytest.raises(ValueError, match="no published port"):
        plan.parse_published_port("")


def test_urls():
    assert plan.postgres_url(5432) == "postgresql://postgres:smoke@127.0.0.1:5432/postgres"
    assert plan.postgres_url(1, password="a/b", database="d") == "postgresql://postgres:a%2Fb@127.0.0.1:1/d"
    assert plan.with_database("postgresql://u:p@localhost:5/postgres?sslmode=disable", "other") == "postgresql://u:p@localhost:5/other?sslmode=disable"


SESSION_ID = "0123456789ab"
CREATED = 1_700_000_000


def test_database_names_are_valid_and_distinct():
    long_id = "smoke/test_contract_route_edit.py::test_" + "x" * 200
    same_stem = ("smoke/test_a_long_shared_prefix.py::test_one", "smoke/test_a_long_shared_prefix.py::test_two")
    names = {plan.database_name(i, SESSION_ID, CREATED) for i in ("a::b", "a::c", "A::B[x-y]", long_id, *same_stem)}
    assert len(names) == 6
    for name in names:
        assert len(name) <= 63
        assert name.startswith(plan.session_prefix(SESSION_ID))
        assert name.replace("_", "").isalnum() and name == name.lower()


def test_database_names_differ_by_session():
    assert plan.database_name("a::b", SESSION_ID, CREATED) != plan.database_name("a::b", "ba9876543210", CREATED)
    assert plan.database_name("a::b", SESSION_ID, CREATED) != plan.database_name("a::b", SESSION_ID, CREATED + 1)


def test_a_database_name_carries_the_session_then_its_own_creation_time():
    assert plan.session_prefix(SESSION_ID) == "smoke_0123456789ab_"
    assert plan.database_name("a::b", SESSION_ID, CREATED).startswith("smoke_0123456789ab_1700000000_")


def test_stale_databases_returns_only_names_older_than_the_limit():
    now = CREATED + 3 * 60 * 60
    old = plan.database_name("a::b", SESSION_ID, CREATED)
    fresh = plan.database_name("a::b", "ba9876543210", now - 60)
    assert plan.stale_databases([old, fresh], now) == [old]
    assert plan.stale_databases([old, fresh], now, stale_after=30) == [old, fresh]
    assert plan.stale_databases([old], CREATED + plan.STALE_AFTER_S) == []


def test_stale_databases_leaves_names_it_cannot_read_alone():
    now = CREATED + 10 * 60 * 60
    unreadable = ["postgres", "smoke_x", "smoke_0123_1_a", "smoke_0123456789ab_soon_a", "smoke_0123456789AB_1_a", "other_0123456789ab_1_a"]
    assert plan.stale_databases(unreadable, now) == []


def test_the_sandbox_env_keeps_only_what_it_names():
    inherited = {"HOME": "/home/user", "PYTHONPATH": "/elsewhere", "AGENT_TOOLS_PROFILE": "/p", "VIRTUAL_ENV": "/v", "LANG": "C.UTF-8"}
    env = plan.sandbox_env(inherited, home="/tmp/sandbox/h", bin_dirs=["/tmp/i/bin"], system_path="/usr/bin:/bin", extra={"X": "1"})
    assert env["HOME"] == "/tmp/sandbox/h"
    assert env["XDG_CONFIG_HOME"] == "/tmp/sandbox/h/.config" and env["XDG_DATA_HOME"] == "/tmp/sandbox/h/.local/share"
    assert env["GIT_CONFIG_GLOBAL"] == "/tmp/sandbox/h/.gitconfig" and env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["PATH"] == "/tmp/i/bin:/usr/bin:/bin"
    assert env["LANG"] == "C.UTF-8" and env["X"] == "1"
    assert not {"PYTHONPATH", "AGENT_TOOLS_PROFILE", "VIRTUAL_ENV"} & env.keys()


def test_a_host_tool_folder_follows_the_system_dirs():
    assert plan.system_path_with("/usr/local/bin:/usr/bin:/bin", "/opt/homebrew/bin") == "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin"


def test_a_host_tool_folder_already_on_the_system_path_is_not_repeated():
    assert plan.system_path_with("/usr/local/bin:/usr/bin:/bin", "/usr/bin") == "/usr/local/bin:/usr/bin:/bin"


def test_no_host_tool_folder_leaves_the_system_path_alone():
    assert plan.system_path_with("/usr/local/bin:/usr/bin:/bin", None) == "/usr/local/bin:/usr/bin:/bin"


def test_the_sandbox_path_carries_the_host_tool_folder_after_the_install_bin():
    path = plan.system_path_with("/usr/bin:/bin", "/opt/homebrew/opt/postgresql@16/bin")
    env = plan.sandbox_env({}, home="/h", bin_dirs=["/i/bin"], system_path=path)
    assert env["PATH"] == "/i/bin:/usr/bin:/bin:/opt/homebrew/opt/postgresql@16/bin"


def test_profiles_name_the_sandbox():
    text = plan.routing_profile_text(team="t", workspace="/w", harness_dir="/h", provider_profile="/p.yaml")
    assert text == "team: t\nworkspace_dir: /w\nharness_dir: /h\nprovider_profile: /p.yaml\n"
    assert plan.provider_profile_text("postgresql://x") == "storage_url: postgresql://x\n"
    assert "defaultBranch = main" in plan.gitconfig_text()
    extra = plan.routing_profile_text(team="t", workspace="/w", harness_dir="/h", provider_profile="/p.yaml",
                                      extra={"forge": "auto", "harness_dir": "/c/src/graphs"})
    assert extra == "team: t\nworkspace_dir: /w\nharness_dir: /c/src/graphs\nprovider_profile: /p.yaml\nforge: auto\n"


def test_a_work_item_round_trips_through_its_front_matter():
    text = plan.work_item_text({"state": "todo", "id": "t1"}, "Body\n\n")
    assert text == "---\nstate: todo\nid: t1\n---\n\nBody\n"
    assert plan.front_matter(text) == {"state": "todo", "id": "t1"}


@pytest.mark.parametrize("text", ["", "no front matter", "---\nstate: todo\n"])
def test_front_matter_of_a_file_without_one_is_empty(text):
    assert plan.front_matter(text) == {}


def test_front_matter_skips_nested_lines():
    assert plan.front_matter("---\nneeds:\n- a\nid: t\n---\n") == {"needs": "", "id": "t"}


def test_install_drift_names_every_difference():
    assert plan.install_drift({"a.py": "1", "b.py": "2"}, {"a.py": "1", "b.py": "2"}) == []
    assert plan.install_drift({"a.py": "1", "b.py": "2"}, {"a.py": "9", "c.py": "3"}) == ["a.py", "b.py", "c.py"]


def test_python_sources_skip_caches():
    assert plan.python_sources(["b.py", "a.py", "x/__pycache__/a.py", "c.txt"]) == ["a.py", "b.py"]


def test_package_dirs_follow_package_dir():
    dirs = plan.package_dirs(["agent_tools", "graphs.ops", "coxswain"], {"agent_tools": "src/tools/agent_tools", "graphs": "src/graphs/graphs"})
    assert dirs == {
        "agent_tools": ("src/tools/agent_tools", "agent_tools"),
        "graphs.ops": ("src/graphs/graphs/ops", "graphs/ops"),
        "coxswain": ("coxswain", "coxswain"),
    }


# --- the sandbox forge ---------------------------------------------------------------------------------------------


def test_the_forge_starts_only_where_docker_answers():
    assert plan.forge_source("/usr/bin/docker", True, required=False) == plan.StartContainer()
    assert isinstance(plan.forge_source(None, False, required=False), plan.Skip)
    assert isinstance(plan.forge_source(None, False, required=True), plan.Fail)
    broken = plan.forge_source("/usr/bin/docker", False, required=False)
    assert isinstance(broken, plan.Fail) and plan.BROKEN_DOCKER_OK_ENV in broken.reason
    assert isinstance(plan.forge_source("/usr/bin/docker", False, required=False, broken_docker_ok=True), plan.Skip)
    assert isinstance(plan.forge_source("/usr/bin/docker", False, required=True, broken_docker_ok=True), plan.Fail)


def test_the_forge_container_is_pinned_loopback_only_labelled_and_runs_its_hooks():
    argv = plan.forgejo_run_argv("s1", 1700000000, 41234)
    assert argv[:4] == ["docker", "run", "--detach", "--rm"]
    assert argv[-1] == plan.FORGEJO_IMAGE and "@sha256:" in plan.FORGEJO_IMAGE
    assert argv[argv.index("--publish") + 1] == "127.0.0.1:41234:3000"
    labels = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--label"]
    assert labels == [plan.CONTAINER_LABEL, f"{plan.SESSION_LABEL}=s1", f"{plan.STARTED_LABEL}=1700000000"]
    env = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--env"]
    assert "FORGEJO__server__ROOT_URL=http://127.0.0.1:41234/" in env
    assert "FORGEJO__actions__ENABLED=false" in env and "FORGEJO__security__INSTALL_LOCK=true" in env
    # docker mounts a tmpfs noexec unless told otherwise, and Forgejo runs the git hooks that record a push from /data
    assert argv[argv.index("--tmpfs") + 1] == "/data:exec"


def test_the_image_is_pulled_from_forgejos_registry_by_digest():
    assert plan.FORGEJO_IMAGE.startswith("data.forgejo.org/forgejo/forgejo:11@sha256:")
    assert plan.docker_pull_argv(plan.FORGEJO_IMAGE) == ["docker", "pull", "--quiet", plan.FORGEJO_IMAGE]
    assert plan.PULL_ATTEMPTS > 1


def test_every_smoke_image_is_pinned_by_digest():
    for image in (plan.POSTGRES_IMAGE, plan.FORGEJO_IMAGE, plan.GARAGE_IMAGE):
        assert plan.is_digest_pinned(image), image


def _warm_literal(name: str) -> str:
    """`smoke_warm.py` is in another package, so its literals are read from the file text, not imported."""
    source = (Path(__file__).resolve().parent.parent / "src/tools/agent_tools/smoke_warm.py").read_text()
    match = re.search(rf'^{name} = "([^"]+)"$', source, re.MULTILINE)
    assert match is not None
    return match.group(1)


def test_the_warm_postgres_image_is_the_suites_image():
    assert _warm_literal("IMAGE") == plan.POSTGRES_IMAGE


def test_the_warm_url_is_the_one_the_doctor_gives():
    source = (Path(__file__).resolve().parent.parent / "src/tools/agent_tools/smoke_warm.py").read_text()
    port = re.search(r"^PORT = (\d+)$", source, re.MULTILINE)
    assert port is not None
    doctors = f"postgresql://{_warm_literal('USER')}:{_warm_literal('PASSWORD')}@{_warm_literal('HOST')}:{port.group(1)}/postgres"
    assert doctors == plan.WARM_URL


def test_the_warm_postgres_label_is_not_one_the_reaper_lists_by():
    label = _warm_literal("LABEL")
    assert label != plan.CONTAINER_LABEL
    assert label.partition("=")[0] not in (plan.LABEL, plan.SESSION_LABEL, plan.STARTED_LABEL)
    assert f"label={label}" not in plan.docker_list_argv()


@pytest.mark.parametrize("image", [
    "postgres:16",
    "postgres",
    "postgres:16@sha256:",
    "postgres:16@sha256:" + "a" * 63,
    "postgres:16@sha256:" + "A" * 64,
    "postgres:16@sha512:" + "a" * 64,
    "postgres@sha256:" + "a" * 64 + ":tag",
])
def test_a_ref_without_a_full_sha256_digest_is_not_pinned(image):
    assert not plan.is_digest_pinned(image)


def test_inspect_resolves_the_ref_locally():
    assert plan.docker_inspect_argv(plan.GARAGE_IMAGE) == ["docker", "image", "inspect", "--format", "{{.Id}}", plan.GARAGE_IMAGE]


def test_a_present_digest_pinned_image_skips_the_pull_and_nothing_else_does():
    pinned = plan.FORGEJO_IMAGE
    assert not plan.pull_needed(pinned, present_locally=True)
    assert plan.pull_needed(pinned, present_locally=False)
    assert plan.pull_needed("postgres:16", present_locally=True)  # a tag can move on the registry
    assert plan.pull_needed("postgres:16", present_locally=False)


def test_the_admin_commands_run_as_the_forge_user():
    assert plan.forgejo_user_argv("c1", "pw")[:7] == ["docker", "exec", "--user", plan.FORGEJO_UID, "c1", "forgejo", "admin"]
    token = plan.forgejo_token_argv("c1", "smoke-s1")
    assert token[7:] == ["user", "generate-access-token", "--username", plan.FORGEJO_USER, "--token-name", "smoke-s1",
                         "--scopes", "all", "--raw"]


def test_a_token_is_the_last_hex_line_and_never_echoed():
    assert plan.parse_token("warning: x\n" + "a" * 40 + "\n") == "a" * 40
    with pytest.raises(ValueError) as refused:
        plan.parse_token("secret-looking-but-wrong\n")
    assert "secret-looking" not in str(refused.value)


def test_the_remote_carries_the_token_and_the_env_names_the_server():
    remote = plan.forge_remote_url("http://127.0.0.1:41234", "smoke", "app", "t0k")
    assert remote == "http://smoke:t0k@127.0.0.1:41234/smoke/app.git"
    env = plan.forge_env("http://127.0.0.1:41234", "t0k")
    assert env == {"FORGEJO_BASE_URL": "http://127.0.0.1:41234", "FORGEJO_TOKEN": "t0k"}


def test_repository_names_are_distinct_and_safe():
    first, second = plan.forge_repo_name("smoke/test_a.py::test_x"), plan.forge_repo_name("smoke/test_a.py::test_y")
    assert first != second
    assert all(ch.isalnum() or ch == "-" for ch in first) and first == first.lower()


def test_a_commit_status_is_one_of_the_forge_states():
    assert plan.commit_status_body("success", "ci") == {"state": "success", "context": "ci", "description": "ci: success"}
    with pytest.raises(ValueError):
        plan.commit_status_body("green", "ci")


def test_a_pull_answer_is_read_by_its_shape():
    pull = {"state": "closed", "merged": True, "head": {"ref": "pr/t1", "sha": "b" * 40}, "base": {"ref": "main"}}
    assert plan.pull_summary(pull) == {"state": "closed", "merged": True, "head": "pr/t1", "sha": "b" * 40, "base": "main"}
    assert plan.pull_summary(None) == {}


def test_uv_reads_through_the_callers_cache_and_interpreters():
    assert plan.uv_env("/c/uv", "/d/uv/python") == {"UV_CACHE_DIR": "/c/uv", "UV_PYTHON_INSTALL_DIR": "/d/uv/python"}


def test_the_tree_is_every_listed_file_once():
    assert plan.tree_files("b.py\0a/x.txt\0\0b.py\0") == ["a/x.txt", "b.py"]


def test_a_closed_port_store_keeps_its_credentials_and_database():
    url = "postgresql://postgres:smoke@127.0.0.1:5432/smoke_x?sslmode=disable"
    assert plan.closed_port_url(url, 1) == "postgresql://postgres:smoke@127.0.0.1:1/smoke_x?sslmode=disable"
    assert plan.closed_port_url("postgresql://localhost/db", 9) == "postgresql://127.0.0.1:9/db"


# --- the sandbox object store ---------------------------------------------------------------------------------------


def test_the_object_store_starts_only_where_docker_answers_and_says_what_it_is_for():
    assert plan.container_source("the sandbox object store", "/usr/bin/docker", True, required=False) == plan.StartContainer()
    missing = plan.container_source("the sandbox object store", None, False, required=False)
    assert isinstance(missing, plan.Skip) and "the sandbox object store" in missing.reason
    assert isinstance(plan.container_source("x", None, False, required=True), plan.Fail)


def test_the_garage_container_is_pinned_loopback_only_labelled_and_reads_its_config_read_only():
    argv = plan.garage_run_argv("s1", 1700000000, "/tmp/g/garage.toml")
    assert argv[:4] == ["docker", "run", "--detach", "--rm"]
    assert argv[-1] == plan.GARAGE_IMAGE and "@sha256:" in plan.GARAGE_IMAGE
    assert argv[argv.index("--publish") + 1] == "127.0.0.1::3900"
    labels = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--label"]
    assert labels == [plan.CONTAINER_LABEL, f"{plan.SESSION_LABEL}=s1", f"{plan.STARTED_LABEL}=1700000000"]
    assert argv[argv.index("--volume") + 1] == f"/tmp/g/garage.toml:{plan.GARAGE_CONFIG}:ro"


def test_the_garage_config_is_one_node_with_the_rpc_secret_and_the_s3_port():
    text = plan.garage_config_text("ab" * 32)
    assert f'rpc_secret = "{"ab" * 32}"' in text.splitlines()
    assert "replication_factor = 1" in text.splitlines()
    assert 'api_bind_addr = "[::]:3900"' in text.splitlines()


def test_the_garage_setup_assigns_the_node_then_imports_the_key_and_grants_the_bucket():
    node = "1a1b5ee5d9552abe" + "0" * 48
    argvs = plan.garage_setup_argvs("c1", node, "GK" + "0" * 24, "f" * 64)
    assert [argv[4:6] for argv in argvs] == [
        ["layout", "assign"], ["layout", "apply"], ["key", "import"], ["bucket", "create"], ["bucket", "allow"]]
    assert argvs[0][-1] == "1a1b5ee5d9552abe"
    assert argvs[2][-2:] == ["GK" + "0" * 24, "f" * 64]
    assert all(argv[:4] == ["docker", "exec", "c1", "/garage"] for argv in argvs)


def test_a_node_id_is_read_from_the_line_that_carries_it():
    node = "1a" * 32
    assert plan.parse_node_id(f"INFO connecting\n{node}@127.0.0.1:3901\n") == node
    with pytest.raises(ValueError):
        plan.parse_node_id("INFO nothing here\n")


def test_the_object_store_provider_names_the_credential_variables_never_their_values():
    text = plan.object_store_provider_text("postgresql://127.0.0.1:5432/x", plan.garage_endpoint(41000))
    assert "traces_url: s3://smoke-traces/traces" in text.splitlines()
    assert "  endpoint: http://127.0.0.1:41000" in text.splitlines()
    assert f"  access_key_env: {plan.GARAGE_ACCESS_KEY_ENV}" in text.splitlines()
    assert f"  secret_key_env: {plan.GARAGE_SECRET_KEY_ENV}" in text.splitlines()


def test_the_team_cartridge_extends_base_binds_every_smoke_skill_and_carries_its_checks():
    cart = yaml.safe_load(plan.team_cartridge_text("smoke", "/w", plan.smoke_checks("/h/lane-env.txt")))
    assert (cart["team"], cart["extends"]) == ("smoke", "base")
    assert cart["skills"] == plan.SMOKE_SKILLS
    assert cart["landing_areas"] == {"worktree_root": "/w", "checks": [
        {"name": "note", "cmd": "grep -qx ok notes/t1.txt"},
        {"name": "lane-probe", "cmd": "command -v smoke-lane-probe"},
        {"name": "lane-env", "cmd": """printf '%s\\n%s\\n' "${AGENT_GRAPHS_TRACE_DIR:?}" "$PATH" > /h/lane-env.txt"""}]}


def test_the_docker_endpoint_is_docker_host_when_set_else_the_active_context():
    desktop = "unix:///tmp/desktop-context/docker.sock"
    assert plan.docker_endpoint(None, desktop + "\n") == desktop
    assert plan.docker_endpoint("tcp://127.0.0.1:2375", desktop) == "tcp://127.0.0.1:2375"
    assert plan.docker_endpoint("", desktop) == desktop
    assert plan.docker_endpoint(None, "") is None
    assert plan.docker_endpoint(None, None) is None
    assert plan.DOCKER_CONTEXT_HOST_ARGV == ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]


def test_a_hand_started_harness_gets_the_repo_venv_first_and_the_trace_dir():
    assert plan.lane_env({"PATH": "/a:/b", "X": "1"}, "/r", "/t") == {"PATH": "/r/.venv/bin:/a:/b", "X": "1",
                                                                      "AGENT_GRAPHS_TRACE_DIR": "/t"}


def test_the_lane_env_file_is_read_as_its_two_lines():
    assert plan.lane_env_lines("/runs/x-trace\n/r/.venv/bin:/i/bin\n") == ("/runs/x-trace", "/r/.venv/bin:/i/bin")
    assert plan.lane_env_lines("/only/one\n") is None


def test_the_skill_plugin_holds_a_manifest_and_one_body_per_bound_skill():
    files = plan.skill_plugin_files({"plan": "p:plan", "build": "p:build"})
    assert sorted(files) == [".claude-plugin/plugin.json", "skills/build/SKILL.md", "skills/plan/SKILL.md"]
    assert files[".claude-plugin/plugin.json"] == '{"name": "p"}\n'
    assert files["skills/plan/SKILL.md"].startswith("---\nname: plan\n")
    with pytest.raises(ValueError, match="one plugin"):
        plan.skill_plugin_files({"plan": "p:plan", "build": "q:build"})


def test_a_new_file_patch_adds_one_line():
    patch = plan.new_file_patch("a/b.txt", "ok")
    assert patch.splitlines()[1:] == ["new file mode 100644", "--- /dev/null", "+++ b/a/b.txt", "@@ -0,0 +1 @@", "+ok"]


def test_the_scripted_epic_answers_every_role_the_cartridge_binds_but_the_item_arm():
    answers = plan.scripted_epic_responses("PATCH", ["x.txt"])
    assert set(answers) == set(plan.SMOKE_SKILLS) - {"work_item_arm"}
    assert answers["build"]["patch"] == "PATCH" and answers["build"]["files_touched"] == ["x.txt"]
    assert answers["review_charter"]["verdict"] == "approve"


def test_the_offline_provider_profile_names_the_scripted_runner_and_its_answers():
    profile = yaml.safe_load(plan.scripted_provider_profile_text("postgresql://127.0.0.1/x", "/h/scripted.json"))
    assert profile == {"storage_url": "postgresql://127.0.0.1/x", "runner": "scripted", "scripted": "/h/scripted.json",
                       "tiers": {}, "capabilities": {"tool_use": True}}


QUERY = b'{"query":"\\n\\tquery PullRequestByNumber($owner: String!) {x}","variables":{"repo":"r","owner":"o"}}'


def test_a_proxied_target_and_a_direct_one_have_the_same_path():
    assert plan.gh_path("http://api.github.localhost/repos/o/r?b=2&a=1") == "/repos/o/r?b=2&a=1"
    assert plan.gh_path("/repos/o/r") == "/repos/o/r"


def test_a_rest_request_is_keyed_by_method_path_and_sorted_query():
    assert plan.gh_request_key("GET", "http://api.github.localhost/repos/o/r/runs?per_page=5&branch=main", b"") == (
        "GET /repos/o/r/runs?branch=main&per_page=5"
    )


def test_a_graphql_request_is_keyed_by_operation_and_variables_not_its_text():
    key = plan.gh_request_key("POST", "/graphql", QUERY)
    assert key == 'POST /graphql query PullRequestByNumber {"owner":"o","repo":"r"}'
    reworded = b'{"query":"query PullRequestByNumber($owner: String!) { y z }","variables":{"owner":"o","repo":"r"}}'
    assert plan.gh_request_key("POST", "/graphql", reworded) == key


def test_reads_are_gets_and_graphql_queries_and_everything_else_is_a_write():
    assert not plan.gh_is_write("GET", "/repos/o/r", b"")
    assert not plan.gh_is_write("POST", "/graphql", QUERY)
    assert plan.gh_is_write("POST", "/graphql", b'{"query":"mutation MergePullRequest { x }"}')
    assert plan.gh_is_write("POST", "/graphql", b"not json")
    assert plan.gh_is_write("DELETE", "/repos/o/r/git/refs/heads/b", b"")
    assert plan.gh_is_write("PUT", "/repos/o/r/pulls/1/merge", b"{}")


def test_only_a_branch_deletion_is_probed_for_the_branch_being_gone():
    assert plan.gh_absent_branch_probe("DELETE", "http://api.github.localhost/repos/o/r/git/refs/heads/pr/t1") == (
        "/repos/o/r/git/ref/heads/pr/t1"
    )
    assert plan.gh_absent_branch_probe("GET", "/repos/o/r/git/refs/heads/pr/t1") is None
    assert plan.gh_absent_branch_probe("DELETE", "/repos/o/r/issues/1") is None


def test_every_git_identity_is_scrubbed_and_nothing_else_changes():
    body = {"head_commit": {"author": {"name": "A Person", "email": "a@b.c"}, "message": "m"},
            "actor": {"login": "x", "name": None}, "runs": [{"committer": {"name": "B", "email": "b@c.d", "date": "t"}}]}
    assert plan.gh_scrub(body) == {
        "head_commit": {"author": {"name": "Smoke Test", "email": "smoke@example.invalid"}, "message": "m"},
        "actor": {"login": "x", "name": None},
        "runs": [{"committer": {"name": "Smoke Test", "email": "smoke@example.invalid", "date": "t"}}],
    }


def test_an_exchange_keeps_the_type_and_the_next_page_pointed_at_the_replay():
    headers = {"content-type": "application/json", "Link": '<https://api.github.com/x?page=2>; rel="next"', "X-Other": "1"}
    exchange = plan.gh_exchange("GET /x", 200, headers, '{"a": {"name": "n", "email": "e"}}')
    assert exchange == {"key": "GET /x", "status": 200, "body": '{"a":{"name":"Smoke Test","email":"smoke@example.invalid"}}',
                        "headers": {"Content-Type": "application/json",
                                    "Link": '<http://api.github.localhost/x?page=2>; rel="next"'}}
    assert plan.gh_exchange("GET /y", 404, {}, "not json")["body"] == "not json"


def test_answers_queue_by_key_in_the_order_recorded():
    one, two, other = {"key": "k", "n": 1}, {"key": "k", "n": 2}, {"key": "j", "n": 3}
    assert plan.gh_exchange_queues([one, other, two]) == {"k": [one, two], "j": [other]}


def test_gh_is_sent_to_the_proxy_with_a_placeholder_token_and_a_config_of_its_own():
    env = plan.gh_env("http://127.0.0.1:9", "/s/gh")
    assert (env["GH_HOST"], env["HTTP_PROXY"], env["GH_TOKEN"], env["GH_CONFIG_DIR"]) == (
        "github.localhost", "http://127.0.0.1:9", plan.GH_REPLAY_TOKEN, "/s/gh")
    assert env["HTTPS_PROXY"] == env["https_proxy"] == env["http_proxy"] == "http://127.0.0.1:9"
    assert env["NO_PROXY"] == env["no_proxy"] == ""
    assert plan.gh_remote_url("o/r") == "https://github.localhost/o/r.git"


def test_gh_sends_no_telemetry_and_checks_for_no_update():
    # gh's own switches (`gh help environment`); its telemetry reached the replay as CONNECT cafe.github.com:443 on CI
    env = plan.gh_env("http://127.0.0.1:9", "/s/gh")
    assert (env["GH_TELEMETRY"], env["DO_NOT_TRACK"]) == ("0", "1")
    assert env["GH_NO_UPDATE_NOTIFIER"] == env["GH_NO_EXTENSION_UPDATE_NOTIFIER"] == "1"
    assert plan.gh_recording_name("test_x[a/b]") == "test_x-a-b.json"


def test_a_shard_reads_k_of_n():
    assert plan.parse_shard("2/3") == (2, 3)
    for value in ("", "3", "0/3", "4/3", "a/3", "1/0", "-1/3"):
        with pytest.raises(ValueError, match=plan.SHARD_ENV):
            plan.parse_shard(value)


def test_a_file_weighs_the_test_functions_it_defines():
    source = "def test_a():\n    pass\n\n\nasync def test_b():\n    pass\n\n\nclass TestC:\n    def test_c(self):\n        pass\n\n\ndef helper_test_d():\n    pass\n"
    assert plan.file_weights({"smoke/test_x.py": source, "smoke/test_y.py": ""}) == {"smoke/test_x.py": 3, "smoke/test_y.py": 0}


def test_a_file_weighs_its_recorded_seconds_and_an_unrecorded_one_its_tests_at_the_mean():
    sources = {"smoke/test_a.py": "def test_1(): pass\ndef test_2(): pass\n", "smoke/test_b.py": "def test_1(): pass\n",
               "smoke/test_new.py": "def test_1(): pass\ndef test_2(): pass\ndef test_3(): pass\n"}
    timings = {"smoke/test_a.py": 20.0, "smoke/test_b.py": 4.0, "smoke/test_gone.py": 99.0}
    # 24 s over the 3 recorded test functions is 8 s each, so the new file's 3 weigh 24; a deleted file weighs nothing
    assert plan.file_weights(sources, timings) == {"smoke/test_a.py": 20.0, "smoke/test_b.py": 4.0, "smoke/test_new.py": 24.0}
    # nothing recorded: the test-function count, as before the timings file
    assert plan.file_weights(sources, {}) == {"smoke/test_a.py": 2.0, "smoke/test_b.py": 1.0, "smoke/test_new.py": 3.0}


def test_the_timings_file_reads_seconds_per_file_and_refuses_anything_else():
    assert plan.read_timings('{"smoke/test_a.py": 1.5, "smoke/test_b.py": 0}') == {"smoke/test_a.py": 1.5, "smoke/test_b.py": 0.0}
    for text in ("[]", '{"smoke/test_a.py": -1}', '{"smoke/test_a.py": "3"}', '{"smoke/test_a.py": true}'):
        with pytest.raises(ValueError, match=plan.TIMINGS_FILE):
            plan.read_timings(text)


def test_a_run_s_seconds_sum_per_file_and_rewrite_only_the_files_it_measured():
    durations = [("smoke/test_a.py::test_1", 1.25), ("smoke/test_a.py::test_2[x]", 2.0), ("smoke/test_b.py::test_1", -0.1)]
    measured = plan.file_seconds(durations, deselected=["smoke/test_forge.py::test_1"])
    assert measured == {"smoke/test_a.py": 3.2, "smoke/test_b.py": 0.0, "smoke/test_forge.py": 0.0}
    text = plan.timings_text({"smoke/test_a.py": 9.0, "smoke/test_c.py": 5.0}, {"smoke/test_a.py": 3.2})
    assert plan.read_timings(text) == {"smoke/test_a.py": 3.2, "smoke/test_c.py": 5.0}
    assert text.splitlines()[1:3] == ['"smoke/test_a.py": 3.2,', '"smoke/test_c.py": 5.0']  # one file per line, sorted


def test_a_test_s_worker_and_role_names_carry_its_session_and_creation_time():
    database = plan.database_name("smoke/test_worker_role.py::test_a", SESSION_ID, CREATED)
    worker = plan.worker_name(database)
    assert worker == f"smoke-{SESSION_ID}-{CREATED}-{database.rsplit('_', 1)[-1]}"
    login = plan.LOGIN_PREFIX + worker.replace("-", "_") + "_c3"  # the longest one the tests make
    owner = plan.scoped_name(database, "owner")
    assert len(login) <= 63 and owner == f"smoke_{SESSION_ID}_{CREATED}_owner_{database.rsplit('_', 1)[-1]}"
    assert login.startswith(plan.session_role_prefixes(SESSION_ID)) and owner.startswith(plan.session_role_prefixes(SESSION_ID))
    other = plan.database_name("smoke/test_worker_role.py::test_a", "ba9876543210", CREATED)
    assert plan.worker_name(other) != worker and plan.scoped_name(other, "owner") != owner
    with pytest.raises(ValueError):
        plan.worker_name("smoke_template_0123")


def test_stale_roles_read_a_login_without_its_front_and_put_logins_first():
    now = CREATED + plan.STALE_AFTER_S + 1
    database = plan.database_name("a::b", SESSION_ID, CREATED)
    login = plan.LOGIN_PREFIX + plan.worker_name(database).replace("-", "_")
    owner = plan.scoped_name(database, "owner")
    fresh = plan.scoped_name(plan.database_name("a::b", SESSION_ID, now), "owner")
    assert plan.stale_roles([owner, fresh, login, "cox_worker", "cox_w_laptop"], now) == [login, owner]
    assert plan.stale_roles([owner, login], CREATED + 60) == []


def test_the_template_database_is_one_per_session_and_never_a_test_s():
    other = "ba9876543210"
    template = plan.template_name(SESSION_ID, CREATED)
    assert template.startswith(plan.session_prefix(SESSION_ID)) and len(template) <= 63
    assert template != plan.template_name(other, CREATED)
    assert template not in {plan.database_name(i, SESSION_ID, CREATED) for i in ("a::b", "template", "smoke/test_a.py::test_b")}
    # the reaper reads it like any of the session's databases: kept while young, dropped once a killed session's is old
    assert plan.stale_databases([template], CREATED + 60) == []
    assert plan.stale_databases([template], CREATED + plan.STALE_AFTER_S + 1) == [template]


def test_the_shards_partition_every_file_heaviest_first():
    weights = {"smoke/test_a.py": 12, "smoke/test_b.py": 7, "smoke/test_c.py": 5, "smoke/test_d.py": 1, "smoke/test_e.py": 1}
    shards = plan.shard_files(weights, 3)
    assert shards == (("smoke/test_a.py",), ("smoke/test_b.py",), ("smoke/test_c.py", "smoke/test_d.py", "smoke/test_e.py"))
    assert plan.shard_files(dict(reversed(weights.items())), 3) == shards  # the order the files came in does not matter


def test_a_node_id_splits_into_its_file_and_its_module_level_test():
    assert plan.split_node_id("smoke/test_a.py::test_b") == ("smoke/test_a.py", "test_b")
    for node in ("smoke/test_a.py", "smoke/test_a.py::", "smoke/test_a.py::Class::test_b"):
        with pytest.raises(ValueError):
            plan.split_node_id(node)


def test_callers_of_names_each_module_level_function_that_calls_it():
    source = "def forge():\n    run(plan.start(1))\n\ndef other():\n    start()\n\ndef idle():\n    pass\n"
    assert plan.callers_of(source, "start") == {"forge", "other"}
    assert plan.callers_of(source, "missing") == set()


def test_forge_users_are_the_unmarked_tests_whose_closure_holds_the_forge_fixture():
    closures = {"a::t1": ["sandbox", "forge"], "a::t2": ["sandbox"], "b::t3": ["forge_repo", "forge"]}
    assert plan.forge_users(closures, marked=["b::t3"]) == ["a::t1"]
    assert plan.forge_users(closures, marked=["a::t1", "b::t3"]) == []


def test_the_git_only_lists_cover_the_four_behaviours_once_each():
    named = plan.GIT_ONLY_BEHAVIOURS
    assert {"push after merge", "re-merge", "roll-up", "resume from task commits"} <= set(named)
    assert all(plan.split_node_id(node)[0].startswith("smoke/") for nodes in named.values() for node in nodes)


TEMP_ROOT = "/opt/x/pytest-of-u/pytest-0"
INSTALL_PY = f"{TEMP_ROOT}/install0/.venv/bin/python"


def test_a_worker_run_under_the_temp_root_is_returned_by_pid():
    lines = [f"  412 1 S    {INSTALL_PY} {TEMP_ROOT}/install0/.venv/bin/cox worker run --name w1", "    1 0 Ss   /sbin/init"]
    assert plan.leaked_worker_pids(lines, TEMP_ROOT) == [412]


def test_a_worker_run_outside_the_temp_root_is_not_returned():
    elsewhere = "412 1 S /opt/x/other/bin/python /opt/x/other/bin/cox worker run"
    sibling = f"413 1 S {TEMP_ROOT}2/bin/python {TEMP_ROOT}2/bin/cox worker run"  # shares the root's prefix, not its folder
    assert plan.leaked_worker_pids([elsewhere, sibling], TEMP_ROOT) == []


def test_an_unrelated_process_under_the_temp_root_is_not_returned():
    lines = [f"500 1 S {INSTALL_PY} -m pytest smoke", f"501 1 S sleep 600 {TEMP_ROOT}/x", f"502 1 S {INSTALL_PY} -c print('worker')"]
    assert plan.leaked_worker_pids(lines, TEMP_ROOT) == []


def test_a_stopped_worker_run_is_returned():
    line = f"731 1 Ts   {INSTALL_PY} {TEMP_ROOT}/install0/.venv/bin/cox worker run"
    assert plan.leaked_worker_pids([line], TEMP_ROOT) == [731]


def test_an_empty_listing_and_blank_lines_return_nothing():
    assert plan.leaked_worker_pids([], TEMP_ROOT) == []
    assert plan.leaked_worker_pids(["", "   "], TEMP_ROOT) == []


LANES = "/opt/x/T"
LANE_A = f"{LANES}/lane-2a2e0afcec10/pytest-tmp/d140c6af6434/pytest-of-u/pytest-5"
LANE_B = f"{LANES}/lane-77aa01bc93de/pytest-tmp/0b5e3c1f2a47/pytest-of-u/pytest-0"


def _worker(root: str) -> str:
    return f"{root}/install0/.venv/bin/python {root}/install0/.venv/bin/cox worker run --name w"


def _orphans(lines: list[str], user: str = "u") -> list[int]:
    return plan.orphan_worker_pids(lines, LANES, user, "lane-", "pytest-tmp")


def test_orphaned_workers_under_any_lane_root_are_returned_and_a_live_sessions_worker_is_not():
    lines = [
        "    1     0 Ss   /sbin/launchd",
        f"  412     1 Ts   {_worker(LANE_A)}",  # left by one lane run, stopped
        f"  413     1 S    {_worker(LANE_B)}",  # left by another run's phase and task
        f" 4321   900 S    {LANE_B}/install0/.venv/bin/python -m pytest smoke",  # a live smoke session
        f"  414  4321 S    {_worker(LANE_B)}",  # its own worker: not an orphan
        "  415     1 S    /opt/x/tools/coxswain/bin/python /opt/x/bin/cox worker run --lanes 1",  # the launchd worker
    ]
    assert _orphans(lines) == [412, 413]


def test_a_worker_whose_parent_is_a_subreaper_is_an_orphan_and_one_under_a_python_parent_is_not():
    lines = [
        " 1803     1 Ss   /usr/lib/systemd/systemd --user",
        f"  512  1803 S    {_worker(LANE_A)}",
        "  600     1 S    /opt/x/py/bin/python3.12 -c exec(sys.stdin.readline())",  # an xdist worker
        f"  513   600 S    {_worker(LANE_A)}",
    ]
    assert _orphans(lines) == [512]


def test_a_hand_runs_pytest_root_counts_and_another_users_or_a_look_alike_root_does_not():
    hand = f"{LANES}/pytest-of-u/pytest-3"
    lines = [
        f"612 1 S {_worker(hand)}",
        f"613 1 S {_worker(LANE_A.replace('pytest-of-u', 'pytest-of-v'))}",  # another user's root
        f"614 1 S {_worker(LANES + '/lane-x/pytest-tmp/d140c6af6434/pytest-of-u/pytest-1')}",  # not a digest
        f"615 1 S {_worker('/opt/y/T/pytest-of-u/pytest-2')}",  # another temp root
    ]
    assert _orphans(lines) == [612]
    assert _orphans(lines, user="v") == [613]


def test_a_worker_run_after_a_macos_length_path_still_matches():
    lines = [f"812 1 Ts {_worker('/private/var/folders/xx/yyyy/T' + LANE_A.removeprefix(LANES))}"]
    assert len(lines[0]) > 190
    assert plan.orphan_worker_pids(lines, "/private/var/folders/xx/yyyy/T", "u", "lane-", "pytest-tmp") == [812]

