"""`cox worker service`: write or show the systemd user unit or launchd agent that keeps `cox worker run` alive.

The sibling of the lander's installer (`lander_cli.cmd_service`). The text builders are pure; `cmd_service` is the one
edge. It never runs the service manager: it prints the lines the operator runs to load and enable the file.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path, PurePath
from xml.sax.saxutils import escape

from agent_tools import chair_service, unit_env, unit_tmpdir

UNIT_NAME = "coxswain-worker.service"
PLIST_LABEL = "coxswain-worker"
PLIST_NAME = "coxswain-worker.plist"
STOP_TIMEOUT_S = 300  # a lane releases its claim on a stop; the default 90 seconds would kill it first
RESTART_SEC = 30


def unit_path[Home: PurePath](home: Home) -> Home:
    return home / ".config/systemd/user" / UNIT_NAME


def plist_path[Home: PurePath](home: Home) -> Home:
    return home / "Library/LaunchAgents" / PLIST_NAME


def service_file[Home: PurePath](platform: str, home: Home) -> Home | None:
    """Where the worker's service file goes on `platform`; None where no service manager is supported."""
    if platform == "linux":
        return unit_path(home)
    if platform == "darwin":
        return plist_path(home)
    return None


def run_arguments(
    cox: str, profile: str, lanes: int | None, name: str | None, capabilities: Sequence[str] | None,
) -> list[str]:
    """The `worker run` argv. `--lanes`, `--name` and each `--capability` follow only when given, in that order."""
    return [
        cox, "worker", "run", "--profile", profile,
        *([] if lanes is None else ["--lanes", str(lanes)]),
        *([] if name is None else ["--name", name]),
        *(token for capability in capabilities or () for token in ("--capability", capability)),
    ]


def unit_text(arguments: Sequence[str], workspace_dir: str, path: str | None, environment_file: str | None,
              tmpdir: str | None) -> str:
    """The user unit. `EnvironmentFile=-` keeps a missing file from failing it; `tmpdir` is the lane TMPDIR
    (`unit_tmpdir`), last in [Service] as the chair's and the lander's are."""
    lines = [
        "[Unit]",
        "Description=Coxswain worker: claims ready phases and runs them on this machine",
        "",
        "[Service]",
        f"ExecStart={' '.join(arguments)}",
        f"WorkingDirectory={workspace_dir}",
        *([f"Environment=PATH={path}"] if path is not None else []),
        *([unit_env.environment_file_line(environment_file)] if environment_file is not None else []),
        "Restart=on-failure",
        f"RestartSec={RESTART_SEC}",
        f"TimeoutStopSec={STOP_TIMEOUT_S}",
        *unit_tmpdir.service_lines(tmpdir),
        "",
        "[Install]",
        "WantedBy=default.target",
    ]
    return "\n".join(lines) + "\n"


def plist_text(arguments: Sequence[str], workspace_dir: str, path: str, environment_file: str | None,
               tmpdir: str | None) -> str:
    """The launchd agent: the unit's settings as a plist. KeepAlive restarts it on any exit; every value is XML-escaped;
    the agent sources `environment_file` at each launch."""
    program = chair_service.program_arguments(environment_file, list(arguments))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
        '<plist version="1.0">',
        "<dict>",
        "  <key>Label</key>",
        f"  <string>{escape(PLIST_LABEL)}</string>",
        "  <key>ProgramArguments</key>",
        "  <array>",
        *(f"    <string>{escape(argument)}</string>" for argument in program),
        "  </array>",
        "  <key>RunAtLoad</key>",
        "  <true/>",
        "  <key>KeepAlive</key>",
        "  <true/>",
        "  <key>ExitTimeOut</key>",
        f"  <integer>{STOP_TIMEOUT_S}</integer>",
        "  <key>ThrottleInterval</key>",
        f"  <integer>{RESTART_SEC}</integer>",
        "  <key>WorkingDirectory</key>",
        f"  <string>{escape(workspace_dir)}</string>",
        *chair_service.environment_variable_lines(path, tmpdir),
        "</dict>",
        "</plist>",
    ]
    return "\n".join(lines) + "\n"


def enable_lines(platform: str, path: PurePath, uid: int) -> list[str]:
    """The lines the operator runs to load and enable the file just written."""
    if platform == "darwin":
        return [f"launchctl bootstrap gui/{uid} {path}"]
    return ["systemctl --user daemon-reload", f"systemctl --user enable --now {UNIT_NAME}"]


def cmd_service(a: argparse.Namespace) -> int:
    """Writes or shows the service file. Never runs systemctl or launchctl: it prints the lines to run."""
    from agent_tools import cli

    target = service_file(sys.platform, Path.home())
    if target is None:
        print(f"worker service: no service manager is supported on {sys.platform}")
        return 2
    if not a.install:
        text = cli._read_text_or_none(target)
        print(f"no unit at {target}" if text is None else text, end="" if text else "\n")
        return 0
    odd = unit_env.unsafe_values({
        **({"--name": a.name} if a.name else {}),
        **{f"--capability {n}": value for n, value in enumerate(a.capability or (), start=1)},
    })
    if odd:
        print(f"worker service: systemd would split or expand {', '.join(odd)}; use only letters, digits and . _ @ + : , / = -")
        return 2
    if shutil.which("cox") is None:
        print("worker service: cox is not on PATH")
        return 2
    env_file = cli._chair_service_environment_file(a)
    resolved = cli._chair_unit_inputs("worker", env_file, cli._profile_path(a))
    if isinstance(resolved, cli._ChairUnitRefusal):
        print(resolved.message)
        return 2
    arguments = run_arguments(resolved.cox, resolved.profile, a.lanes, a.name or None, a.capability)
    if sys.platform == "darwin":
        text = plist_text(arguments, resolved.workspace_dir, resolved.path, env_file, resolved.tmpdir)
        cli._make_agent_tmpdir(text)  # launchd has no ExecStartPre to make the lane TMPDIR
    else:
        text = unit_text(arguments, resolved.workspace_dir, resolved.path, env_file, resolved.tmpdir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(target)
    print("\n".join(enable_lines(sys.platform, target, os.getuid())))
    return 0
