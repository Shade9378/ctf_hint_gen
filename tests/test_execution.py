import subprocess
import unittest
from unittest.mock import patch

from src.common.executor import DockerExecutor


class ExecutionTests(unittest.TestCase):
    def test_binary_output_is_rendered_without_losing_exit_status(self):
        real_run = subprocess.run

        def local_shell(command, **kwargs):
            return real_run(["bash", "-lc", command[-1]], **kwargs)

        executor = DockerExecutor("test", cwd="/tmp")
        with patch("src.common.executor.subprocess.run", side_effect=local_shell):
            result = executor.run("printf '\\377'; printf '\\n'; false")
        self.assertIn(chr(0xfffd), result["output"])
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(result["cwd"], "/tmp")

    def test_timeout_preserves_partial_output_and_working_directory(self):
        executor = DockerExecutor("test", cwd="/tmp")
        with patch("src.common.executor.subprocess.run", side_effect=subprocess.TimeoutExpired(
                cmd="docker", timeout=65, output=b"partial output\xff")):
            result = executor.run("sleep 90")
        self.assertEqual(result["exit_code"], 124)
        self.assertIn("partial output", result["output"])
        self.assertIn("timed out", result["output"])
        self.assertEqual(executor.cwd, "/tmp")

    def test_missing_docker_returns_a_terminal_error(self):
        with patch("src.common.executor.subprocess.run", side_effect=FileNotFoundError()):
            result = DockerExecutor("test").run("pwd")
        self.assertEqual(result["exit_code"], 127)
        self.assertIn("Docker", result["output"])
