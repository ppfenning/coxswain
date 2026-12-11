"""Edge: turn termination signals into KeyboardInterrupt for a span of work, so its `finally` runs, then put them back.

Kept apart from chair_run so `cox worker restart` can use it without importing the chair.
"""

from __future__ import annotations

import signal
from collections.abc import Callable


def sigterm_as_interrupt(signals: tuple[int, ...] = (signal.SIGTERM,)) -> Callable[[], object]:
    """Edge. Each of `signals` raises KeyboardInterrupt in the main thread; the callable returned puts the old handlers
    back."""
    try:
        previous = [(sig, signal.signal(sig, signal.default_int_handler)) for sig in signals]
    except ValueError:  # signal handlers can only be set from the main thread
        return lambda: None

    def restore() -> None:
        for sig, handler in previous:
            signal.signal(sig, handler if handler is not None else signal.SIG_DFL)

    return restore
