import argparse

from src.components.llm.controller import LLMController
from tests.fake_model import FakeModelClient


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Controller smoke test")
    parser.add_argument("--container", default="llm_shell")
    args = parser.parse_args()
    fake_model = FakeModelClient(
        responses=[
            {
                "action": "run_command",
                "cmd": "ls -la",
                "summary": "Inspect the challenge directory.",
            },
            {
                "action": "run_command",
                "cmd": "pwd",
                "summary": "Check current directory.",
            },
            {
                "action": "stop",
                "reason": "Fake test completed.",
            },
        ]
    )

    controller = LLMController(
        model_client=fake_model,
        container_name=args.container,
        max_steps=5,
    )


    result = controller.run(
        challenge_context="Fake challenge context for testing."
    )

    print("\nFinal result:")
    print(result)