"""Owner-only recovery into a new database on a separate, peer-authenticated cluster."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import sys

from database import BACKUPS, digest, counts
from run import PATH, require


def restore(name, socket):
    import psycopg2
    require(re.fullmatch(r"logs_stage1_\d{8}_\d{6}", name), "archive-name")
    directory = Path(socket)
    require(directory.is_absolute() and stat.S_ISSOCK((directory / ".s.PGSQL.55432").stat().st_mode),
            "isolated-socket")
    dest = BACKUPS / name
    archive = dest / "database.dump"
    require(digest(archive) == (dest / "sha256").read_text(), "archive-changed")
    expected = {host: tuple(row) for host, row in json.loads((dest / "counts.json").read_bytes()).items()}
    dbname = name + "_recovery"
    env = dict(PATH=PATH, PGHOST=str(directory), PGPORT="55432")
    for command in (["createdb", "--no-password", "--template=template0", dbname],
                    ["pg_restore", "--no-password", "--exit-on-error", "--no-owner", "--no-privileges",
                     "--dbname", dbname, archive]):
        sp.run(command, env=env, check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    os.environ.clear()
    os.environ.update(env)
    conn = psycopg2.connect(dbname=dbname, connect_timeout=10)
    conn.set_session(readonly=True)
    with conn, conn.cursor() as cur:
        require(counts(cur) == expected, "restored-counts")
    print("verified isolated database", dbname)


if __name__ == "__main__":
    try:
        restore(*sys.argv[1:])
    except Exception as error:
        sys.exit("STOP " + type(error).__name__)
