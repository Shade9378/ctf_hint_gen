import json
import shlex
import threading
from pathlib import Path
from typing import Any, Optional

from src.common.executor import DockerExecutor
from src.common.logger import Logger
from src.common.artifacts import save_json
from src.common.milestones import HINT_LEVELS
from src.components.retrieval import KnowledgeRetriever
from src.components.llm.milestone_gen import LLMMilestoneGenerator

from src.components.flag_checker import make_flag_checker
from src.components.llm.controller import LLMController
from src.components.llm.solution_builder import build_solution

from src.systems.llm import LLMSystem
from src.systems.hybrid import HybridSystem
from src.systems.rule_based import RuleBasedSystem


CONTAINER_NAME = "student_shell"


class StudentShell:
    def __init__(
        self,
        *,
        model_client: Optional[Any] = None,
        challenge_context: str = "",
        private_challenge_path: Optional[str | Path] = None,
        solution_path: Optional[str | Path] = None,
        solution_model_path: Optional[str | Path] = None,
        container_name: str = CONTAINER_NAME,
        max_solver_steps: int = 30,
        prewarm_solution: bool = True,
        hybrid_model_path: Optional[str | Path] = None,
        retriever: Optional[Any] = None,
        solver_container_name: str = "llm_shell",
        flag_checker: Optional[Any] = None,
        log_folder: str = "student",
        debug: bool = False,
        logger=None,
    ):
        self.shell = DockerExecutor(container_name=container_name)
        self.logger = logger if logger is not None else Logger(folder_name=log_folder)
        self.flag_checker = flag_checker
        self.debug = debug

        self.model_client = model_client
        self.challenge_context = challenge_context
        self.private_challenge_path = (
            Path(private_challenge_path) if private_challenge_path else None
        )
        self.solution_path = Path(solution_path) if solution_path else None
        self.solution_model_path = (
            Path(solution_model_path) if solution_model_path else None
        )
        self.max_solver_steps = max_solver_steps
        self.hybrid_model_path = (Path(hybrid_model_path) if hybrid_model_path else
                                  self.solution_path.with_suffix(".milestones.json") if self.solution_path else None)
        self.retriever = retriever or KnowledgeRetriever()
        self.solver_container_name = solver_container_name
        self.model_status = "not_started"
        self.model_error = None

        self.llm_system = None
        self.hybrid_system = None
        self.rulebased_system = None

        self.solution_thread: Optional[threading.Thread] = None
        self.solution_status = "not_started"
        self.solution_error: Optional[str] = None
        self.solution_lock = threading.Lock()

        self.logger.event(
            action_type="system_start",
            output=f"Client shell started. Container={container_name}",
            cwd=self.shell.cwd,
            container=container_name,
        )

        if prewarm_solution:
            self.start_solution_generation()

    def run_command(self, cmd: str) -> dict:
        if self.llm_system is not None:
            self.llm_system.clear_cache()
        result = self.shell.run(cmd)

        return self.logger.event(
            action_type="shell_command",
            cmd=result["cmd"],
            output=result["output"],
            exit_code=result["exit_code"],
            cwd=result["cwd"],
            container=result["container"],
        )

    def handle_submission(self, candidate: str) -> dict:
        accepted = self.flag_checker(candidate.strip()) if self.flag_checker else None
        message = "Correct flag." if accepted else "Incorrect flag." if accepted is False else "No backend checker configured."
        return self.logger.event(action_type="flag_submission", output=message, accepted=accepted)

    def start_solution_generation(self, *, force: bool = False) -> None:
        """prepare verified solution and hybrid graph without block learner"""
        if self.solution_thread and self.solution_thread.is_alive():
            return
        if self.solution_path is None:
            self.set_solution_status(status="missing_solution_path", error="solution_path was not provided.")
            return
        if self.model_client is None:
            self.set_solution_status(status="missing_model_client", error="model_client is required for preparation.")
            return
        if (force or not self.solution_path.exists()) and self.private_challenge_path is None:
            self.set_solution_status(status="missing_private_challenge_path", error="private challenge required for verification.")
            return
        self.set_solution_status(status="running")
        self.model_status = "running"

        def worker():
            try:
                if not force and self.solution_path.exists():
                    with self.solution_path.open(encoding="utf-8") as stream:
                        solution = json.load(stream)
                else:
                    controller = LLMController(
                        model_client=self.model_client, max_steps=self.max_solver_steps,
                        container_name=self.solver_container_name, retriever=self.retriever,
                        flag_checker=make_flag_checker(self.private_challenge_path),
                    )
                    result = controller.run(challenge_context=self.challenge_context)
                    solution = build_solution(controller_result=result)
                    if not solution["execution_verified"]:
                        raise ValueError(result.get("reason", "Controller did not verify a solution."))
                    save_json(self.solution_path, solution)
                if not solution.get("execution_verified"):
                    raise ValueError("Cached solution is unverified; regenerate it with force=True.")
                self.set_solution_status(status="ready")
                self.update_hybrid_model(solution)
            except Exception as exc:
                if self.get_solution_status()[0] != "ready":
                    self.set_solution_status(status="failed", error=str(exc))
                self.model_status = "failed"
                self.model_error = str(exc)
                self.logger.event(action_type="solution_preparation_failed", output=str(exc), exit_code=1)

        self.solution_thread = threading.Thread(target=worker, daemon=True)
        self.solution_thread.start()

    def update_hybrid_model(self, solution: dict) -> dict:
        """incorporate verified trace while keep existing solution paths"""
        if self.hybrid_model_path is None:
            raise ValueError("hybrid_model_path or solution_path is required.")
        existing = None
        if self.hybrid_model_path.exists():
            with self.hybrid_model_path.open(encoding="utf-8") as stream:
                existing = json.load(stream)
        model = LLMMilestoneGenerator(self.model_client).generate_to_file(
            solution=solution, output_path=self.hybrid_model_path,
            challenge_context=self.challenge_context, existing_model=existing,
        )
        self.hybrid_system = None
        self.model_status = "ready"
        self.model_error = None
        return model

    def set_solution_status(
        self,
        *,
        status: str,
        error: Optional[str] = None,
    ) -> None:
        with self.solution_lock:
            self.solution_status = status
            self.solution_error = error

    def get_solution_status(self) -> tuple[str, Optional[str]]:
        with self.solution_lock:
            return self.solution_status, self.solution_error

    def handle_hint_request(self, cmd: str) -> dict:
        try:
            parts = shlex.split(cmd)
        except ValueError as e:
            return self.logger.event(
                action_type="hint_request",
                cmd=cmd,
                output=f"Hint command parse error: {e}",
                exit_code=1,
                cwd=self.shell.cwd,
                system_requested=None,
                system_selected=None,
                hint_level=None,
            )

        system_requested = self.parse_requested_system(parts)
        system_type = self.select_system(system_requested)
        hint_level = self.parse_requested_level(parts)

        try:
            result = self.run_hint_system(
                system_type=system_type,
                hint_level=hint_level,
            )
            hint_text = self.format_hint_result(
                result,
                hint_level=hint_level,
            )
            exit_code = 0 if result.get("status") in {"hint_generated", "solved"} else 1
        except Exception as e:
            result = None
            hint_text = f"Hint generation failed: {e}"
            exit_code = 1

        debug_text = (
            f"{hint_text}\n"
            f"[debug] requested_system={system_requested or '(none)'}; "
            f"selected_system={system_type}; "
            f"level={hint_level}; "
            f"solution_status={self.solution_status}; "
            f"log_path={self.logger.log_path}"
        )

        return self.logger.event(
            action_type="hint_request",
            cmd=cmd,
            output=debug_text if self.debug else hint_text,
            exit_code=exit_code,
            cwd=self.shell.cwd,
            system_requested=system_requested,
            system_selected=system_type,
            hint_level=hint_level,
            solution_status=self.solution_status,
            student_log_path=str(self.logger.log_path),
            hint_result=result,
        )

    def parse_requested_system(self, parts: list[str]) -> Optional[str]:
        """
        Supports:
            hint
            hint --sys llm
            hint --sys hybrid
            hint --sys rulebased
            hint --llm
            hint --hybrid
            hint --rulebased
            hint --trad
        """

        aliases = {
            "--llm": "llm",
            "--hybrid": "hybrid",
            "--rulebased": "rulebased",
            "--trad": "rulebased",
        }

        for token, system_type in aliases.items():
            if token in parts:
                return system_type

        if "--sys" in parts:
            sys_index = parts.index("--sys")

            if sys_index + 1 < len(parts):
                return parts[sys_index + 1]

            return None

        return None

    def select_system(self, system_requested: Optional[str]) -> str:
        valid_systems = {"llm", "hybrid", "rulebased"}

        if system_requested in valid_systems:
            return system_requested

        return "rulebased"

    def parse_requested_level(self, parts: list[str]) -> int:
        """
        Supports:
            hint
            hint --level 1
            hint --level 2
            hint --level 3
            hint --level 4
            hint -l 3
        """

        level_flags = ["--level", "-l"]

        for flag in level_flags:
            if flag in parts:
                level_index = parts.index(flag)

                if level_index + 1 >= len(parts):
                    return 1

                try:
                    level = int(parts[level_index + 1])
                except ValueError:
                    return 1

                if level in {1, 2, 3, 4}:
                    return level

                return 1

        return 1

    def run_hint_system(self, *, system_type: str, hint_level: int) -> dict:
        student_logs = self.logger.read()
        if system_type == "llm":
            if self.model_client is None:
                return {"status": "failed", "reason": "model_client is required for llm system."}
            if self.llm_system is None:
                self.llm_system = LLMSystem(model_client=self.model_client)
            return self.llm_system.run(student_state=student_logs, challenge_context=self.challenge_context)
        if system_type == "hybrid":
            if self.hybrid_system is not None:
                return self.hybrid_system.run(student_logs=student_logs, challenge_context=self.challenge_context)
            if self.hybrid_model_path is None or not self.hybrid_model_path.exists():
                return {"status": "solution_not_ready" if self.model_status != "failed" else "failed",
                        "reason": self.model_error or "The verified hybrid milestone model is not ready yet."}
            system = HybridSystem(milestone_path=self.hybrid_model_path)
            self.hybrid_system = system
            return system.run(student_logs=student_logs, challenge_context=self.challenge_context)
        if self.solution_model_path is None and self.rulebased_system is None:
            return {"status": "failed", "reason": "An instructor-authored solution_model_path is required."}
        if self.rulebased_system is None:
            self.rulebased_system = RuleBasedSystem(progress_model_path=self.solution_model_path)
        return self.rulebased_system.run(student_logs=student_logs, challenge_context=self.challenge_context)

    def format_hint_result(self, result: dict, hint_level: int = 1) -> str:
        """
        Display one selected hint level from llm/hybrid/rulebased result.
        """

        if not isinstance(result, dict):
            return str(result)

        status = result.get("status")
        if status == "solved":
            return "Challenge solved; no hint needed."

        failure_statuses = {
            "failed",
            "solver_failed",
            "solver_stopped",
            "solver_max_steps_reached",
            "solver_unknown_status",
            "solution_generation_failed",
        }

        if status in failure_statuses:
            return f"Hint generation failed: {result.get('reason', 'unknown error')}"

        if status == "solution_not_ready":
            return result.get(
                "reason",
                "The solution trace is still being prepared. Try rulebased for now.",
            )

        hint_result = result.get("hint_result", result)

        if not isinstance(hint_result, dict):
            return str(hint_result)

        hints = hint_result.get("hints")

        if isinstance(hints, dict):
            key = HINT_LEVELS[hint_level-1] if 1 <= hint_level <= len(HINT_LEVELS) else HINT_LEVELS[0]
            return hints.get(key, "No hint available.")

        if "hint" in hint_result:
            return str(hint_result["hint"])

        next_milestone = hint_result.get("next_milestone")

        if isinstance(next_milestone, dict):
            if hint_level == 1:
                return next_milestone.get("concept", "No hint available.")

            if hint_level == 2:
                return next_milestone.get("observation", "No hint available.")

            if hint_level == 3:
                return next_milestone.get("tool_used", "No hint available.")

            if hint_level == 4:
                return next_milestone.get("next_cmd", "No hint available.")

        return json.dumps(result, indent=2, ensure_ascii=False)

    def print_solution_status(self) -> None:
        if self.hybrid_model_path and self.hybrid_model_path.exists():
            print("Hybrid milestone model ready.")
            return
        status, error = self.get_solution_status()

        if self.solution_path and self.solution_path.exists():
            print(f"Solution cache found: {self.solution_path}" if self.debug else "Verified solution cache available.")
            return

        if status == "running":
            print("No solution cache found. Generating solution trace in background.")
            return

        if status == "failed":
            print(f"Solution generation failed: {error}")
            return

        if status.startswith("missing_"):
            print(f"Solution generation not started: {error}")
            return

        print("No solution cache found.")

    def repl(self):
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import FileHistory

        print("Client shell started. Type commands. Type 'exit' to quit.")
        print("Request hints with:")
        print("  hint")
        print("  hint --level 2")
        print("  hint --sys rulebased --level 1")
        print("  hint --sys llm --level 3")
        print("  hint --sys hybrid --level 4")
        print("  hint --llm -l 4")
        if self.debug:
            print(f"Logging to: {self.logger.log_path}")
        self.print_solution_status()

        history_path = self.logger.log_path.with_suffix(".history")
        history_path.parent.mkdir(parents=True, exist_ok=True)

        session = PromptSession(
            history=FileHistory(str(history_path))
        )

        while True:
            try:
                cmd = session.prompt(f"ctf:{self.shell.cwd}$ ").strip()
            except EOFError:
                self.logger.event(
                    action_type="system_exit",
                    output="Client shell exited with EOF.",
                    exit_code=0,
                    cwd=self.shell.cwd,
                )
                break

            if not cmd:
                continue

            if cmd in {"exit", "quit"}:
                self.logger.event(
                    action_type="system_exit",
                    cmd=cmd,
                    output="Client shell exited by user.",
                    exit_code=0,
                    cwd=self.shell.cwd,
                )
                print("Exiting client shell.")
                break

            if cmd == "submit" or cmd.startswith("submit "):
                print(self.handle_submission(cmd.partition(" ")[2])["output"])
                continue

            try:
                parts = shlex.split(cmd)
            except ValueError as e:
                print(f"Parse error: {e}")
                continue

            if parts and parts[0] == "hint":
                entry = self.handle_hint_request(cmd)
            else:
                entry = self.run_command(cmd)

            if entry["output"]:
                print(entry["output"])


if __name__ == "__main__":
    shell = StudentShell()
    shell.repl()
