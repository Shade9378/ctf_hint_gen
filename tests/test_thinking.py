import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.local_model import HuggingFaceModelClient, ThinkingGrammar, split_thinking_tokens, local_grammar_schema


class TokenIds:
    def __init__(self, tokens):
        self.tokens = tokens
        self.shape = (1, len(tokens))

    def __getitem__(self, key):
        row, column = key
        if isinstance(column, slice):
            return TokenIds(self.tokens[column])
        return SimpleNamespace(item=lambda: self.tokens[column])


class ThinkingTests(unittest.TestCase):
    def test_per_call_token_limit_reaches_generation_and_respects_context(self):
        from contextlib import nullcontext

        class Tensor(TokenIds):
            def __getitem__(self, key):
                result = super().__getitem__(key)
                return Tensor(result.tokens) if isinstance(result, TokenIds) else result

            def tolist(self):
                return self.tokens

        class Inputs(dict):
            def to(self, device):
                return self

        class Processor:
            def __init__(self, grammar):
                pass

        client = HuggingFaceModelClient(enable_thinking=False)
        client.tokenizer = Mock(return_value=Inputs(input_ids=Tensor([1])))
        client.tokenizer.decode.return_value = "{}"
        client.model = Mock(device="cpu", config=SimpleNamespace(max_position_embeddings=10000))
        client.model.generate.return_value = Tensor([1, 2])
        client.grammar_compiler = Mock()
        modules = {"torch": SimpleNamespace(inference_mode=nullcontext),
                   "xgrammar.contrib.hf": SimpleNamespace(LogitsProcessor=Processor),
                   "transformers": SimpleNamespace(StoppingCriteria=object)}
        with patch.dict("sys.modules", modules), patch.object(client, "_load"):
            self.assertEqual(client.generate_structured("test", {}, max_new_tokens=17), {})
            self.assertEqual(client.model.generate.call_args.kwargs["max_new_tokens"], 17)
            self.assertEqual(client.last_usage["max_output_tokens"], 17)
            client.generate_structured("test", {})
            self.assertEqual(client.model.generate.call_args.kwargs["max_new_tokens"], 8192)
            with self.assertRaisesRegex(ValueError, "exceeds the model context"):
                client.generate_structured("test", {}, max_new_tokens=10000)
            self.assertEqual(client.model.generate.call_count, 2)
            with self.assertRaisesRegex(ValueError, "requested response schema"):
                client.generate_structured("test", {"type": "object", "required": ["needed"]}, max_new_tokens=17)
        self.assertEqual(client.max_new_tokens, 8192)

    def test_local_grammar_preserves_input_output_requirement_without_mutating_schema(self):
        import copy
        from jsonschema import Draft202012Validator, ValidationError
        from src.common.model_json import NODE_SCHEMA
        from tests.test_architecture import node, hints
        before = copy.deepcopy(NODE_SCHEMA)
        transformed = local_grammar_schema(NODE_SCHEMA)
        self.assertEqual(NODE_SCHEMA, before)
        action = node("action", "temporary", children=["state"])
        action.pop("prerequisites")
        action["join_mode"] = action.pop("prerequisite_mode")
        action.pop("output_evidence")
        action["input_evidence"] = "inspect"
        action["verification_hints"] = hints()
        Draft202012Validator(transformed).validate(action)
        action.pop("verification_hints")
        with self.assertRaises(ValidationError):
            Draft202012Validator(transformed).validate(action)

    def test_json_grammar_starts_only_after_generated_thinking_end(self):
        captured = []

        def grammar(ids, scores):
            captured.append(ids.tokens)
            return "masked"

        gate = ThinkingGrammar(grammar, prompt_tokens=2, end_token=9)
        self.assertEqual(gate(TokenIds([1, 9]), "unmasked"), "unmasked")
        self.assertEqual(gate(TokenIds([1, 9, 3, 4]), "unmasked"), "unmasked")
        self.assertEqual(captured, [])
        self.assertEqual(gate(TokenIds([1, 9, 3, 4, 9]), "unmasked"), "masked")
        self.assertEqual(captured, [[]])
        self.assertEqual(gate(TokenIds([1, 9, 3, 4, 9, 5]), "unmasked"), "masked")
        self.assertEqual(captured[-1], [5])

    def test_reasoning_tokens_are_separate_from_json_tokens(self):
        reasoning, answer = split_thinking_tokens([1, 2, 9, 3, 4], 9)
        self.assertEqual(reasoning, [1, 2])
        self.assertEqual(answer, [3, 4])

    def test_unfinished_thinking_never_becomes_an_action(self):
        with self.assertRaisesRegex(ValueError, "no JSON action was executed"):
            split_thinking_tokens([1, 2, 3], 9)

    def test_failed_model_initialization_can_be_retried(self):
        tokenizer = Mock()
        model = Mock()
        model.to.return_value = model
        model.config.vocab_size = 10
        compiler = Mock(side_effect=[RuntimeError("compiler failed"), Mock()])
        modules = {
            "torch": SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False), float32="float32"),
            "transformers": SimpleNamespace(AutoTokenizer=SimpleNamespace(from_pretrained=Mock(return_value=tokenizer)),
                                            AutoModelForCausalLM=SimpleNamespace(from_pretrained=Mock(return_value=model))),
            "xgrammar": SimpleNamespace(TokenizerInfo=SimpleNamespace(from_huggingface=Mock()), GrammarCompiler=compiler),
        }
        client = HuggingFaceModelClient()
        with patch.dict("sys.modules", modules):
            with self.assertRaisesRegex(RuntimeError, "compiler failed"):
                client._load()
            self.assertIsNone(client.model)
            self.assertIsNone(client.tokenizer)
            client._load()
        self.assertIs(client.model, model)
        self.assertIs(client.tokenizer, tokenizer)
        self.assertEqual(compiler.call_count, 2)


if __name__ == "__main__":
    unittest.main()
