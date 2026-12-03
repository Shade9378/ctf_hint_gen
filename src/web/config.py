import json
import os
from argparse import Namespace
from pathlib import Path


def load_config(args):
    if not getattr(args, "config", None):
        return args
    try:
        config = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Could not read the config file. Use a readable UTF-8 JSON file.") from None
    fields = {"provider": "model", "model": "api_model", "base_url": "api_base_url",
              "token_field": "api_token_field", "response_format": "api_format",
              "thinking": "api_thinking", "reasoning_effort": "reasoning_effort", "device": "device"}
    if not isinstance(config, dict) or set(config) - (set(fields) | {"api_key_env"}):
        raise ValueError("Unknown config fields. Use api_key_env for the API key environment-variable name.")
    if any(not isinstance(value, str) or not value.strip() for value in config.values()):
        raise ValueError("Config values must be non-empty strings.")
    if config.get("provider") not in {"local", "hf", "openai", "anthropic", "api", "none"}:
        raise ValueError("Config provider must be local, hf, openai, anthropic, api or none.")
    if "device" in config and config["device"] not in {"auto", "cpu", "cuda"}:
        raise ValueError("Config device must be auto, cpu or cuda.")
    result = vars(args).copy()
    provider = result.get("model") or config["provider"]
    if provider in {"local", "hf"}:
        fields["model"] = "hf_model"
    for key, target in fields.items():
        if key in config and result.get(target) is None:
            result[target] = config[key]
    if "api_key_env" in config and provider in {"openai", "anthropic", "api"}:
        secret = os.getenv(config["api_key_env"])
        if not secret:
            raise ValueError("The API key environment variable named in the config is not set.")
        prefix = "ANTHROPIC" if provider == "anthropic" else "OPENAI"
        os.environ[prefix + "_API_KEY"] = secret
    return Namespace(**result)
