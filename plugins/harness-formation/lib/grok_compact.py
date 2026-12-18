"""Resolve a Grok launch threshold without starting a session or fetching models."""

import json
import os
from pathlib import Path
import stat
import sys


def refuse(reason):
    print(f"formation: --compact-window for Grok: {reason}", file=sys.stderr)
    raise SystemExit(2)


def read_config(path):
    try:
        # Check the opened file without blocking on a FIFO.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                refuse(f"{path} must be a regular file.")
            import tomllib
            return tomllib.load(stream)
    except FileNotFoundError:
        if path.is_symlink():
            refuse(f"{path} is a dangling symlink.")
        return {}
    except ImportError:
        refuse(f"reading {path} requires Python 3.11+.")
    except (OSError, ValueError, RecursionError):
        refuse(f"cannot read or parse {path}.")


def model_entry(config, model, path):
    entries = config.get("model", {})
    if not isinstance(entries, dict) or any(not isinstance(entry, dict) for entry in entries.values()):
        refuse(f"invalid model table in {path}.")
    return entries.get(model, {})


def managed_settings(path):
    config = read_config(path)
    yield config
    # Include conditional patches without guessing the active version or cohort.
    for key in ("version_overrides", "campaigns", "experiments"):
        patches = config.get(key, [])
        if key == "experiments" and isinstance(patches, dict):
            continue  # [experiments] enabled = false
        if not isinstance(patches, list) or any(not isinstance(p, dict) for p in patches):
            refuse(f"invalid {key} in {path}.")
        yield from patches
        if key == "experiments":
            for patch in patches:
                arms = patch.get("arms", {})
                if not isinstance(arms, dict) or any(not isinstance(arm, dict) for arm in arms.values()):
                    refuse(f"invalid experiment arms in {path}.")
                yield from arms.values()


def resolve(home, model):
    if not home.is_absolute():
        refuse("GROK_HOME must be an absolute path.")
    config_path = home / "config.toml"
    config = read_config(config_path)

    model = model or os.getenv("GROK_DEFAULT_MODEL")
    if not model and not (os.getenv("GROK_CONFIG") or os.getenv("GROK_CONFIG_PATH")):
        model = config.get("models", {}).get("default")
    if not isinstance(model, str) or not model.strip() or not model.isprintable() or model.startswith("-"):
        refuse("cannot determine the model. Pass --model with an exact model ID.")

    system = Path("/etc/grok")
    if os.getenv("FORMATION_TEST_FIXTURE") == "1":
        system = Path(os.environ["HOME"]) / "etc/grok"
    for path in (system / "managed_config.toml", home / "managed_config.toml",
                 home / "requirements.toml", system / "requirements.toml"):
        for layer in managed_settings(path):
            if "context_window" in model_entry(layer, model, path):
                refuse(f"{path} sets context_window for the selected model. Omit --compact-window.")

    entry = model_entry(config, model, config_path)
    if "context_window" in entry:
        return model, entry["context_window"], config_path.name
    cache_path = home / "models_cache.json"
    if not cache_path.is_file():
        refuse("no configured context_window or local model catalog.")
    with cache_path.open("rb") as stream:
        info = json.load(stream)["models"][model]["info"]
    return model, info["context_window"], cache_path.name


if __name__ == "__main__":
    home, model, tokens = sys.argv[1:]
    try:
        model, window, source = resolve(Path(home), model)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        refuse("cannot determine context_window from config.toml or models_cache.json.")
    if type(window) is not int or window <= 0:
        refuse("context_window must be a positive integer.")
    tokens = int(tokens)
    percent = tokens * 100 // window
    if tokens > window or not percent:
        refuse(f"requested tokens must be 1–100% of {window} ({source}).")
    print(f"formation: native auto-compact window={tokens} tokens (source=--compact-window). "
          f"Grok uses {percent}% of {window} tokens ({source}, rounded down).", file=sys.stderr)
    print(percent, model)
