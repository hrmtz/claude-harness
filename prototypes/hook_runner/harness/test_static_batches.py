#!/usr/bin/env python3
"""Exercise the actual offline Node container with more than 120 MiB of synthetic cells."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from codex_blocks import BATCH_BYTES, BATCH_ITEMS, OVERSIZE
from evidence import parse, require
from sandbox import REPO, Sandbox, git


class MeasuredSandbox(Sandbox):
    batches = peak_bytes = peak_items = 0

    def call(self, step, *args, data=None):
        if step == "codex-static":
            probe, _, rows = parse(data)
            require(probe and "--max-old-space-size=256" in args, "missing-controls")
            self.batches += 1
            self.peak_bytes = max(self.peak_bytes, len(data))
            self.peak_items = max(self.peak_items, len(rows))
            require(len(data) <= BATCH_BYTES and len(rows) <= BATCH_ITEMS, "parser-cap")
        return super().call(step, *args, data=data)


def main(build):
    with tempfile.TemporaryDirectory() as tmp:
        box = MeasuredSandbox(REPO, build, git("test-head", "rev-parse", "HEAD"), Path(tmp))
        items = {"call_helper": ('store("f","async cmd=>tools.exec_command({cmd})")', False, True)}
        for i in range(BATCH_ITEMS - 1):
            items[f"call_context_{i}"] = (";", False, False)
        use = 'await eval(load("f"))("synthetic")'
        items["call_after_item_cap"] = (use, True, False)
        total = 0
        for i in range(4096):
            src = 'const pad="' + 'x' * 32768 + '"; await eval(load("f"))("' + str(i) + '")'
            total += len(src.encode())
            items[f"call_{i}"] = (src, True, False)
        items["call_oversize"] = ("x" * BATCH_BYTES, True, False)
        items["call_after_gap"] = (use, True, False)
        items["call_direct"] = ('await tools.exec_command({cmd:"direct"})', True, False)
        results = box.static_commands(items)
        require(total >= 120 * 1024**2 and box.batches > 1 and box.peak_items == BATCH_ITEMS, "volume")
        require(results.keys() == items.keys() and results["call_after_item_cap"] == ["synthetic", ""]
                and all(results[f"call_{i}"] == [str(i), ""] for i in range(4096)), "parser-binding")
        require(results["call_oversize"] == OVERSIZE and results["call_after_gap"] is None
                and results["call_direct"] == ["direct", ""], "parser-reset")
        print("synthetic bytes", total, "items", len(items), "batches", box.batches,
              "peak bytes", box.peak_bytes, "peak items", box.peak_items, "heap MiB 256")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
