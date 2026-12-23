"""Run only via database.py under the ingest lock and window timeout."""
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess as sp
import tempfile

from database import STATE, bound, counts, dump, exclusion_state, topic_state
from run import CONF, HOME, PATH, require, restore_receipt

if __name__ == "__main__":
    raise SystemExit("STOP use-run-wrapper")

SOCKET = HOME / ".local/state/stage1-restore"
FLEET = """source_host IN ('yoichi', 'laddie')
           AND starts_with(conv_id, 'fleet1:' || source_host || ':' || platform || ':')"""
PROBE = "fleet1:yoichi:claude_code:00000000-0000-4000-8000-000000000000"


def reverse(cur, dest, inserted, *, apply):
    """Only zero-baseline fleet rows and the exact seed ledger belong to this rollout."""
    reason = "Stage 1 Mac mirror " + dest.name
    require(topic_state(cur) == (dest / "topics").read_text(), "reconcile-derived")
    cur.execute("""
        SELECT path_prefix, extract(epoch FROM added_at)::text
        FROM personal.conversation_inject_excluded_paths WHERE reason = %s
    """, (reason,))
    require(sorted(cur.fetchall()) == sorted(map(tuple, inserted)), "mirror-drift")
    cur.execute(f"SELECT conv_id FROM personal.conversations WHERE {FLEET} ORDER BY conv_id")
    ids = [row[0] for row in cur.fetchall()]
    cur.execute("SELECT count(*) FROM personal.messages WHERE conv_id = ANY(%s)", (ids,))
    messages = cur.fetchone()[0]
    # Rollups live on conversations. Segments and per-conversation facts cascade.
    # Mixed provenance needs reconciliation against the isolated baseline.
    affected = {}
    for table, predicate in (
        ("diary", "source_conv_ids && %s::text[]"),
        ("wiki_claims", "source_conv_id = ANY(%s)"),
        ("diary_reflection_evidence", "conv_id = ANY(%s)"),
        ("fact_update_decisions", "conv_id = ANY(%s)"),
    ):
        cur.execute("SELECT to_regclass(%s)", ("personal." + table,))
        if cur.fetchone()[0]:
            cur.execute(f"SELECT count(*) FROM personal.{table} WHERE {predicate}", (ids,))
            affected[table] = cur.fetchone()[0]
    print(f"reverse conversations={len(ids)} messages={messages} mirrors={len(inserted)}",
          *(f"{table}={n}" for table, n in affected.items()), flush=True)
    require(not any(affected.values()), "reconcile-derived")
    if apply:
        cur.execute("DELETE FROM personal.messages WHERE conv_id = ANY(%s)", (ids,))
        require(cur.rowcount == messages, "message-drift")
        cur.execute(f"DELETE FROM personal.conversations WHERE {FLEET} AND conv_id = ANY(%s)", (ids,))
        require(cur.rowcount == len(ids), "conversation-drift")
        cur.execute("DELETE FROM personal.conversation_inject_excluded_paths WHERE reason = %s", (reason,))
        require(cur.rowcount == len(inserted), "mirror-drift")
    return hashlib.sha256(json.dumps([ids, messages, inserted]).encode()).hexdigest()


def rehearse(cur, dest):
    from hippocampus.maintenance import assert_not_frozen
    assert_not_frozen(cur.connection)
    cur.execute("SELECT to_regprocedure('personal.multiuser_source_identity_hash(text,text,text,text)')")
    columns = values = ""
    if cur.fetchone()[0]:
        columns = ", source_conv_id, source_platform, source_adapter, source_identity_hash"
        values = """, %(id)s, 'claude_code', 'claude-code',
                    personal.multiuser_source_identity_hash('default','default','claude_code',%(id)s)"""
    cur.execute(f"""
        INSERT INTO personal.conversations (conv_id, platform, source_host, project_slug, msg_count{columns})
        VALUES (%(id)s, 'claude_code', 'yoichi', '__excluded__', 1{values})
    """, {"id": PROBE})
    cur.execute("""
        INSERT INTO personal.messages (id, conv_id, msg_id, role, content, seq)
        VALUES (-1, %s, 'probe', 'user', 'synthetic', 0)
    """, (PROBE,))
    reason = "Stage 1 Mac mirror " + dest.name
    cur.execute("""
        INSERT INTO personal.conversation_inject_excluded_paths (path_prefix, reason)
        VALUES ('/Users/stage1-restore-probe/', %s)
        RETURNING path_prefix, extract(epoch FROM added_at)::text
    """, (reason,))
    inserted = cur.fetchall()
    dry = reverse(cur, dest, inserted, apply=False)
    require(reverse(cur, dest, inserted, apply=True) == dry, "rehearsal-drift")


def isolated_cluster(dest, fetch):
    import psycopg2
    directory = SOCKET.lstat()
    require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == os.getuid()
            and not directory.st_mode & 0o077 and SOCKET.resolve() == SOCKET
            and stat.S_ISSOCK((SOCKET / ".s.PGSQL.55432").lstat().st_mode), "isolated-socket")
    production = json.loads((dest / "target.json").read_bytes())[0]
    isolated = dict(host=str(SOCKET), port=55432, connect_timeout=10)
    with closing(psycopg2.connect(dbname="postgres", **isolated)) as conn, conn.cursor() as cur:
        cluster = json.loads(fetch.database_target(cur))[0]
        require(cluster != production, "same-cluster")
    return cluster, isolated, dict(PATH=PATH, PGHOST=str(SOCKET), PGPORT="55432")


def restore(dest, fetch, expected):
    import psycopg2
    require(not (dest / "restored-ok").exists(), "already-restored")
    dbname = dest.name + "_recovery"
    cluster, isolated, env = isolated_cluster(dest, fetch)
    with (dest / "restore.log").open("xb") as log:
        for command in (["createdb", "--no-password", "--template=template0", dbname],
                        ["pg_restore", "--no-password", "--exit-on-error", "--dbname", dbname,
                         dest / "database.dump"]):
            sp.run(command, env=env, check=True, stdout=sp.DEVNULL, stderr=log)
    with closing(psycopg2.connect(dbname=dbname, **isolated)) as conn, conn.cursor() as cur:
        target = json.loads(fetch.database_target(cur))
        require(target[0] == cluster and target[2] == dbname, "isolated-target")
        require(counts(cur) == expected, "restored-counts")
        require(topic_state(cur) == (dest / "topics").read_text()
                and exclusion_state(cur) == (dest / "exclusions").read_text(), "restored-state")
        rehearse(cur, dest)
        require(counts(cur) == expected, "reverse-counts")
        conn.rollback()
    (dest / "isolated.json").write_text(json.dumps(target))
    with (dest / "restored-ok").open("x") as out:
        out.write(restore_receipt(dest))
    print("restore=verified reverse=rehearsed", dest.name, flush=True)


def close(dest, fetch):
    import psycopg2
    dbname = dest.name + "_recovery"
    cluster, isolated, env = isolated_cluster(dest, fetch)
    with closing(psycopg2.connect(dbname=dbname, **isolated)) as conn, conn.cursor() as cur:
        target = json.loads(fetch.database_target(cur))
        require(target == json.loads((dest / "isolated.json").read_bytes())
                and target[0] == cluster and target[2] == dbname, "isolated-target")
    sp.run(["dropdb", "--no-password", dbname], env=env, check=True, capture_output=True)
    for name in ("database.dump", "restore.log"):
        (dest / name).unlink()
    (CONF / "snapshot").rename(dest / "retired")
    (dest / ".keep").unlink()
    print("recovery=retired")


def revert(conn, dest, fetch, apply):
    from hippocampus.maintenance import assert_not_frozen
    require(not (CONF / "schedule").exists() and not (dest / "reverted").exists(), "fence-first")
    inserted = json.loads((dest / "seed.json").read_bytes())["inserted"]
    plan = dest / "reverse-plan"
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not STATE.is_symlink() and not STATE.stat().st_mode & 0o077, "state")
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with conn, conn.cursor() as cur:
            if apply:
                cur.execute("SET LOCAL lock_timeout = '5s'")
                cur.execute("""LOCK TABLE personal.topic_clusters, personal.conversations, personal.messages,
                               personal.conversation_inject_excluded_paths IN SHARE ROW EXCLUSIVE MODE""")
            bound(cur, fetch, dest)
            if apply:
                assert_not_frozen(conn)
            before = counts(cur, complete=False)
            fingerprint = reverse(cur, dest, inserted, apply=False)
            if not apply:
                if plan.exists():
                    plan.rename(Path(tempfile.mkdtemp(dir=dest, prefix="prior-plan-")) / plan.name)
                with plan.open("x") as out:
                    out.write(fingerprint)
                print("reverse=dry-run")
                return
            require(plan.read_text() == fingerprint, "reverse-drift")
            backup = Path(tempfile.mkdtemp(dir=dest, prefix="before-reverse-"))
            dump(cur, os.environ["PG_URL"], backup, before)
            (dest / "reverting").touch(exist_ok=False)
            require(reverse(cur, dest, inserted, apply=True) == fingerprint, "reverse-drift")
            after = counts(cur)
            require(topic_state(cur) == (dest / "topics").read_text(), "reconcile-derived")
            require(after["chichibu"] == before["chichibu"] and all(not after[h][0] for h in fetch.HOSTS),
                    "reverse-counts")
            for checkpoint in STATE.glob("*.json"):
                checkpoint.rename(backup / checkpoint.name)
            if (STATE / "reconcile").exists():
                (STATE / "reconcile").rename(backup / "reconcile")
        (dest / "reverted").touch(exist_ok=False)
        (CONF / "snapshot").rename(dest / "retired")
        print("reverse=verified", flush=True)
