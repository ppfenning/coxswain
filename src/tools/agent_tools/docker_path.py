"""Docker Desktop's CLI directory on macOS PATH.

The launchd agents run with the install-time shell PATH, which on macOS often omits Docker Desktop's CLI folder
(`/Applications/Docker.app/Contents/Resources/bin` or `~/.docker/bin`) when Docker Desktop was installed outside
`/usr/local/bin`. The pure helpers choose at most one directory to append on darwin; the thin edge checks disk.
"""

from __future__ import annotations

import os
import posixpath
from collections.abc import Collection
from pathlib import Path

DOCKER_APP_BIN = "/Applications/Docker.app/Contents/Resources/bin"


def candidates(home: str) -> tuple[str, ...]:
    """Docker Desktop's macOS CLI directories in lookup order: app bundle first, then `<home>/.docker/bin`."""
    return (DOCKER_APP_BIN, posixpath.join(home, ".docker", "bin")) if home else (DOCKER_APP_BIN,)


def extra_dir(platform: str, home: str, path: str, dirs_with_docker: Collection[str]) -> str | None:
    """Pure. The Docker Desktop directory to append to `path` on darwin, else None.

    Returns None when `platform` is not `darwin`, when an entry already on `path` holds `docker` (`dirs_with_docker`),
    or when neither candidate directory holds `docker`."""
    if platform != "darwin":
        return None
    present = frozenset(dirs_with_docker)
    if any(entry in present for entry in path.split(":") if entry):
        return None
    return next((directory for directory in candidates(home) if directory in present), None)


def append_dir(path: str, directory: str | None) -> str:
    """Pure. `path` with `directory` appended once at the end, or unchanged when absent or already present."""
    if not directory or directory in [entry for entry in path.split(":") if entry]:
        return path
    return f"{path}:{directory}" if path else directory


def _has_docker(directory: str) -> bool:
    executable = os.path.join(directory, "docker")
    return os.path.isfile(executable) and os.access(executable, os.X_OK)


def dirs_with_docker(platform: str, home: str | Path, path: str) -> tuple[str, ...]:
    """Edge. Each directory from `path` or Docker Desktop's macOS candidates holding an executable `docker`."""
    if platform != "darwin":
        return ()
    entries = dict.fromkeys([*(entry for entry in path.split(":") if entry), *candidates(str(home))])
    return tuple(directory for directory in entries if _has_docker(directory))


def path_with_docker(path: str, platform: str, home: str | Path) -> str:
    """Edge. On darwin, append the Docker Desktop CLI directory to `path` when `docker` is not already on `path`."""
    if platform != "darwin":
        return path
    return append_dir(path, extra_dir(platform, str(home), path, dirs_with_docker(platform, home, path)))
