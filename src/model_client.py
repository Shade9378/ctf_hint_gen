import os
from typing import Optional

from anthropic import Anthropic


class ModelClient:
    """
    Thin Claude wrapper.

    Project components call:
        model_client.generate(prompt) -> str
    """

    def __init__(
        self,
        *,
        model: str = "claude-sonnet-4-5",
        api_key: Optional[str] = None,
        max_tokens: int = 8192,
        temperature: float = 0.2,
    ):
        self.client = Anthropic(
            api_key=api_key or os.environ.get("ANTHROPIC_API_KEY")
        )
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature

    def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
    ) -> str:
        kwargs = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
        }

        if system:
            kwargs["system"] = system

        response = self.client.messages.create(**kwargs)
        if getattr(response, "stop_reason", None) == "max_tokens":
            raise ValueError("Model response was truncated; increase max_tokens for this graph.")

        text_parts = []

        for block in response.content:
            if getattr(block, "type", None) == "text":
                text_parts.append(block.text)

        return "\n".join(text_parts).strip()
