#!/usr/bin/env python3
"""gh #278: the cross-family prompt's field lists and example must match the provider schema.

usage: check_xfamily_prompt_shape.py <delivered-prompt> <finding.codex.schema.json>
"""

import json
import re
import sys

import jsonschema


def main(prompt_path: str, schema_path: str) -> None:
    prompt = open(prompt_path, encoding="utf-8").read()
    schema = json.load(open(schema_path, encoding="utf-8"))
    props = schema["properties"]

    def listed(label: str) -> set[str]:
        m = re.search(re.escape(label) + r"(.*?)\.(?:\s|$)", prompt, re.S)
        assert m, f"prompt lacks {label!r}"
        return {f.strip() for f in m.group(1).split(",")}

    item = props["findings"]["items"]
    assert listed("Root fields (exactly these):") == set(props)
    assert listed("Each source_artifacts item:") == set(props["source_artifacts"]["items"]["properties"])
    assert listed("Each dispositions item:") == set(props["dispositions"]["items"]["properties"])
    assert listed("Each finding has exactly these fields:") == set(item["properties"])

    example = json.loads(prompt.split("Minimal valid finding:\n", 1)[1].split("\n", 1)[0])
    jsonschema.validate(example, item)
    root = {"reviewer": "claude", "round": 2, "artifact_id": "0" * 16, "artifact_sha": "0" * 64,
            "verdict": "GO", "schema_grounding_verdict": "PASS", "verify_commands_executed": [],
            "source_artifacts": [], "dispositions": [], "findings": [example]}
    jsonschema.validate(root, schema)

    # The schema still rejects the retry-causing shapes; it was not loosened.
    for bad, where in (({**root, "findings": example}, "object findings"),
                       ({**root, "findings": [{**example, "relation_note": "x"}]}, "*_note field"),
                       ({**root, "findings": [{**example, "source_ref": "x"}]}, "source_ref in finding")):
        try:
            jsonschema.validate(bad, schema)
        except jsonschema.ValidationError:
            continue
        raise SystemExit(f"schema accepted {where}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
