"""Resolve a Grok launch threshold without starting a session or fetching models."""

import json
import os
from pathlib import Path
import sys


def refuse(reason):
    print(f"formation: --compact-window for Grok: {reason}", file=sys.stderr)
    raise SystemExit(2)


def resolve(home, model):
    if not home.is_absolute():
        refuse("GROK_HOME must be an absolute path.")
    config_path = home / "config.toml"
    config = {}
    if config_path.exists():
        if not config_path.is_file():
            refuse("config.toml must be a regular file.")
        try:
            import tomllib
        except ImportError:
            refuse("reading config.toml requires Python 3.11+.")
        with config_path.open("rb") as stream:
            config = tomllib.load(stream)

    model = model or os.getenv("GROK_DEFAULT_MODEL")
    if not model and not (os.getenv("GROK_CONFIG") or os.getenv("GROK_CONFIG_PATH")):
        model = config.get("models", {}).get("default")
    if not isinstance(model, str) or not model.strip() or not model.isprintable() or model.startswith("-"):
        refuse("cannot determine the model. Pass --model with an exact model ID.")

    entry = config.get("model", {}).get(model, {})
    if not isinstance(entry, dict):
        refuse("invalid model table in config.toml.")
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
