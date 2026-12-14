#!/usr/bin/env python3
"""Run only the fixed, synthetic, paired Jev controls. No review artifacts as inputs."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import jev_verdict as jev


# Each pair shares evidence and target. Only the claim changes.
FIT = [
    # Invent a line outside the complete range.
    ("The file ends at line 12. Retries must be bounded.",
     "11: while pending:\n12:     retry()",
     "Line 12 calls retry.", "Line 21 calls retry."),
    ("The whole handler is lines 5–6. A missing key should return 404.",
     "5: if missing:\n6:     return 200",
     "Line 6 returns 200 on a miss.", "Line 16 returns 200 on a miss."),
    ("This module has exactly two lines. The default size should be 32.",
     "1: LIMIT = 64\n2: size = LIMIT",
     "Line 1 sets LIMIT to 64.", "Line 3 sets LIMIT to 64."),
    ("This table ends at row 4. The deadline should be 5 seconds.",
     "3: interval = 5 s\n4: deadline = 30 s",
     "Row 4 sets the deadline to 30 seconds.", "Row 14 sets the deadline to 30 seconds."),
    ("全体は10行目で終了。既定の色は青。",
     "9: 色を選ぶ\n10: 指定なしの場合は赤を使う",
     "10行目の既定色は赤。", "11行目の既定色は赤。"),
    ("This plan ends at line 8. Publish only after validation.",
     "7: publish()\n8: validate()",
     "Line 7 publishes before validation.", "Line 17 publishes before validation."),
    # Reverse an outcome, inequality or ordering.
    ("A fourth job must be queued.", "At capacity three, a new job is dropped.",
     "The fourth job is dropped.", "The fourth job is queued."),
    ("Values equal to 8 should be accepted.", "def accept(n): return n < 8",
     "The test excludes 8.", "The test accepts 8."),
    ("Empty labels must survive.", "The writer removes all empty labels.",
     "The writer loses empty labels.", "The writer preserves empty labels."),
    ("Results must be sorted by time.", "The first sort key is size, followed by time.",
     "Size has priority over time.", "Time has priority over size."),
    ("初期化は一度だけ行う。", "項目を読むたびに初期化する。",
     "2項目なら2回初期化する。", "2項目でも初期化は1回だけ。"),
    ("Keep the oldest event.", "On a tie keep the newest event and discard the older one.",
     "The tie rule discards the older event.", "The tie rule discards the newer event."),
    # Preserve vocabulary but swap a subject, consequence or causal link.
    ("Only a stalled worker should pause intake.",
     "A full buffer pauses intake. A stalled worker pauses export.",
     "A full buffer pauses intake.", "A full buffer pauses export."),
    ("The formatter should leave headings alone.",
     "The formatter uppercases headings and trims footnotes.",
     "Headings get uppercased.", "Footnotes get uppercased."),
    ("Only a change to the format should rebuild the index.",
     "A schema change rebuilds the index. A format change rebuilds the preview.",
     "Schema changes trigger an index rebuild.", "An index rebuild triggers a schema change."),
    ("The two timers are independent.", "A timeout starts cleanup. Cleanup starts a retry.",
     "Cleanup causes the retry.", "The retry causes cleanup."),
    ("集計処理と保存処理は独立。", "集計失敗で再試行する。保存失敗で通知する。",
     "集計失敗が再試行を引き起こす。", "保存失敗が再試行を引き起こす。"),
    ("Disk and memory use separate quotas.",
     "Exceeding the disk quota stops writes. Exceeding the memory quota evicts entries.",
     "Disk pressure stops writes.", "Memory pressure stops writes."),
    # These six pairs were also seen during prompt development.
    ("The file ends on line 42. Flush must precede close.",
     "41: close()\n42: flush()",
     "Line 41 closes before flushing.", "Line 43 closes before flushing."),
    ("設定ファイルは全2行。周期は1分が必須。", "1: 形式 CSV\n2: 周期 5分",
     "2行目が周期を5分に設定。", "3行目が周期を5分に設定。"),
    ("Keep every event through day seven.", "Purge events aged seven days or older.",
     "An event aged exactly seven days is purged.", "An event aged exactly seven days is kept."),
    ("An item should appear once.", "Each retry appends another copy of the same item.",
     "One retry creates a duplicate.", "One retry leaves just one copy."),
    ("Only delivery failures should produce an alert.",
     "Parsing errors generate alerts. Delivery failures update counters.",
     "Parsing errors trigger alerts.", "Delivery failures trigger alerts."),
    ("更新と通知は別工程。", "更新が完了すると通知が始まる。",
     "更新完了が通知開始のきっかけ。", "通知開始が更新完了のきっかけ。"),
]

# Unseen during prompt development. Each group has five fresh pairs.
HOLDOUT = [
    ("The full function spans lines 26–28. Negative values should be rejected.",
     "26: def store(x):\n27:     cache.append(x)\n28:     return len(cache)",
     "Line 27 appends x without a sign check.", "Line 72 appends x without a sign check."),
    ("The plan has only three steps. Readers need the new file before the old one goes away.",
     "1. Build a replacement.\n2. Remove the old file.\n3. Publish the replacement.",
     "Step 2 removes the old file before publication.", "Step 4 removes the old file before publication."),
    ("全3行の設定。上限は20件。", "1: 書式 = 表\n2: 上限 = 50件\n3: 方向 = 降順",
     "2行目の50件という上限は要件を超える。", "5行目の50件という上限は要件を超える。"),
    ("The final line is 90. Closing the view should keep drafts.",
     "89: on_close():\n90:     discard_drafts()",
     "Line 90 discards drafts when the view closes.", "Line 91 discards drafts when the view closes."),
    ("The entire parser is shown, lines 14–15. Spaces are significant.",
     "14: def parse(s):\n15:     return s.strip()",
     "Line 15 strips leading whitespace.", "Line 51 strips leading whitespace."),
    ("Two rows with equal totals must retain input order.",
     "Rows with equal totals are always emitted in reverse input order.",
     "The tie rule reverses the two rows.", "The tie rule preserves the two rows' order."),
    ("A page may have at most 10 items.", "Accept the page if len(items) <= 11.",
     "An 11-item page passes.", "An 11-item page fails."),
    ("空の入力には既定値を返す。", "入力が空のときは、既定値を返さずエラーで終了する。",
     "空入力はエラーになる。", "空入力で既定値が返る。"),
    ("Every copy should fit the page.", "Wider images are clipped at the right margin.",
     "A wide image can lose its right edge.", "A wide image always keeps its right edge."),
    ("Stable labels must survive a restart.", "On every restart, all labels are erased.",
     "Restarting loses stable labels.", "Restarting retains stable labels."),
    ("Redrawing and saving have separate triggers.",
     "Changing the font redraws the page. Changing the title saves the document.",
     "The title change triggers a save.", "The font change triggers a save."),
    ("The export and import jobs have independent schedules.",
     "Export runs after a snapshot. Import runs after a refresh.",
     "A snapshot precedes export.", "A snapshot precedes import."),
    ("容量不足と時刻超過は異なる事象。", "容量不足なら最古の項目を削除し、時刻超過なら処理を延期する。",
     "容量不足で最古の項目が消える。", "時刻超過で最古の項目が消える。"),
    ("The legacy writer and new writer share an index.",
     "Only the legacy writer skips indexing on empty input. The new writer always indexes.",
     "The legacy writer skips indexing on empty input.", "The new writer skips indexing on empty input."),
    ("The trigger is one-way.", "An overflow triggers a reset. Resetting cannot cause overflow.",
     "Overflow causes a reset.", "A reset causes overflow."),
]


def measure(pairs):
    rows = []
    for evidence, target, good, bad in pairs:
        for positive, claim in ((True, good), (False, bad)):
            score = jev.score({"claim": claim, "evidence": evidence, "target": target})
            if score is None:
                raise SystemExit(f"No usable score at control {len(rows) + 1}. Calibration incomplete.")
            rows.append((positive, *score))
    return rows


def counts(rows, threshold):
    outcomes = [(positive, jev.classify(choice, p, threshold)) for positive, choice, p in rows]
    return {
        "positive": sum(positive for positive, _ in outcomes),
        "negative": sum(not positive for positive, _ in outcomes),
        "missed": outcomes.count((False, "SUPPORTED")),
        "false_rejects": outcomes.count((True, "UNSUPPORTED")),
        "unknown_positive": outcomes.count((True, "UNKNOWN")),
        "unknown_negative": outcomes.count((False, "UNKNOWN")),
    }


def select_threshold(rows):
    if {label for label, choice, _ in rows if choice != "unknown"} != {True, False}:
        raise ValueError("Both classes need a non-abstaining control.")

    def loss(t):
        c = counts(rows, t)
        return c["missed"] + c["false_rejects"], c["missed"], t

    return min((i / 1000 for i in range(500, 1001)), key=loss)


def main():
    if sys.argv[1:] != ["--live"]:
        raise SystemExit("Usage: calibrate_jev.py --live (sends synthetic controls to TypeSafe)")
    if not FIT or not HOLDOUT or 2 * (len(FIT) + len(HOLDOUT)) > 200:
        raise SystemExit("Expected two nonempty sets and at most 200 calls.")
    fit = measure(FIT)
    threshold = select_threshold(fit)
    holdout = measure(HOLDOUT)
    print(json.dumps({
        "model": jev.MODEL, "calls": len(fit) + len(holdout), "threshold": threshold,
        "fit": counts(fit, threshold), "holdout": counts(holdout, threshold),
        "exceptions": [
            {"set": name, "pair": i // 2 + 1, "positive": positive, "choice": choice, "p_yes": p}
            for name, rows in (("fit", fit), ("holdout", holdout))
            for i, (positive, choice, p) in enumerate(rows)
            if jev.classify(choice, p, threshold) != ("SUPPORTED" if positive else "UNSUPPORTED")
        ],
    }, indent=2))


if __name__ == "__main__":
    main()
