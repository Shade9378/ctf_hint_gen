import os


def configured_model():
    provider = os.getenv("WEB_MODEL", "hf")
    if provider in {"hf", "local"}:
        from src.local_model import HuggingFaceModelClient, DEFAULT_MODEL
        return HuggingFaceModelClient(model=os.getenv("WEB_HF_MODEL") or DEFAULT_MODEL,
                                     device=os.getenv("WEB_MODEL_DEVICE", "auto"))
    if provider in {"api", "openai", "anthropic"}:
        from src.api_model import APIModelClient
        return APIModelClient.from_environment("compatible" if provider == "api" else provider)
    if provider == "none":
        return None
    raise ValueError("WEB_MODEL must be local, hf, openai, anthropic, api or none.")
