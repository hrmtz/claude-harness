"""PostToolUse shape scanner. Only counts, kind names and PG roles leave this process."""
import json
import re
import sys
from pathlib import Path

from credential_scrub import redact_transcript
from credential_shapes import iter_hits, scrub_text


# Earlier shell hooks used recognizable markers for these kinds.
_PREFIXES = {
    "anthropic-key": "sk-ant-", "openrouter-key": "sk-or-",
    "cloudflare-user": "cfut_", "cloudflare-api": "cfat_", "clinic-mcp": "cmcp_",
    "tailscale": "tskey-",
}
# Preserve explicit legacy fixtures, scoped to the individual matched value.
_LEGACY_FIXTURE_PREFIX = {
    "cloudflare-api": "cfat_example",
    "github-pat": "ghp_changeme",
    "jwt": "eyJexample",
}


def output_hits(value):
    if isinstance(value, str):
        for hit in iter_hits(value):
            yield hit.kind, value[hit.start:hit.end], value[hit.value_start:hit.value_end]
    elif isinstance(value, dict):
        for key, child in value.items():
            if isinstance(child, str):
                # Detect the label with the catalog, then use the original scalar
                # as the needle. JSON quoting can add backslashes inside a secret.
                pair = json.dumps({key: child}, ensure_ascii=False)
                for hit in iter_hits(pair):
                    if hit.kind.endswith("-assign") and hit.start == 2:
                        yield hit.kind, child, child
            yield from output_hits(child)
    elif isinstance(value, list):
        for child in value:
            yield from output_hits(child)


def scrub_event(event, transcript):
    replacements = {}
    kinds = set()
    roles = set()
    for field in ("tool_response", "tool_output", "toolResponse", "toolOutput"):
        for kind, full, value in output_hits(event.get(field)):
            if kind in _LEGACY_FIXTURE_PREFIX and value.startswith(_LEGACY_FIXTURE_PREFIX[kind]):
                continue
            marker = "<REDACTED>"
            if kind in {"url-creds", "url-creds-path"}:
                password = value
                value = full
                scheme = re.match(r"[a-zA-Z+]+", value)[0]
                separator = "://" if kind == "url-creds" else "::"
                marker = scheme + separator + "<REDACTED>:<REDACTED>@"
                if kind == "url-creds" and scheme.lower() in {"postgres", "postgresql"}:
                    role = value.split("://", 1)[1].split(":", 1)[0]
                    if role != password and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,62}", role) and not any(iter_hits(role)):
                        roles.add(role)
            elif kind in _PREFIXES:
                marker = _PREFIXES[kind] + marker
            elif kind in {"aws-akid", "github-pat"}:
                marker = value[:4] + marker
            elif kind == "stripe":
                marker = value[:8] + marker
            elif kind == "jwt":
                marker = "<REDACTED_JWT>"
            elif kind == "supabase":
                marker = "sb-<REDACTED>-auth-token"
            replacements[value] = marker
            kinds.add(kind)
    if replacements:
        count = redact_transcript(transcript, replacements, plain=True)
        label = str(transcript)
        label = "<redacted path>" if any(needle in label for needle in replacements) else scrub_text(label)
        return {"replaced": count, "kinds": sorted(kinds),
                "roles": sorted(roles.difference(replacements)), "transcript": label}


if __name__ == "__main__":
    try:
        result = scrub_event(json.load(sys.stdin), Path(sys.argv[1]))
        if result:
            print(json.dumps(result))
    except Exception:
        # Input, paths and exceptions can contain secrets. The wrapper reports
        # a generic incomplete-scan warning on this status.
        sys.exit(1)
