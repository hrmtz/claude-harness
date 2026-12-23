"""Run from run.py in the ingestion venv. All diagnostics are content-free."""
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time

from run import CONF, HERE, HIPPO, HOME, PATH, STAGE, identity, require

STATE = HOME / ".local/state/hippocampus/session-fetch"
LOCK = Path("/tmp/hippocampus_ingest.lock")
BACKUPS = HOME / "sanada_backup_persistent"
FETCH = STAGE / "scripts/session_fetch.py"
COUNT_SQL = """
    SELECT c.source_host, count(DISTINCT c.conv_id), count(m.id),
           count(DISTINCT c.conv_id) FILTER (WHERE c.project_slug = '__excluded__'),
           count(m.id) FILTER (WHERE m.dense IS NULL),
           count(DISTINCT c.conv_id) FILTER (WHERE c.project_slug IS NULL)
    FROM personal.conversations c LEFT JOIN personal.messages m USING (conv_id)
    WHERE c.source_host IN ('chichibu', 'yoichi', 'laddie')
    GROUP BY c.source_host
"""


def counts(cur):
    cur.execute(COUNT_SQL)
    totals = dict.fromkeys(("chichibu", "yoichi", "laddie"), (0,) * 5)
    for host, *row in cur.fetchall():
        totals[host] = tuple(row)
    for host, (convs, msgs, excluded, missing, slugs) in totals.items():
        print(f"source_host={host} conversations={convs} messages={msgs} excluded={excluded} "
              f"no_dense={missing} no_slug={slugs}", flush=True)
        if host != "chichibu":
            require(not missing and not slugs, "incomplete-rows")
    cur.execute("""
        SELECT count(*) FROM personal.conversations
        WHERE (starts_with(conv_id, 'fleet1:') AND
               (source_host IS NULL OR source_host NOT IN ('yoichi', 'laddie')))
           OR (source_host IN ('yoichi', 'laddie') AND
               NOT starts_with(conv_id, 'fleet1:' || source_host || ':' || platform || ':'))
    """)
    require(cur.fetchone()[0] == 0, "source-host")
    cur.execute("""
        SELECT count(*) FROM personal.messages m LEFT JOIN personal.conversations c USING (conv_id)
        WHERE starts_with(m.conv_id, 'fleet1:') AND c.conv_id IS NULL
    """)
    require(cur.fetchone()[0] == 0, "orphan")
    return totals


def read_counts(conn):
    with conn, conn.cursor() as cur:
        return counts(cur)


def prefixes(cur, fetch, seed):
    if seed:
        recovery_point()
        cur.execute("SET LOCAL lock_timeout = '5s'")
        cur.execute("LOCK TABLE personal.conversation_inject_excluded_paths IN SHARE ROW EXCLUSIVE MODE")
    old = fetch.load_excluded_prefixes(cur, require_mac=False)
    homes = [p for p in old if p.startswith("/home/")]
    require(homes and all(p.startswith(str(HOME) + "/") for p in homes), "home-account")
    others = [p for p in old if not p.startswith(("/home/", f"/Users/{HOME.name}/"))]
    print(f"home={len(homes)} other={len(others)}")
    require(not others, "review-other-prefixes")
    if seed:
        cur.execute("""
            INSERT INTO personal.conversation_inject_excluded_paths (path_prefix, reason)
            SELECT '/Users/' || substr(path_prefix, 7), 'Stage 1 Mac mirror'
            FROM personal.conversation_inject_excluded_paths WHERE starts_with(path_prefix, '/home/')
            ON CONFLICT (path_prefix) DO NOTHING
        """)
        print(f"inserted={cur.rowcount}")
    actual = fetch.load_excluded_prefixes(cur, require_mac=True)
    mirror = homes[0].replace("/home/", "/Users/", 1)

    class MissingMirror:
        def execute(self, sql):
            cur.execute(sql)

        def fetchall(self):
            return [row for row in cur.fetchall() if row[0] != mirror]

    try:
        fetch.load_excluded_prefixes(MissingMirror(), require_mac=True)
    except ValueError:
        print(f"mirrors={len(homes)} missing=0 negative=rejected")
    else:
        require(False, "missing-mirror-accepted")
    return actual


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def recovery_point():
    marker = CONF / "snapshot"
    require(marker.is_file(), "recovery-point")
    dest = BACKUPS / marker.read_text()
    require((dest / "sha256").read_text() == digest(dest / "database.dump"), "recovery-point")
    return dest


def snapshot(cur, dsn):
    from psycopg2.extensions import parse_dsn
    totals = counts(cur)
    require(not totals["yoichi"][0] and not totals["laddie"][0], "prior-mac-import")
    require(not STATE.is_symlink() and not any(STATE.glob("*.json")), "prior-checkpoint")
    require(not (CONF / "snapshot").exists(), "prior-snapshot")
    dest = BACKUPS / time.strftime("logs_stage1_%Y%m%d_%H%M%S")
    dest.mkdir(mode=0o700, parents=True)
    cur.execute("SELECT pg_database_size(current_database()), pg_export_snapshot()")
    size, token = cur.fetchone()
    require(shutil.disk_usage(dest).free >= size * 1.5, "snapshot-space")
    settings = parse_dsn(dsn)
    require(settings.keys() <= set("host hostaddr port dbname user password sslmode sslrootcert sslcert "
                                   "sslkey connect_timeout application_name options channel_binding".split())
            and settings.get("dbname"), "dsn")
    names = {"dbname": "PGDATABASE", "application_name": "PGAPPNAME", "channel_binding": "PGCHANNELBINDING"}
    env = {names.get(k, "PG" + k.upper()): v for k, v in settings.items()}
    env["PATH"] = PATH
    archive = dest / "database.dump"
    sp.run(["pg_dump", "--no-password", "--format=custom", "--snapshot", token, "--file", archive],
           env=env, stdout=sp.DEVNULL, stderr=sp.DEVNULL, check=True)
    listing = sp.check_output(["pg_restore", "--list", archive], env={"PATH": PATH}, stderr=sp.DEVNULL)
    for table in ("conversations", "messages", "conversation_inject_excluded_paths"):
        require(f"TABLE DATA personal {table} ".encode() in listing, "incomplete-archive")
    sp.run(["pg_restore", "--file=/dev/null", archive], env={"PATH": PATH},
           stdout=sp.DEVNULL, stderr=sp.DEVNULL, check=True)
    (dest / "sha256").write_text(digest(archive))
    (dest / "counts.json").write_text(json.dumps(totals))
    with (CONF / "snapshot").open("x") as marker:
        marker.write(dest.name)
    print("validated", dest.name, "bytes", archive.stat().st_size, flush=True)


def run_fetch(fetch, smoke):
    args = ["yoichi", "claude", "--smoke"] if smoke else ["--all"]
    start = time.monotonic()
    proc = sp.run([sys.executable, FETCH, *args], cwd=HIPPO, capture_output=True, text=True)
    expected = {("yoichi", "claude")} if smoke else {(h, s) for h in fetch.HOSTS for s in fetch.SOURCES}
    staged = 0
    for line in proc.stdout.splitlines():
        match = re.fullmatch(r"backup host=(\w+) source=(\w+) staged=(\d+) pending=(\d+) failed=(\d+)", line)
        require(match and (match[1], match[2]) in expected, "fetch-result")
        print(line, flush=True)
        expected.remove((match[1], match[2]))
        require(match[4] == match[5] == "0", "incomplete")
        staged += int(match[3])
    print(f"elapsed_seconds={time.monotonic() - start:.1f}", flush=True)
    require(proc.returncode == 0 and not expected and not any(STATE.glob("stage-*")), "fetch")
    return staged


def replay_one(fetch, conn):
    """A second --smoke would take the next changed primary instead."""
    from hippocampus.parsers.claude_session_parser import extract_cwd_from_jsonl
    checkpoint = json.loads((STATE / "yoichi-claude.json").read_bytes())
    require(len(checkpoint) == 1, "smoke-checkpoint")
    path, = checkpoint
    remote = fetch.REMOTE + "/yoichi/claude"
    env = {k: os.environ[k] for k in ("HOME", "PATH")}
    stamp = fetch.inventory(remote, env)[path]
    require(checkpoint[path] == {"stamp": stamp} and re.fullmatch(fetch.SOURCES["claude"][3], path),
            "changed-smoke")
    with fetch.preflight() as key, tempfile.TemporaryDirectory(dir=STATE, prefix="stage-") as tmp:
        stage = Path(tmp)
        file = stage / "projects" / path
        fetch.restore(remote, path, stamp, file, stage, key, env, {}, sidecar=False)
        cwd = extract_cwd_from_jsonl(file)
        with conn, conn.cursor() as cur:
            policy = fetch.load_excluded_prefixes(cur, require_mac=True)
            excluded = bool(cwd and (cwd.rstrip("/") + "/").startswith(policy))
            cur.execute("""
                SELECT project_slug = '__excluded__',
                       EXISTS (SELECT 1 FROM personal.messages m WHERE m.conv_id = c.conv_id
                               AND m.fts @@ plainto_tsquery('simple', (tsvector_to_array(m.fts))[1]))
                FROM personal.conversations c WHERE source_host='yoichi' AND conv_id=%s
            """, ("fleet1:yoichi:claude_code:" + file.stem,))
            require(cur.fetchone() == (excluded, True), "smoke-slug-or-search")
        fetch.ingest("yoichi", "claude", stage)


def check_config():
    from hippocampus.config import Settings
    from hippocampus.embed.client import EmbedClient
    require(Path.cwd().samefile(HIPPO), "ingest-cwd")
    require(os.environ.get("BGE_EMBED_URL") and os.environ.get("BGE_EMBED_TOKEN")
            and os.environ.get("CF_ANTHROPIC_API_KEY"), "provider")
    # The CLI loads its cwd defaults after staging. Keep them out of the fetcher's environment.
    env = os.environ.copy()
    try:
        settings = Settings.load()
        require(EmbedClient().is_remote, "provider")
        print(f"cwd=repo embed=http multiuser={int(settings.multiuser)}", flush=True)
    finally:
        os.environ.clear()
        os.environ.update(env)


def ingest(fetch, conn, smoke):
    dest = recovery_point()
    before = read_counts(conn)
    if smoke:
        require(before["yoichi"][0] == before["laddie"][0] == 0 and
                not any(STATE.glob("*.json")), "smoke-not-fresh")
    else:
        require(before["yoichi"][0] == 1 and before["laddie"][0] == 0 and
                (dest / "smoke-ok").exists(), "smoke-required")
    check_config()
    staged = run_fetch(fetch, smoke)
    after = read_counts(conn)
    require(before["chichibu"] == after["chichibu"], "local-growth")
    if smoke:
        require(staged == 1 and after["yoichi"][0] == 1 and after["yoichi"][1] > 0 and
                after["laddie"] == before["laddie"], "smoke-counts")
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            replay_one(fetch, conn)
    else:
        require(all(after[h][0] and after[h][1] for h in fetch.HOSTS), "missing-host")
        require(run_fetch(fetch, False) == 0, "replay-staged")
    require(read_counts(conn) == after and not any(STATE.glob("stage-*")), "replay-growth")
    (dest / ("smoke-ok" if smoke else "full-ok")).touch(exist_ok=False)
    print("replay=growth-zero")


def main(action, started=None):
    os.umask(0o077)
    os.chdir(HIPPO)
    os.environ["PATH"] = f"{HERE}/bin:{PATH}"
    os.environ["HF_HOME"] = os.environ.get("HF_HOME") or str(HOME / ".hf_cache")
    if action in ("gate", "smoke", "full", "cron"):
        identity()
    sys.path.insert(0, str(FETCH.parent))
    import session_fetch as fetch
    import psycopg2
    require(Path(fetch.__file__).resolve() == FETCH.resolve() and Path(fetch.SRC) == STAGE.resolve() / "src",
            "fetch-worktree")
    require(fetch.REMOTE == json.loads((CONF / "profile.json").read_text())["base"], "destination")
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("ingest-lock=acquired", flush=True)
        if action == "cron":
            check_config()
            os.environ["HIPPOCAMPUS_MAC_INGEST"] = "1"
            Path(started).touch(exist_ok=False)
            sp.run([sys.executable, FETCH, "--all"], cwd=HIPPO, check=True)
            return
        with closing(psycopg2.connect(os.environ["PG_URL"], connect_timeout=10)) as conn:
            conn.set_session(readonly=action != "seed", isolation_level="REPEATABLE READ")
            if action in ("seed", "gate"):
                with conn, conn.cursor() as cur:
                    prefixes(cur, fetch, action == "seed")
                if action == "gate":
                    with fetch.preflight():
                        print("preflight=ok")
            elif action == "snapshot":
                with conn, conn.cursor() as cur:
                    snapshot(cur, os.environ["PG_URL"])
            elif action == "counts":
                read_counts(conn)
            elif action in ("smoke", "full"):
                ingest(fetch, conn, action == "smoke")
            else:
                require(False, "action")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as error:
        sys.exit("STOP " + type(error).__name__)
