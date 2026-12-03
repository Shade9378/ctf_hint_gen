import argparse
import os
import sys
from getpass import getpass

import uvicorn


def configure_model(args):
    from src.web.config import load_config
    args = load_config(args)
    provider = args.model or os.getenv("WEB_MODEL")
    if provider is None and sys.stdin.isatty():
        choices = {"": "local", "1": "local", "2": "openai", "3": "anthropic", "4": "api", "5": "none",
                   "local": "local", "openai": "openai", "anthropic": "anthropic", "api": "api", "none": "none"}
        while provider is None:
            answer = input("Model backend: [1] Local SLM [2] OpenAI [3] Anthropic [4] Compatible API [5] Rule-based only (1): ").strip().lower()
            provider = choices.get(answer)
            if provider is None:
                print("Choose 1, 2, 3, 4 or 5.")
    provider = provider or "local"
    os.environ["WEB_MODEL"] = provider
    if args.hf_model:
        os.environ["WEB_HF_MODEL"] = args.hf_model
    if args.device:
        os.environ["WEB_MODEL_DEVICE"] = args.device
    for key, value in (("LLM_API_MODEL", args.api_model), ("LLM_API_BASE_URL", args.api_base_url),
                       ("LLM_API_TOKEN_FIELD", args.api_token_field), ("LLM_API_RESPONSE_FORMAT", args.api_format),
                       ("LLM_API_THINKING", getattr(args, "api_thinking", None)),
                       ("LLM_API_REASONING_EFFORT", getattr(args, "reasoning_effort", None))):
        if value:
            os.environ[key] = value
    if provider in {"api", "openai", "anthropic"} and sys.stdin.isatty():
        prefix = "ANTHROPIC" if provider == "anthropic" else "OPENAI"
        if not (os.getenv("LLM_API_MODEL") or os.getenv(prefix + "_MODEL")):
            os.environ["LLM_API_MODEL"] = input("API model ID: ").strip()
        if not (os.getenv("LLM_API_KEY") or os.getenv(prefix + "_API_KEY")):
            os.environ["LLM_API_KEY"] = getpass("API key (hidden, kept in this process only): ").strip()
    from src.model_provider import configured_model
    model = configured_model()
    label = {"api": "Compatible API", "openai": "OpenAI", "anthropic": "Anthropic"}.get(provider, "Local SLM")
    print("Model backend: " + ("Rule-based only" if model is None else label + " - " + model.model_name), flush=True)


def main():
    parser = argparse.ArgumentParser(description="Run the local CTF webshell with one session-owning worker.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    parser.add_argument("--config", help="Path to a JSON model config; explicit CLI options override its values")
    parser.add_argument("--model", choices=["local", "hf", "openai", "anthropic", "api", "none"],
                        help="Model backend; asks at interactive startup if WEB_MODEL is unset")
    parser.add_argument("--hf-model", help="Hugging Face model ID for local mode")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"])
    parser.add_argument("--api-model", help="Provider model ID, or set LLM_API_MODEL")
    parser.add_argument("--api-base-url", help="OpenAI-compatible base URL, including /v1 when needed")
    parser.add_argument("--api-token-field", choices=["max_completion_tokens", "max_tokens"])
    parser.add_argument("--api-format", choices=["json_object", "json_schema"])
    parser.add_argument("--api-thinking", choices=["adaptive", "enabled", "disabled"],
                        help="Anthropic thinking mode; defaults to adaptive (use enabled for older models)")
    parser.add_argument("--reasoning-effort", help="Optional provider-supported reasoning effort")
    args = parser.parse_args()
    try:
        configure_model(args)
    except ValueError as exc:
        parser.error(str(exc))
    uvicorn.run("src.web.app:create_app", factory=True, host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
