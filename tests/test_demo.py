import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.common.milestones import normalize_model
from src.common.model_json import response_text, GRAPH_SCHEMA
from src.demo.catalog import ROOT, challenges, select, digest, flags_in
from src.demo.reference_steps import reference_steps
from src.demo.runtime import stage, rule_model


class DemoTests(unittest.TestCase):
    def test_all_nine_models_have_distinct_four_level_hints_without_flag_values(self):
        from src.common.milestones import HINT_LEVELS
        from src.demo.hints import HINTS
        self.assertEqual(set(HINTS), set(challenges()))
        for cid in challenges():
            model = rule_model(cid)
            self.assertEqual(len(HINTS[cid]), len(reference_steps(cid)))
            for node in model["milestones"]:
                hints = [node["hints"][level] for level in HINT_LEVELS]
                self.assertEqual(len(set(hints)), 4)
                for hint in hints:
                    self.assertGreater(len(hint.split()), 6)
                    self.assertFalse(flags_in(hint), hint)
                    self.assertTrue(hint.isascii(), hint)

    def test_nine_challenges_cover_every_category_and_tier(self):
        specs = list(challenges().values())
        self.assertEqual(len(specs), 9)
        for category in ("Cryptography", "Reverse Engineering", "Forensics"):
            self.assertEqual({s["difficulty"] for s in specs if s["category"] == category},
                             {"easy", "medium", "hard"})

    def test_each_reference_path_has_multiple_steps(self):
        for cid in challenges():
            with self.subTest(challenge=cid):
                self.assertGreaterEqual(len(reference_steps(cid)), 3)
                model = normalize_model(rule_model(cid), require_graph=True)
                self.assertTrue(any(n["is_success"] for n in model["milestones"]))

    def test_supplied_folder_aliases_are_preserved(self):
        self.assertEqual(select("operation_oni")["source_dir"].name, "op_oni")
        self.assertEqual(select("bloat_py")["source_dir"].name, "bload_py")
        self.assertIn("webnet1-capture.pcap", select("webnet1")["files"])

    def test_both_original_and_current_flag_wrappers(self):
        self.assertEqual(flags_in("picoCTF{old} academy{new}"), ["picoCTF{old}", "academy{new}"])
        self.assertEqual(flags_in("academy{line\nbreak}"), [])

    def test_hash_checker_format_is_supported(self):
        from src.components.flag_checker import make_flag_checker
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "checker.json"
            path.write_text(json.dumps({"flag_sha256": digest("academy{example}")}))
            checker = make_flag_checker(path)
            self.assertTrue(checker("academy{example}"))
            self.assertFalse(checker("picoCTF{example}"))

    def test_staging_copies_only_allowlisted_public_files(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            base = Path(folder)
            source = base / "source"
            source.mkdir()
            (source / "message.txt").write_text("2 3 4")
            (source / "private_solution.json").write_text("do not copy")
            destination = base / "backend"
            with patch("src.demo.runtime.select", return_value={
                "id":"basic_mod2", "title":"test", "context":"public context",
                "source_dir":source, "files":["message.txt"], "flag_pattern":r"academy\{[^}]+\}"}), patch(
                "src.demo.runtime.challenge_dir", return_value=destination):
                public = stage("basic_mod2")
            self.assertEqual({p.name for p in public.iterdir()}, {"message.txt", "CHALLENGE.md"})
            self.assertTrue((destination / "rule_model.json").exists())

    def test_cleanup_refuses_unrelated_docker_resources(self):
        from src.demo.runtime import stop
        from types import SimpleNamespace
        inspected = SimpleNamespace(returncode=0, stdout=json.dumps([{"Config":{"Labels":{}}}]))
        with patch("src.demo.runtime.docker", return_value=inspected) as call:
            with self.assertRaises(ValueError):
                stop({"id":"example", "container":"unrelated"})
        self.assertEqual(call.call_args.args, ("inspect", "unrelated"))

    def test_staging_changed_artifacts_preserves_the_previous_snapshot(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            base = Path(folder)
            source = base / "source"
            source.mkdir()
            (source / "message.txt").write_text("original")
            destination = base / "backend"
            spec = {"id": "basic_mod2", "title": "Test", "context": "Instructions",
                    "source_dir": source, "files": ["message.txt"], "flag_pattern": r"academy\{[^}]+\}"}
            with patch("src.demo.runtime.select", return_value=spec), patch(
                "src.demo.runtime.challenge_dir", return_value=destination):
                public = stage("basic_mod2")
                manifest = (destination / "manifest.json").read_bytes()
                (source / "message.txt").write_text("changed")
                with self.assertRaisesRegex(ValueError, "artifacts changed"):
                    stage("basic_mod2")
            self.assertEqual((public / "message.txt").read_text(), "original")
            self.assertEqual((destination / "manifest.json").read_bytes(), manifest)

    def test_cleanup_attempts_other_resources_and_reports_failed_removal(self):
        from src.demo.runtime import stop
        from types import SimpleNamespace
        calls = []

        def docker(*args, **kwargs):
            calls.append(args)
            if args[:2] == ("network", "inspect"):
                return SimpleNamespace(returncode=0, stdout=json.dumps([{"Labels": {"hint_gen.demo": "1"}}]))
            if args[0] == "inspect":
                return SimpleNamespace(returncode=0, stdout=json.dumps([{"Config": {"Labels": {"hint_gen.demo": "1"}}}]))
            if args == ("rm", "-f", "student"):
                return SimpleNamespace(returncode=1, stderr="resource busy")
            return SimpleNamespace(returncode=0)

        with patch("src.demo.runtime.docker", side_effect=docker):
            with self.assertRaisesRegex(RuntimeError, "resource busy"):
                stop({"id": "test", "container": "student", "target": "target", "network": "network", "persistent": False})
        self.assertIn(("rm", "-f", "target"), calls)
        self.assertIn(("network", "rm", "network"), calls)

    def test_unavailable_docker_is_not_treated_as_an_absent_resource(self):
        from src.demo.runtime import remove_container
        from types import SimpleNamespace
        with patch("src.demo.runtime.docker", return_value=SimpleNamespace(
            returncode=1, stderr="Cannot connect to the Docker daemon")):
            with self.assertRaisesRegex(RuntimeError, "Could not inspect"):
                remove_container("owned-resource")

    def test_graph_schema_allows_action_nodes_and_full_oni_path(self):
        from jsonschema import Draft202012Validator
        graph = rule_model("operation_oni")
        public = {key: graph[key] for key in ("challenge_id", "challenge_name", "success_evidence")}
        fields = set(GRAPH_SCHEMA["properties"]["milestones"]["items"]["properties"])
        public["milestones"] = [{key: value for key, value in node.items() if key in fields}
                                for node in graph["milestones"]]
        Draft202012Validator(GRAPH_SCHEMA).validate(public)
        self.assertEqual(len(public["milestones"]), 12)

    def test_model_schema_is_used_without_an_api_key(self):
        class StructuredFake:
            def generate_structured(self, prompt, schema):
                self.schema = schema
                return {"marker": "local"}
        model = StructuredFake()
        self.assertEqual(json.loads(response_text(model, "test", GRAPH_SCHEMA)), {"marker":"local"})
        self.assertIs(model.schema, GRAPH_SCHEMA)


if __name__ == "__main__":
    unittest.main()
