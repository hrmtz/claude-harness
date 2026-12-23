"""Run from run.py in the ingestion venv. All diagnostics are content-free."""
from contextlib import closing
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time

from run import (BACKUPS, CONF, HERE, HIPPO, HOME, JST, MAC_ACTIONS, PATH, STAGE, db_seconds, identity, keep,
                 pins, require, restore_receipt)

STATE = HOME / ".local/state/hippocampus/session-fetch"
LOCK = Path("/tmp/hippocampus_ingest.lock")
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


def counts(cur, *, complete=True):
    cur.execute(COUNT_SQL)
    totals = dict.fromkeys(("chichibu", "yoichi", "laddie"), (0,) * 5)
    for host, *row in cur.fetchall():
        totals[host] = tuple(row)
    for host, (convs, msgs, excluded, missing, slugs) in totals.items():
        print(f"source_host={host} conversations={convs} messages={msgs} excluded={excluded} "
              f"no_dense={missing} no_slug={slugs}", flush=True)
        if complete and host != "chichibu":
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


def topic_state(cur):
    # Newly ingested local rows without an assignment are independent of the catalog.
    cur.execute("""
        SELECT cluster_id, label, n_member_topics, n_member_convs, method, rescue_threshold,
               extract(epoch FROM rebuilt_at)::text
        FROM personal.topic_clusters ORDER BY cluster_id
    """)
    catalog = cur.fetchall()
    cur.execute("""
        SELECT conv_id, topic_cluster_id, topic_cluster_sim FROM personal.conversations
        WHERE topic_cluster_id IS NOT NULL OR topic_cluster_sim IS NOT NULL ORDER BY conv_id COLLATE "C"
    """)
    return hashlib.sha256(json.dumps([catalog, cur.fetchall()]).encode()).hexdigest()


def exclusion_state(cur):
    cur.execute("""
        SELECT path_prefix, reason, extract(epoch FROM added_at)::text
        FROM personal.conversation_inject_excluded_paths ORDER BY path_prefix COLLATE "C"
    """)
    return hashlib.sha256(json.dumps(cur.fetchall()).encode()).hexdigest()


def prefixes(cur, fetch, seed, dest):
    if seed:
        from hippocampus.maintenance import assert_not_frozen
        assert_not_frozen(cur.connection)
        current, original = counts(cur), baseline(dest)
        require((dest / "window").read_text() == window()
                and all(current[h] == original[h] for h in fetch.HOSTS)
                and all(n >= b for n, b in zip(current["chichibu"][:2], original["chichibu"][:2]))
                and exclusion_state(cur) == (dest / "exclusions").read_text()
                and topic_state(cur) == (dest / "topics").read_text(),
                "stale-snapshot")
        require(not (dest / "seed.json").exists(), "prior-seed")
    old = fetch.load_excluded_prefixes(cur, require_mac=False)
    homes = [p for p in old if p.startswith("/home/")]
    require(homes and all(p.startswith(str(HOME) + "/") for p in homes), "home-account")
    others = [p for p in old if not p.startswith(("/home/", f"/Users/{HOME.name}/"))]
    print(f"home={len(homes)} other={len(others)}")
    require(not others, "review-other-prefixes")
    if seed:
        roots = CONF / "mac-roots.json"
        require(not roots.is_symlink() and roots.is_file() and roots.stat().st_uid == os.getuid()
                and not roots.stat().st_mode & 0o077, "mac-roots")
        extra = json.loads(roots.read_bytes())
        require(isinstance(extra, list) and all(isinstance(p, str) and p.startswith(f"/Users/{HOME.name}/")
                and p.endswith("/") and not any(part in ("", ".", "..") for part in p[1:-1].split("/"))
                for p in extra), "mac-roots")
        cur.execute("""
            INSERT INTO personal.conversation_inject_excluded_paths (path_prefix, reason)
            SELECT unnest(%s::text[]), %s
            ON CONFLICT (path_prefix) DO NOTHING
            RETURNING path_prefix, extract(epoch FROM added_at)::text
        """, ([p.replace("/home/", "/Users/", 1) for p in homes] + extra, "Stage 1 Mac mirror " + dest.name))
        inserted = sorted(cur.fetchall())
        print(f"mac_roots_reviewed=yes added={sum(p in extra for p, _ in inserted)} inserted={len(inserted)}")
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
    policy = fetch.backup_policy(actual)
    if seed:
        with (dest / "seed.json").open("x") as out:
            json.dump(dict(inserted=inserted, policy=policy), out)
    else:
        require(policy == json.loads((dest / "seed.json").read_bytes())["policy"], "policy-drift")
    return policy


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def window():
    return (datetime.now(JST) - timedelta(hours=12)).date().isoformat()


def baseline(dest):
    return {host: tuple(row) for host, row in json.loads((dest / "counts.json").read_bytes()).items()}


def recovery_point(*, restored=True, reverting=False):
    marker = CONF / "snapshot"
    require(marker.is_file(), "recovery-point")
    name = marker.read_text()
    require(re.fullmatch(r"logs_stage1_\d{8}_\d{6}", name), "recovery-point")
    dest = BACKUPS / name
    keep(dest)
    checksum = (dest / "sha256").read_text()
    require(checksum == digest(dest / "database.dump"), "recovery-point")
    require(json.loads((dest / "pins.json").read_bytes()) == pins(), "pin-drift")
    require(not restored or ((dest / "restored-ok").is_file()
            and (dest / "restored-ok").read_text() == restore_receipt(dest)), "restore-required")
    require(reverting or not (dest / "reverting").exists(), "reverting")
    return dest


def snapshot(cur, dsn, fetch):
    versions = pins()
    target = fetch.database_target(cur)
    totals = counts(cur)
    require(not totals["yoichi"][0] and not totals["laddie"][0], "prior-mac-import")
    require(not STATE.is_symlink() and not (STATE / "reconcile").exists()
            and not any(STATE.glob("*.json")), "prior-checkpoint")
    require(not (CONF / "snapshot").exists(), "prior-snapshot")
    dest = BACKUPS / time.strftime("logs_stage1_%Y%m%d_%H%M%S")
    dest.mkdir(mode=0o700, parents=True)
    keep(dest, create=True)
    (dest / "window").write_text(window())
    (dest / "target.json").write_text(target)
    (dest / "pins.json").write_text(json.dumps(versions))
    (dest / "topics").write_text(topic_state(cur))
    (dest / "exclusions").write_text(exclusion_state(cur))
    archive = dump(cur, dsn, dest, totals)
    with (CONF / "snapshot").open("x") as marker:
        marker.write(dest.name)
    print("validated", dest.name, "bytes", archive.stat().st_size, flush=True)


def dump(cur, dsn, dest, totals):
    from psycopg2.extensions import parse_dsn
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
    for table in ("conversations", "messages", "conversation_inject_excluded_paths", "topic_clusters"):
        require(f"TABLE DATA personal {table} ".encode() in listing, "incomplete-archive")
    sp.run(["pg_restore", "--file=/dev/null", archive], env={"PATH": PATH},
           stdout=sp.DEVNULL, stderr=sp.DEVNULL, check=True)
    (dest / "sha256").write_text(digest(archive))
    (dest / "counts.json").write_text(json.dumps(totals))
    return archive


def run_fetch(fetch, smoke=False, *, pin=None, limit=None, replay=False, schedule=None):
    args = ["yoichi", "claude", "--smoke"] if smoke else ["--all"]
    if pin:
        args.extend(["--smoke-pin", str(pin)])
    if replay:
        args.append("--replay-only")
    if limit is not None:
        args.extend(["--limit", str(limit)])
    start = time.monotonic()
    expected = {("yoichi", "claude")} if smoke else {(h, s) for h in fetch.HOSTS for s in fetch.SOURCES}
    staged = deferred = 0
    clean = True
    pending = []
    # Drain the entire child even on failure so no writer outlives our lock.
    with sp.Popen([sys.executable, FETCH, *args], cwd=HIPPO, stdout=sp.PIPE,
                  stderr=sp.STDOUT, text=True, errors="replace") as proc:
        for line in proc.stdout:
            line = line.rstrip("\n")
            match = re.fullmatch(r"backup host=(\w+) source=(\w+) staged=(\d+) pending=(\d+) failed=(\d+)"
                                 r"((?: path_hash=[a-f0-9]{16} reason=[a-zA-Z0-9-]{1,48} retries=\d+)*)", line)
            if match and (match[1], match[2]) in expected:
                expected.remove((match[1], match[2]))
                clean &= match[5] == "0" and not match[6]
                if int(match[4]):
                    pending.append(match[1] + "-" + match[2])
                staged += int(match[3])
            elif limit is not None and not deferred and re.fullmatch(r"deferred=[1-9]\d*", line):
                deferred = int(line.split("=")[1])
            else:
                clean = False
                if not re.fullmatch(r"backup(?: host=(yoichi|laddie) source=(claude|codex|grok|kimi|agy))?"
                                    r" error=[a-zA-Z0-9-]{1,48}", line):
                    continue
            print(line, flush=True)
    print(f"elapsed_seconds={time.monotonic() - start:.1f}", flush=True)
    require(clean and not expected and (schedule is not None or not pending), "incomplete")
    require(proc.returncode == (75 if deferred else 0) and not any(STATE.glob("stage-*")), "fetch")
    if schedule is not None:
        counter = schedule / "pending.json"
        previous = json.loads(counter.read_bytes()) if counter.exists() else {}
        streaks = {pair: previous.get(pair, 0) + 1 for pair in pending}
        if deferred:
            streaks["deferred"] = deferred
            if deferred > previous.get("deferred", 0):
                streaks["growth"] = previous.get("growth", 0) + 1
        with tempfile.NamedTemporaryFile(dir=schedule, mode="w", delete=False) as out:
            json.dump(streaks, out)
        os.replace(out.name, counter)
        require(not any(streaks[pair] % 3 == 0 for pair in pending), "persistent-pending")
        require("growth" not in streaks or streaks["growth"] % 3 != 0, "growing-deferral")
    return None if deferred else staged


def replay_one(fetch, conn, pin):
    """A second --smoke would take the next changed primary instead."""
    from hippocampus.parsers.claude_session_parser import extract_cwd_from_jsonl
    from hippocampus.ingest.base import mac_excluded
    checkpoint = json.loads((STATE / "yoichi-claude.json").read_bytes())
    require(len(checkpoint) == 1, "smoke-checkpoint")
    path, = checkpoint
    remote = fetch.REMOTE + "/yoichi/claude"
    env = {k: os.environ[k] for k in ("HOME", "PATH")}
    stamp = fetch.inventory(remote, env)[path]
    require(json.loads(pin.read_bytes()) == {"path": path, "entry": checkpoint[path]}
            and checkpoint[path]["stamp"] == stamp and checkpoint[path]["policy"] == os.environ[fetch.BACKUP_POLICY]
            and re.fullmatch(fetch.SOURCES["claude"][3], path),
            "changed-smoke")
    with fetch.preflight() as key, tempfile.TemporaryDirectory(dir=STATE, prefix="stage-") as tmp:
        active, checked = fetch.checked_inputs("yoichi", STATE, key, env)
        require(checkpoint[path]["active"] == active, "changed-smoke")
        stage = Path(tmp)
        file = stage / "projects" / path
        fetch.restore(remote, path, stamp, file, stage, key, env, {}, sidecar=False, checked=checked)
        cwd = extract_cwd_from_jsonl(file)
        with conn, conn.cursor() as cur:
            policy = fetch.load_excluded_prefixes(cur, require_mac=True)
            excluded = bool(cwd and mac_excluded(cwd, policy))
            cur.execute("""
                SELECT project_slug = '__excluded__',
                       EXISTS (SELECT 1 FROM personal.messages m WHERE m.conv_id = c.conv_id
                               AND m.fts @@ plainto_tsquery('simple', (tsvector_to_array(m.fts))[1]))
                FROM personal.conversations c WHERE source_host='yoichi' AND conv_id=%s
            """, ("fleet1:yoichi:claude_code:" + file.stem,))
            require(cur.fetchone() == (excluded, True), "smoke-slug-or-search")
        fetch.ingest("yoichi", "claude", stage, path, active)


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


def bound(cur, fetch, dest):
    target = (dest / "target.json").read_text()
    require(fetch.database_target(cur) == target, "database-target")
    os.environ[fetch.BACKUP_TARGET] = target


def injection_off(cur):
    cur.execute("""SELECT enabled FROM personal.feature_flags
                   WHERE flag_name = 'conversation_project_inject'""")
    require(cur.fetchone() == (False,), "injection-active")


def checkpoint_coverage(fetch, conn):
    ids = set()
    for host in fetch.HOSTS:
        for source, (adapter, _, _, pattern) in fetch.SOURCES.items():
            checkpoint = STATE / f"{host}-{source}.json"
            if checkpoint.exists():
                for path, entry in json.loads(checkpoint.read_bytes()).items():
                    match = re.fullmatch(pattern, path)
                    if match and entry.get("policy") == os.environ[fetch.BACKUP_POLICY] and not entry.get("retries"):
                        ids.add(f"fleet1:{host}:{adapter.replace('-', '_')}:{match[1]}")
    with conn, conn.cursor() as cur:
        cur.execute("SELECT conv_id FROM personal.conversations WHERE source_host IN ('yoichi','laddie')")
        require(all(row[0] in ids for row in cur.fetchall()), "checkpoint-coverage")


def receipts(fetch, dest):
    require((dest / "gate-ok").is_file(), "gate-required")
    env = {k: os.environ[k] for k in ("HOME", "PATH")}
    with fetch.locked_state(STATE), fetch.preflight() as key:
        approved = fetch.mac_import_scope()
        require(approved and tuple(approved) == fetch.HOSTS, "mac-scope-507")
        for host in fetch.HOSTS:
            active, checked = fetch.checked_inputs(host, STATE, key, env)
            require(active == approved[host] and checked, "scrub-receipt")
            print(f"receipt={host} checked={len(checked)}", flush=True)
        require(fetch.mac_import_scope() == approved, "mac-scope-507")


def inventory(fetch, dest):
    require((dest / "smoke-ok").is_file() and not (dest / "full-ok").exists(), "smoke-required")
    marker = dest / "inventory-ok"
    marker.unlink(missing_ok=True)
    changed = pending = size = 0
    receipts = {}
    with fetch.locked_state(STATE), fetch.preflight() as key:
        for host in fetch.HOSTS:
            for source in fetch.SOURCES:
                pin = dest / "smoke.json" if (host, source) == ("yoichi", "claude") else None
                n, p, b = fetch.fetch(host, source, STATE, False, key, inventory_only=True, smoke_pin=pin,
                                      receipts=receipts)
                changed += n
                pending += p
                size += b
    cost = max(1, math.ceil(float((dest / "smoke-ok").read_text())))
    seconds = db_seconds(datetime.now(JST), False)
    print(f"changed={changed} pending={pending} bytes={size} projected_seconds={cost * changed} "
          f"window_seconds={seconds} batch_limit={seconds // (2 * cost)}", flush=True)
    require(not pending and not any(STATE.glob("stage-*")), "incomplete")
    marker.write_text(window())


def batch_limit(dest, scheduled):
    cost = max(1, math.ceil(float((dest / "smoke-ok").read_text())))
    limit = db_seconds(datetime.now(JST), scheduled) // (2 * cost)
    require(limit > 0, "short-window")
    print(f"batch_limit={limit}", flush=True)
    return limit


def ingest(fetch, conn, dest, action, resume):
    before = read_counts(conn)
    smoke = action == "smoke"
    pin = dest / "smoke.json"
    checkpoint = STATE / "yoichi-claude.json"
    ok = dest / ("smoke-ok" if smoke else "full-ok")
    require(not ok.exists(), "already-complete")
    check_config()
    start = time.monotonic()
    if smoke:
        require((dest / "gate-ok").is_file() and before["laddie"][0] == 0, "gate-required")
        if resume:
            require(pin.is_file() and before["yoichi"][0] <= 1, "smoke-pin")
        else:
            require(before["yoichi"][0] == 0 and not any(STATE.glob("*.json"))
                    and not pin.exists(), "smoke-not-fresh")
        saved = json.loads(checkpoint.read_bytes()) if checkpoint.exists() else {}
        if resume and before["yoichi"][0] and len(saved) == 1 and "stamp" in next(iter(saved.values())):
            staged = 0
        else:
            require(not before["yoichi"][0] or resume, "smoke-not-fresh")
            staged = run_fetch(fetch, True, pin=pin)
    elif action == "full":
        require((dest / "smoke-ok").is_file() and checkpoint.is_file()
                and before["yoichi"][0] >= 1, "smoke-required")
        inventory_marker = dest / "inventory-ok"
        require(inventory_marker.is_file() and inventory_marker.read_text() == window(), "inventory-required")
        chosen = json.loads(pin.read_bytes())
        require(json.loads(checkpoint.read_bytes()).get(chosen["path"]) == chosen["entry"], "changed-smoke")
        started = dest / "full-started"
        require(resume == started.is_file(), "resume-required")
        if not resume:
            require(before["yoichi"][0] == 1 and not before["laddie"][0], "smoke-required")
        limit = batch_limit(dest, False)
        inventory_marker.unlink()
        if not resume:
            started.touch(exist_ok=False)
        staged = run_fetch(fetch, limit=limit, pin=pin)
    else:
        staged = run_fetch(fetch)
    after = read_counts(conn)
    require(before["chichibu"][:2] == after["chichibu"][:2], "local-growth")
    if staged is None:
        print("full=paused next=resume", flush=True)
        return
    if smoke:
        require((staged == 1 or (resume and staged == 0)) and after["yoichi"][0] == 1
                and after["yoichi"][1] > 0 and after["laddie"] == before["laddie"], "smoke-counts")
        with fetch.locked_state(STATE):
            replay_one(fetch, conn, pin)
    else:
        require(all(after[h][0] and after[h][1] for h in fetch.HOSTS), "missing-host")
        require(run_fetch(fetch, pin=pin if action == "full" else None, replay=True) == 0, "replay-staged")
    final = read_counts(conn)
    require(final["chichibu"][:2] == after["chichibu"][:2] and all(final[h] == after[h] for h in fetch.HOSTS)
            and not any(STATE.glob("stage-*")), "replay-growth")
    checkpoint_coverage(fetch, conn)
    if action == "reclassify":
        with conn, conn.cursor() as cur:
            injection_off(cur)
            current = fetch.backup_policy(fetch.load_excluded_prefixes(cur, require_mac=True))
            require(current == os.environ[fetch.BACKUP_POLICY], "policy-drift")
        with tempfile.NamedTemporaryFile(dir=dest, mode="w", delete=False) as out:
            out.write(os.environ[fetch.BACKUP_POLICY])
        os.replace(out.name, dest / "policy")
    else:
        with ok.open("x") as out:
            out.write(str(time.monotonic() - start))
    print("replay=growth-zero")


def main(action, option=None):
    os.umask(0o077)
    os.chdir(HIPPO)
    os.environ["PATH"] = f"{HERE}/bin:{PATH}"
    os.environ["HF_HOME"] = os.environ.get("HF_HOME") or str(HOME / ".hf_cache")
    if action == "gate" or action in MAC_ACTIONS:
        identity()
    sys.path.insert(0, str(FETCH.parent))
    import session_fetch as fetch
    import psycopg2
    import recover
    require(Path(fetch.__file__).resolve() == FETCH.resolve() and Path(fetch.SRC) == STAGE.resolve() / "src",
            "fetch-worktree")
    require(fetch.REMOTE == json.loads((CONF / "profile.json").read_text())["base"], "destination")
    if action in MAC_ACTIONS:
        require(fetch.mac_import_cleared(), "mac-scope-507")
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("ingest-lock=acquired", flush=True)
        if action == "quarantine":
            with fetch.locked_state(STATE, quarantine=True) as n:
                print(f"quarantined={n}", flush=True)
            return
        if action == "restore":
            dest = recovery_point(restored=False)
            recover.restore(dest, fetch, baseline(dest))
            return
        if action == "close":
            dest = recovery_point()
            require(option == dest.name, "archive-name")
            schedule = BACKUPS / (CONF / "schedule").read_text()
            keep(schedule)
            require((dest / "full-ok").is_file() and (schedule / "point").read_text() == option
                    and (schedule / "target.json").read_bytes() == (dest / "target.json").read_bytes()
                    and time.time() - (schedule / "accepted").stat().st_mtime >= 30 * 86400, "retention-period")
            recover.close(dest, fetch)
            return
        with closing(psycopg2.connect(os.environ["PG_URL"], connect_timeout=10)) as conn:
            conn.set_session(readonly=action != "seed" and not (action == "revert" and option == "--apply"),
                             isolation_level="REPEATABLE READ")
            if action == "snapshot":
                with conn, conn.cursor() as cur:
                    snapshot(cur, os.environ["PG_URL"], fetch)
                return
            scheduled = action in ("cron", "reclassify")
            if scheduled:
                dest = BACKUPS / (CONF / "schedule").read_text()
                keep(dest)
                require(pins() == json.loads((dest / "pins.json").read_bytes()), "pin-drift")
            else:
                dest = recovery_point(restored=action != "retire", reverting=action == "revert")
            with conn, conn.cursor() as cur:
                if action == "seed":
                    cur.execute("SET LOCAL lock_timeout = '5s'")
                    cur.execute("LOCK TABLE personal.conversation_inject_excluded_paths IN SHARE ROW EXCLUSIVE MODE")
                bound(cur, fetch, dest)
                if action == "retire":
                    totals = counts(cur)
                    require(not (dest / "seed.json").exists() and not any(STATE.glob("*.json"))
                            and not (STATE / "reconcile").exists()
                            and all(not totals[h][0] for h in fetch.HOSTS), "prior-write")
                    (CONF / "snapshot").rename(dest / "retired")
                    print("snapshot=retired")
                    return
                if action == "counts":
                    counts(cur)
                    return
                if action in ("seed", "gate"):
                    policy = prefixes(cur, fetch, action == "seed", dest)
                    if action == "seed":
                        return
                elif scheduled:
                    if action == "reclassify":
                        injection_off(cur)
                    policy = ((dest / "policy").read_text() if action == "cron" else
                              fetch.backup_policy(fetch.load_excluded_prefixes(cur, require_mac=True)))
                elif action != "revert":
                    policy = json.loads((dest / "seed.json").read_bytes())["policy"]
            if action == "revert":
                return recover.revert(conn, dest, fetch, option == "--apply")
            os.environ[fetch.BACKUP_POLICY] = policy
            if action in ("receipts", "smoke"):
                receipts(fetch, dest)
                if action == "receipts":
                    return
            if action == "gate":
                with fetch.preflight():
                    (dest / "gate-ok").touch()
                    print("preflight=ok")
            elif action == "inventory":
                inventory(fetch, dest)
            elif action == "cron":
                check_config()
                os.environ["HIPPOCAMPUS_MAC_INGEST"] = "1"
                Path(option).touch(exist_ok=False)
                run_fetch(fetch, limit=batch_limit(dest, True), schedule=dest)
            elif action in ("smoke", "full", "reclassify"):
                ingest(fetch, conn, dest, action, option == "--resume")
            else:
                require(False, "action")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as error:
        sys.exit("STOP " + type(error).__name__)
