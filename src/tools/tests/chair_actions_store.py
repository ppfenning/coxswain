"""One real sqlite `chair_actions` store for the tests of its readers: no patched reader, the real windowed query."""
import json
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path

_COLUMNS = ("ts", "kind", "target", "status")


def chair_actions_store(runs_dir: Path, rows: Sequence[Mapping[str, object]]) -> Path:
    """`runs_dir`/cox.db with a chair_actions table of `rows`. Each row gives `ts` and `kind`, and may give `target` and
    `status`; every other key, with `kind`, goes into its `action_json`. Returns `runs_dir`."""
    runs_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(runs_dir / "cox.db")
    with conn:
        conn.execute("CREATE TABLE chair_actions (ts TEXT, kind TEXT, target TEXT, status TEXT, action_json TEXT)")
        conn.executemany(
            "INSERT INTO chair_actions VALUES (?, ?, ?, ?, ?)",
            [
                (*(row.get(c) for c in _COLUMNS),
                 json.dumps({"kind": row.get("kind"), **{k: v for k, v in row.items() if k not in _COLUMNS}}))
                for row in rows
            ],
        )
    conn.close()
    return runs_dir
