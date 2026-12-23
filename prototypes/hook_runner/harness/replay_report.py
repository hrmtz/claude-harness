"""Aggregate-only view. Its bytes can be reproduced from the checked summary."""
from evidence import CLIS, counters, require
from session_logs import (CUT_EDGE, OVERSIZE, UNKNOWN_SHAPE, UNMATCHED, UNOBSERVED,
                          UNOBSERVED_CANDIDATE, UNRECOGNIZED, VANISHED)


def candidate_table(stats):
    lines = [f"| CLI | shell records with ID | yielded | {UNMATCHED} | tool hooks | yielded shell | other tool | {UNOBSERVED} | {CUT_EDGE} | {UNOBSERVED_CANDIDATE} |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for cli in CLIS:
        if cli not in stats:
            continue
        s = stats[cli]
        lines.append(f"| {cli} | {s['shell_records']} | {s['shell_yielded']} | {s[UNMATCHED]} | "
                     f"{s['tool_hooks']} | {s['hook_yielded']} | {s['hook_non_shell']} | {s[UNOBSERVED]} | "
                     f"{s[CUT_EDGE]} | {s[UNOBSERVED_CANDIDATE]} |")
    return lines


def report(real, gate):
    a, c = (real["denominators"][cli] for cli in ("claude", "codex"))
    # Keep the exact table bytes for reports predating snapshots.
    header = f" {UNRECOGNIZED} |" if "snapshot" in a else ""
    separator = "---:|" if header else ""
    lines = ["# Offline Bash replay", "", "Frozen dev commit " + gate["baseline"]["dev"], "",
             "## Calls in local session logs", "",
             f"| CLI | files | found | replayed |{header} no-command | no-cwd | unparseable | duplicate | blocked-unresolved | opaque_exec | fs-dependent | command matches / paired calls |",
             f"|---|---:|---:|---:|{separator}---:|---:|---:|---:|---:|---:|---:|---|"]
    for cli in CLIS:
        st = real["denominators"][cli]
        ex = st["excluded"]
        equal, pairs = st["hook_command_equal"], st["hook_pairs"]
        sample = f"{equal} / {pairs} ({equal / pairs:.1%})" if pairs else "n/a"
        candidates = f" {st[UNRECOGNIZED]} |" if header else ""
        lines.append(f"| {cli} | {st['files']} | {st['found']} | {st['replayed']} |{candidates} {ex['no-command']} | "
                     f"{ex['no-cwd']} | {ex['unparseable']} | {ex['duplicate']} | "
                     f"{ex['blocked-unresolved']} | {st['opaque_exec']} | "
                     f"{real['files'][cli]['fs-dependent']} | {sample} |")
    blocked = real["codex_blocked"]
    if "snapshot" in a:
        lines += ["", f"`{UNRECOGNIZED}` counts rows with a shell tool name or command field that yielded "
                  "no call. Each row counts once, outside the call denominator. Tool definitions and echoes "
                  "can also match. Explain every nonzero count before claiming coverage for that CLI.",
                  "", f"`{VANISHED}` counts files that disappeared or changed and directories lost "
                  "during discovery. Their call counts are unknown and outside the call denominator. "
                  "The last two columns count excluded calls.",
                  "", f"| CLI | {VANISHED} | {OVERSIZE} | {UNKNOWN_SHAPE} |", "|---|---:|---:|---:|"]
        for cli in CLIS:
            st = real["denominators"][cli]
            lines.append(f"| {cli} | {st[VANISHED]} | {st['excluded'][OVERSIZE]} | "
                         f"{st['excluded'][UNKNOWN_SHAPE]} |")
        lines += ["", "The 4 MiB limit counts ASCII-escaped JSON bytes. A typical CJK character uses "
                  f"six bytes, so about 700,000 such characters can trigger `{OVERSIZE}`. "
                  f"Codex also skipped {c['oversize_context']} oversized context cells "
                  "without a target block notice. They are outside the blocked-call count."]
    if UNMATCHED in a:
        base = gate["baseline"]
        changed = [name for name, item in sorted(base["source_comparison"].items()) if not item["equal"]]
        lines += ["", "## Record checks", "", *candidate_table(real["denominators"]), "",
                  "Every shell record with an ID is checked, including siblings in a row that yielded a call. "
                  "Yielded IDs include explicitly excluded calls. Each unmatched record fails the gate. "
                  "Tool-hook rows are checked separately. An unobserved hook ID has no matching shell call "
                  "or non-shell tool_use in the snapshot. These rows could indicate missing calls. "
                  "They do not enter the denominator or block the gate.",
                  "", f"`{CUT_EDGE}` counts excluded fragments at the boundaries of agy brain logs. "
                  f"Every fragment also counts once as an `{UNOBSERVED_CANDIDATE}` because a tool name "
                  "could be missing. Its call count is unknown and outside the denominator.",
                  "", "Runner commit " + base["head"] + ". " +
                  ("Frozen files differing from the runner include " + ", ".join(changed) + "."
                   if changed else "All checked guard and library files match the runner byte for byte.")]
    lines += ["", f"Claude kept the assistant form over {a['api_request_copies']} api-request-blob "
              f"copies with the same tool_use ID. Of {a['api_request_different']} differing copies, "
              f"{a['api_request_cd']} differed only by a `cd <dir> && ` prefix.",
              "", "Codex coverage is a lower bound. CommandExecution records only commands that started. "
              "The opaque_exec column counts code-mode wrappers, which can contain zero or more shell calls. "
              "The denominator also includes explicit hook-blocked outputs, one attempt per output.",
              "", f"Codex had {c['blocked_outputs']} explicit blocked outputs. "
              f"Static reconstruction recovered {c['blocked_recovered']} commands and replayed "
              f"{blocked['calls']} (allow {blocked['allow']}, deny {blocked['deny']}, refuse {blocked['refuse']}, "
              f"timeout {blocked['timeout']}, differences {blocked['mismatches']}). "
              f"The remaining {c['excluded']['blocked-unresolved']} unresolved attempts are excluded. "
              "Output marker counts can overlap and include quoted source or diagnostics. "
              f"Block markers occurred in {c['blocked_marker']} outputs, refusal markers in "
              f"{c['refuse_marker']} and deny tails in {c['deny_marker']}. "
              "Missing or ambiguous calls prevent a Codex deny-side equivalence claim. "
              "The 7a synthetic corpus supplies deny coverage.",
              "", "Each replay starts with an empty HOME and cwd. The fs-dependent count includes file probes, "
              "even ordinary symlink checks. Only 7a exercises the file-present Symlink, Body and Sops branches. "
              "A CLI with zero replayed calls has no measured real coverage. A missing paired sample gives no "
              "estimate of command reconstruction accuracy.",
              "", "Negative controls detected stdout and stderr byte changes, an exit-code change, "
              "a missing record and a duplicate record.",
              "", "## Coverage", "", "Decisions are from harness-check. Timeouts and killed processes are separate. "
              "Differences include the exact pins. Unlogged calls, including ephemeral rollouts, are outside these counts.",
              "", "| CLI | source | calls | allow | deny | refuse | timeout | killed | differences | unexplained |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for cli in (*CLIS, "raw"):
        for label, source in (("7b", real), ("7a", gate)):
            row = source["per_cli"].get(cli, counters())
            lines.append(f"| {cli} | {label} | {row['calls']} | {row['allow']} | {row['deny']} | "
                         f"{row['refuse']} | {row['timeout']} | {row['killed']} | {row['mismatches']} | "
                         f"{row['unexplained']} |")
    lines += ["", f"7a compared {gate['totals']['comparisons']} cases, with "
              f"{gate['totals']['byte_equal']} byte matches and {sum(gate['pins'].values())} pinned differences. "
              f"Comparison exclusions were {gate['comparison_excluded']}.",
              "", f"The auxiliary regex corpus used {gate['ere_included']} of {gate['ere_candidates']} "
              f"inputs and excluded {gate['ere_excluded']}. The shell and regex generator used "
              f"{gate['parsers']['shell']}. The Go guard parses JSON independently.",
              "", "| ERE-only reason | count |", "|---|---:|"]
    for reason, group in sorted(gate["ere_by_reason"].items()):
        lines.append(f"| {reason} | {group['count']} |")
    lines += ["", "## Calls per rule", "", "| rule | 7b | 7a |", "|---|---:|---:|"]
    require(set(real["rules"]) == set(gate["rules"]), "rule-drift")
    for rule, n in sorted(real["rules"].items()):
        lines.append(f"| {rule} | {n} | {gate['rules'][rule]} |")
    return "\n".join(lines) + "\n"
