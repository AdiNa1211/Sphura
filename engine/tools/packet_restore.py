"""Put the SPHURA library back exactly as `packet_render.py` found it.

- every involved project's `renders` folder: the run's fresh folder is discarded
  and the swapped-aside `renders.packetbak` takes its place again
- the database: the pre-run snapshot replaces whatever the run wrote

Run this only after packet_render.py has exited.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
from pathlib import Path

DATA_DIR = Path(r"C:\Users\adity\AppData\Local\SPHURA")
DB = DATA_DIR / "sphura.db"
PROJECTS = (
    "8daa74f3f52d49d8a011a742cdd43867",
    "a20f84ab8bd841f1bcb0512d916181ee",
    "dc0f825868834209a4c7c9468411918a",
)
SNAPSHOT = Path(r"C:\Users\adity\AppData\Local\Temp\opencode\sphura.db.packet-snapshot")
MARKER = Path(r"C:\Users\adity\AppData\Local\Temp\opencode\packet-needs-restore.txt")


def main() -> int:
    if not MARKER.is_file() and not SNAPSHOT.is_file():
        print("nothing to restore (no marker, no snapshot)")
        return 0

    for pid in PROJECTS:
        root = DATA_DIR / "workspace" / "projects" / pid
        for kind in ("renders", "tmp"):
            live, bak = root / kind, root / f"{kind}.packetbak"
            if live.is_dir():
                shutil.rmtree(live)
            if bak.is_dir():
                bak.rename(live)
                print(f"restored {kind}: {pid[:8]} ({len(list(live.glob('*')))} entries)")
            elif kind == "renders":
                print(f"no backup for renders of {pid[:8]} (folder did not exist before)")

    if not SNAPSHOT.is_file():
        raise SystemExit(f"snapshot missing: {SNAPSHOT}; database NOT restored")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(DB) + suffix)
        if p.is_file():
            p.unlink()
    shutil.copy2(SNAPSHOT, DB)
    print("database restored from snapshot")

    # sanity: the library must look like it did before the run
    conn = sqlite3.connect(DB)
    clips = conn.execute("select count(*) from clips").fetchone()[0]
    jobs = conn.execute(
        "select count(*) from jobs where created_at > datetime('now', '-1 day')"
    ).fetchone()[0]
    conn.close()
    print(f"clips in db: {clips} (expected 117); recent jobs: {jobs}")
    if clips != 117:
        raise SystemExit("clip count mismatch - inspect before continuing")

    if MARKER.is_file():
        MARKER.unlink()
    print("library restored")
    return 0


if __name__ == "__main__":
    sys.exit(main())
