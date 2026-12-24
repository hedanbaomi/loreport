"""Run inside the active container, streaming a checked SQLite snapshot to the host."""
import sqlite3
import shutil
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

with TemporaryDirectory() as work:
    path = Path(work) / "backup.sqlite3"
    with closing(sqlite3.connect("file:/app/data/byoh.sqlite3?mode=ro", uri=True)) as live:
        with closing(sqlite3.connect(path)) as snap:
            live.backup(snap)
            snap.execute("PRAGMA journal_mode=DELETE")
            if snap.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("数据库快照未通过完整性检查")
    with path.open("rb") as stream:
        shutil.copyfileobj(stream, sys.stdout.buffer)
    sys.stdout.buffer.flush()
