import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from src.model_provider import configured_model
from src.web.__main__ import configure_model, main
from src.web.config import load_config


class StartupConfigTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "demo.json"

    def args(self, **overrides):
        return Namespace(**{**dict(config=str(self.path), model=None, hf_model=None, device=None,
            api_model=None, api_base_url=None, api_token_field=None, api_format=None,
            api_thinking=None, reasoning_effort=None), **overrides})

    def write(self, config):
        self.path.write_text(json.dumps(config))

    def test_config_selects_local_without_menu_or_api_credentials(self):
        self.write({"provider": "local", "model": "Qwen/Qwen3-1.7B", "device": "cpu"})
        with patch.dict(os.environ, {}, clear=True), patch("builtins.input", side_effect=AssertionError("Prompted")), \
                patch("src.web.__main__.sys.stdin.isatty", return_value=True), redirect_stdout(io.StringIO()):
            configure_model(self.args())
            model = configured_model()
            self.assertEqual(model.model_name, "Qwen/Qwen3-1.7B")
            self.assertEqual(model.device_requested, "cpu")

    def test_api_config_maps_provider_model_and_custom_key_environment(self):
        for provider in ("openai", "anthropic"):
            self.write({"provider": provider, "model": "chosen-model", "api_key_env": "DEMO_KEY"})
            with patch.dict(os.environ, {"DEMO_KEY": "test-secret", "WEB_MODEL": "local"}, clear=True), \
                    patch("builtins.input", side_effect=AssertionError("Prompted")), \
                    patch("src.web.__main__.sys.stdin.isatty", return_value=True), redirect_stdout(io.StringIO()):
                configure_model(self.args())
                model = configured_model()
                self.assertEqual(model.provider, provider)
                self.assertEqual(model.model_name, "chosen-model")
                self.assertEqual(model.api_key, "test-secret")

    def test_explicit_cli_flags_override_file_values(self):
        self.write({"provider": "anthropic", "model": "file-model", "thinking": "adaptive"})
        args = load_config(self.args(model="openai", api_model="cli-model"))
        self.assertEqual(args.model, "openai")
        self.assertEqual(args.api_model, "cli-model")

    def test_missing_key_or_invalid_config_fails_without_echoing_contents(self):
        for config in ({"provider": "openai", "api_key_env": "MISSING_KEY"},
                       {"provider": "typo"}, {"provider": "local", "device": "typo"},
                       {"provider": "openai", "api_key": "test-secret"},
                       {"provider": "openai", "model": 123}, [], {}):
            self.write(config)
            with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError) as caught:
                load_config(self.args())
            self.assertNotIn("test-secret", str(caught.exception))
        self.path.write_text("invalid JSON test-secret")
        with self.assertRaises(ValueError) as caught:
            load_config(self.args())
        self.assertNotIn("test-secret", str(caught.exception))

    def test_config_argument_reaches_launcher_before_uvicorn(self):
        self.write({"provider": "none"})
        with patch.dict(os.environ, {}, clear=True), \
                patch("sys.argv", ["src.web", "--config", str(self.path), "--port", "8000"]), \
                patch("src.web.__main__.uvicorn.run") as run, redirect_stdout(io.StringIO()):
            main()
            self.assertEqual(os.environ["WEB_MODEL"], "none")
            self.assertEqual(run.call_args.kwargs["port"], 8000)


if __name__ == "__main__":
    unittest.main()
