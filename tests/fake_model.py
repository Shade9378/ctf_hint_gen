import json


class FakeModelClient:
    def __init__(self, *queued, responses=None):
        if queued and responses is not None:
            raise ValueError("Supply queued responses or responses=, not both.")
        self.responses = iter(responses if responses is not None else queued)
        self.prompts = []

    def generate(self, prompt):
        self.prompts.append(prompt)
        try:
            response = next(self.responses)
        except StopIteration:
            raise AssertionError("Unexpected model call after all fake responses were consumed.") from None
        return json.dumps(response)
