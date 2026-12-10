"""Whether the chair pulls issues on its own: the team cartridge's `intake.pull` and `intake.pull_label`.

Pure. `on` is today's behaviour, `off` never plans a pull, and `explicit` pulls only the issues carrying the label,
filed as drafts. A cartridge that cannot be resolved counts as off, so a broken cartridge never imports issues
unattended; `repo_map` plays no part here, so it never enables pulling.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from core.jsontypes import is_mapping

PullMode = Literal["off", "on", "explicit"]


@dataclass(frozen=True)
class PullPolicy:
    mode: PullMode
    label: str = ""  # set only under explicit: the label an issue must carry to be pulled


ON = PullPolicy("on")
OFF = PullPolicy("off")


def resolve_pull_policy(cartridge: Mapping[str, object], error: str | None) -> PullPolicy:
    """The pull policy of a resolved cartridge, or of `error` when it could not be resolved.

    An `intake` that is absent, or the older list of intake sources, reads as on, as does an empty cartridge from a
    profile naming no team. An unknown mode, or explicit with a blank label, reads as off."""
    if error is not None:
        return OFF
    intake = cartridge.get("intake")
    if not is_mapping(intake):
        return ON
    mode, label = intake.get("pull", "on"), intake.get("pull_label")
    if mode == "on":
        return ON
    if mode == "explicit" and isinstance(label, str) and label.strip():
        return PullPolicy("explicit", label.strip())
    return OFF
