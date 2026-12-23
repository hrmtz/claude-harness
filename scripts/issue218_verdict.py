#!/usr/bin/env python3
"""Apply the #218 decision rule (issue comments 5099118268 and 5099374721).

Read-only (read-only session). Needs psycopg2 and a DSN in the variable named
by --dsn-env, e.g.

    sops exec-env <creds>/hippocampus.enc.yaml \\
        'python3 scripts/issue218_verdict.py --dsn-env PG_URL --correction-incidents 0'

Rule, as written in the contract (v1.1 supersedes v1.0 on exclusions and
thresholds only):
  - metric: median over days of output_tokens / responses in
    personal.token_levers_daily, rows with responses > 0;
  - baseline 2026-07-14..07-27, no exclusions, fixed at 988.7;
  - after window 2026-07-29..08-04;
  - A if the after median <= 741, C if >= 890, B between; B extends the window
    by one week with the same thresholds;
  - A requires zero compression-caused corrections in the window; one or more
    turns A into B.
The contract SQL takes the median over the days that have rows with
responses > 0 and requires no number of days; the day count is printed for the
reader. A window with no such day is not decidable. The contract does not say
what happens if the extended window is still B, so this script reports B and
stops there.
"""

from __future__ import annotations

import argparse
import os
import sys

MEDIAN = """
SELECT round(percentile_cont(0.5) WITHIN GROUP
             (ORDER BY output_tokens::numeric / NULLIF(responses, 0))::numeric, 1),
       count(*)
FROM personal.token_levers_daily
WHERE day BETWEEN %s AND %s AND responses > 0
"""
WINDOWS = (("baseline", "2026-07-14", "2026-07-27", 14),
           ("after", "2026-07-29", "2026-08-04", 7),
           ("after+1w", "2026-07-29", "2026-08-11", 14))
A_MAX, C_MIN, BASELINE = 741, 890, 988.7


def verdict(median: float, incidents: int) -> str:
    if median <= A_MAX:
        return "A" if incidents == 0 else "B (A demoted: correction incident)"
    return "C" if median >= C_MIN else "B"


def decide(medians: dict, incidents: int) -> list[str]:
    """medians: window name -> (median or None, days with rows, calendar days)."""
    first = medians["after"]
    if first[0] is None:
        return ["verdict: not decidable (after window has no day with responses)"]
    v = verdict(first[0], incidents)
    lines = [f"after window verdict: {v}"]
    if v.startswith("B"):
        ext = medians["after+1w"]
        if ext[0] is None:
            lines.append("verdict: not decidable (extended window has no day with responses)")
        else:
            lines.append(f"extended window verdict: {verdict(ext[0], incidents)}")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--correction-incidents", type=int, required=True,
                    help="compression-caused corrections recorded in the window (issue #218)")
    ap.add_argument("--dsn-env", default="PG_URL_AGENT_READ_MCP",
                    help="environment variable holding the DSN; the session is read-only either way "
                         "(PG_URL_AGENT_READ_MCP has no grant on the table; PG_URL is the one its cron uses)")
    args = ap.parse_args(argv)
    import psycopg2

    dsn = os.environ.get(args.dsn_env)
    if not dsn:
        sys.exit(f"issue218_verdict: {args.dsn_env} is not set")
    try:
        with psycopg2.connect(dsn, connect_timeout=10) as conn:
            conn.set_session(readonly=True)
            cur = conn.cursor()
            cur.execute("""SELECT day, sessions, responses, output_tokens,
                                  round(output_tokens::numeric / NULLIF(responses, 0), 1)
                           FROM personal.token_levers_daily
                           WHERE day BETWEEN '2026-07-14' AND '2026-08-11' ORDER BY day""")
            for row in cur.fetchall():
                print("day", *row, sep="\t")
            medians = {}
            for name, start, end, days in WINDOWS:
                cur.execute(MEDIAN, (start, end))
                median, n = cur.fetchone()
                medians[name] = (None if median is None else float(median), n, days)
                print(f"{name}\t{start}..{end}\tmedian={median}\tdays_with_rows={n}/{days}")
    except psycopg2.Error as exc:
        # the exception text can repeat the DSN; only its class is printed
        sys.exit(f"issue218_verdict: database error ({type(exc).__name__})")
    base = medians["baseline"][0]
    if base != BASELINE:
        print(f"WARNING: baseline median {base} differs from the fixed {BASELINE}; "
              "the rows differ from those the contract measured. Thresholds stay as fixed.")
    print(*decide(medians, args.correction_incidents), sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
