"""Create an online SQLite backup and verify an isolated restore."""
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def copy(source, destination):
    if destination.exists():
        raise SystemExit("Destination already exists")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as origin:
        with closing(sqlite3.connect(destination)) as target:
            origin.backup(target)
            if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SystemExit("Backup integrity check failed")
            if target.execute("PRAGMA foreign_key_check").fetchone():
                raise SystemExit("Backup foreign key check failed")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("Usage: backup.py SOURCE BACKUP ISOLATED_RESTORE")
    source, backup, restored = map(Path, sys.argv[1:])
    copy(source, backup)
    copy(backup, restored)
    print("Online backup and isolated restore integrity checks passed")
