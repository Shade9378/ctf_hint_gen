import copy
import json
import threading
import time
import queue
import shlex
from itertools import count

from src.common.logger import MemoryLogger, timestamp
from src.components.llm.controller import LLMController
from src.components.llm.milestone_gen import LLMMilestoneGenerator
from src.components.llm.solution_builder import build_solution
from src.demo.catalog import check_answer, hint_context, select
from src.common.milestones import learner_events
from src.demo.runtime import start, stop
from src.systems.hybrid import HybridSystem


class GenerationCancelled(RuntimeError):
    pass


def append_event(workspace, system, event):
    if workspace.cancelled.is_set():
        return
    event = copy.deepcopy(event)
    event["time"] = timestamp()
    kind = event.get("event", event.get("action_type", "event"))
    if event.get("exit_code") not in {None, 0} or any(word in kind for word in ("error", "failed", "rejected", "limit_reached", "cancel")):
        group = "error"
    elif kind in {"solution_verified", "milestone_model_ready", "generation_completed"}:
        group = "success"
    elif "retriev" in kind:
        group = "retrieval"
    elif kind in {"request", "response", "llm_response", "reasoning", "model_usage"}:
        group = "model"
    elif kind in {"llm_command", "solver_start", "attempt_start"}:
        group = "execution"
    else:
        group = "info"
    event["group"] = group
    with workspace.panel_lock:
        if not workspace.cancelled.is_set():
            workspace.panel_logs[system].append(event)


def progress_panel(workspace, system):
    engine = workspace.shell.hybrid_system if system == "hybrid" else workspace.shell.rulebased_system
    if engine is None:
        return None
    result = engine.run(student_logs=workspace.shell.logger.read())
    state = result.get("student_state", {})
    goals = {node["id"]: node["goal"] for node in engine.progress_model["milestones"]}
    reached = [item for item in state.get("milestones", []) if item.get("reached") or item.get("attempted")]
    reached.sort(key=lambda item: item.get("entry_index") if item.get("entry_index") is not None else -1)
    current = reached[-1] if reached else None
    return {
        "current": {"id": current["id"], "goal": goals[current["id"]], "status": current["status"]} if current else None,
        "evidence": [{"id": item["id"], "source": item.get("matched_source"), "text": item.get("matched_text"),
                      "command": item.get("cmd")} for item in reached if item.get("matched_text")],
        "next": [{"id": mid, "goal": goals[mid], "recommended": bool(state.get("next_milestone"))
                  and mid == state["next_milestone"]["id"]} for mid in state.get("ready_milestones", [])],
        "completion_plan": state.get("completion_plan"),
        "solved": state.get("solved", False),
    }


def panel_data(workspace, system):
    if system == "rulebased":
        return {"system": system, "progress": progress_panel(workspace, system)}
    with workspace.panel_lock:
        result = {"system": system, "events": copy.deepcopy(workspace.panel_logs[system])}
        if system == "llm":
            result["running"] = workspace.llm_running
        if system == "hybrid":
            result.update(status=workspace.hybrid_status, error=workspace.hybrid_error,
                          max_steps=workspace.hybrid_steps, max_loops=workspace.hybrid_loops,
                          max_time_seconds=workspace.hybrid_time_seconds,
                          solution_paths=workspace.hybrid_paths,
                          verified_solutions=len(workspace.verified_solutions),
                          model_ready=workspace.shell.hybrid_system is not None)
    if system == "hybrid":
        result["progress"] = progress_panel(workspace, system)
    return result


class SessionModel:
    def __init__(self, model, workspace, *, observe=True, budget=None):
        self.model = model
        self.workspace = workspace
        self.observe = observe
        self.logs_model_responses = observe
        self.solve_attempt = None
        self.budget = budget

    def is_set(self):
        event = self.workspace.hybrid_cancel if self.observe else self.workspace.llm_cancel
        return self.workspace.cancelled.is_set() or event.is_set() or (self.budget is not None and self.budget.is_set())

    def check(self):
        if self.workspace.cancelled.is_set():
            raise GenerationCancelled("Session closed.")
        if self.budget:
            self.budget.check()
        if self.is_set():
            raise GenerationCancelled("Generation cancelled.")

    def generate_structured(self, prompt, schema):
        self.check()
        if self.observe:
            append_event(self.workspace, "hybrid", {"event": "request", "prompt": prompt,
                         "solve_attempt": self.solve_attempt})
        if hasattr(self.model, "generate_structured"):
            kwargs = {"cancel_event": self.budget or self} if getattr(self.model, "supports_cancellation", False) else {}
            if getattr(self.model, "supports_reasoning_observer", False):
                kwargs["observer"] = lambda event: append_event(self.workspace, "hybrid" if self.observe else "llm",
                    {**event, "solve_attempt": self.solve_attempt})
            if getattr(self.model, "supports_output_limit", False):
                kwargs["max_new_tokens"] = self.workspace.max_output_tokens
            try:
                result = self.model.generate_structured(prompt, schema, **kwargs)
            except RuntimeError:
                self.check()
                raise
        else:
            result = json.loads(self.model.generate(prompt))
        self.check()
        if self.observe:
            append_event(self.workspace, "hybrid", {"event": "response", "response": result,
                         "solve_attempt": self.solve_attempt})
        return result


class GenerationBudget:
    def __init__(self, workspace, seconds):
        self.workspace = workspace
        self.seconds = seconds
        self.deadline = time.monotonic() + seconds if seconds is not None else None
        self.expired = threading.Event()
        self.finished = threading.Event()
        self.cancel_event = workspace.hybrid_cancel

    def is_set(self):
        return (self.workspace.cancelled.is_set() or self.cancel_event.is_set() or self.expired.is_set()
                or (self.deadline is not None and time.monotonic() >= self.deadline))

    def check(self):
        if self.workspace.cancelled.is_set():
            raise GenerationCancelled("Session closed.")
        if self.expired.is_set() or (self.deadline is not None and time.monotonic() >= self.deadline):
            raise TimeoutError(f"Generation exceeded its {self.seconds}-second time limit.")
        if self.cancel_event.is_set():
            raise GenerationCancelled("Generation cancelled.")

    def expire(self):
        if self.finished.is_set() or self.workspace.cancelled.is_set() or self.cancel_event.is_set():
            return
        self.expired.set()
        with self.workspace.panel_lock:
            if self.workspace.hybrid_status != "generating":
                return
            self.workspace.hybrid_error = "Time limit reached; stopping the solve..."
        append_event(self.workspace, "hybrid", {"event": "time_limit_reached", "max_time_seconds": self.seconds})
        with self.workspace.resource_lock:
            solvers = list(self.workspace.solvers)
        for solver in solvers:
            try:
                stop(solver)
            except Exception as exc:
                append_event(self.workspace, "hybrid", {"event": "cleanup_error", "message": str(exc)})


class BudgetRetriever:
    def __init__(self, retriever, budget):
        self.retriever = retriever
        self.budget = budget

    def retrieve(self, query):
        self.budget.check()
        results = queue.Queue()
        retriever = self.retriever

        def retrieve():
            try:
                results.put((True, retriever.retrieve(query)))
            except Exception as exc:
                results.put((False, exc))

        threading.Thread(target=retrieve, daemon=True).start()
        while True:
            self.budget.check()
            try:
                success, value = results.get(timeout=.1)
                if not success:
                    raise value
                self.budget.check()
                return value
            except queue.Empty:
                continue


def solution_commands(solution):
    return [entry for entry in learner_events(solution["history"])
            if entry.get("cmd") and entry.get("exit_code") in {None, 0}]


def solution_key(solution):
    return [shlex.split(entry["cmd"]) for entry in solution_commands(solution)]


def previous_paths(solutions):
    paths = []
    for solution in solutions:
        flag = solution["verified_flag"]
        paths.append({"commands": [{"cmd": entry["cmd"].replace(flag, "[flag omitted]"),
            "output": str(entry.get("output") or "").replace(flag, "[flag omitted]")}
            for entry in solution_commands(solution)]})
    return paths


def generate_hybrid(manager, workspace, max_steps=None, max_loops=None, max_time_seconds=None,
                    solution_paths=1):
    budget = GenerationBudget(workspace, max_time_seconds)
    timer = None
    if max_time_seconds is not None:
        timer = threading.Timer(max_time_seconds, budget.expire)
        timer.daemon = True
        timer.start()
    last_error = "No verified solution was found."
    integrated = 0
    rejected_flags = set()
    try:
        cid = workspace.session["challenge_id"]
        model = SessionModel(manager.model, workspace, budget=budget)
        target_paths = solution_paths

        def integrate(solution, attempt):
            model.solve_attempt = attempt
            existing = workspace.shell.hybrid_system.progress_model if workspace.shell.hybrid_system else None
            graph = LLMMilestoneGenerator(model).generate(solution=solution, challenge_id=cid,
                challenge_name=select(cid)["title"], challenge_context=hint_context(cid), existing_model=existing)
            budget.check()
            with workspace.panel_lock:
                if workspace.cancelled.is_set():
                    raise GenerationCancelled("Session closed.")
                workspace.shell.hybrid_system = HybridSystem(milestone_model=graph)
                workspace.hint_usage = {key: used for key, used in workspace.hint_usage.items() if key[0] != "hybrid"}
            append_event(workspace, "hybrid", {"event": "milestone_model_ready", "solve_attempt": attempt, "model": graph})

        for saved in list(workspace.verified_solutions):
            budget.check()
            integrate(saved, None)
            integrated += 1
        append_event(workspace, "hybrid", {"event": "solver_start", "max_steps": max_steps,
            "max_loops": max_loops, "max_time_seconds": max_time_seconds,
            "solution_paths": solution_paths})
        for attempt in count(1):
            if target_paths is not None and len(workspace.verified_solutions) >= target_paths:
                break
            if max_loops is not None and attempt > max_loops:
                break
            budget.check()
            solver = None
            append_event(workspace, "hybrid", {"event": "attempt_start", "solve_attempt": attempt})
            try:
                with manager.provision_lock:
                    budget.check()
                    solver = start(cid, role="web-solver", persistent=False)
                    with workspace.resource_lock:
                        workspace.solvers.append(solver)
                budget.check()
                model.solve_attempt = attempt
                controller = LLMController(model, container_name=solver["container"], max_steps=max_steps,
                    retriever=BudgetRetriever(workspace.shell.retriever, budget),
                    flag_checker=lambda flag: check_answer(cid, flag), max_probe_output=4000,
                    previous_solutions=previous_paths(workspace.verified_solutions),
                    rejected_flags=rejected_flags,
                    logger=MemoryLogger(observer=lambda event, current=attempt:
                        append_event(workspace, "hybrid", {**event, "solve_attempt": current})))
                result = controller.run(challenge_context=hint_context(cid))
                budget.check()
                solution = build_solution(controller_result=result)
                if not solution.get("execution_verified"):
                    raise ValueError(result.get("reason", "The solver did not verify a solution within the step limit."))
                flag = solution.get("verified_flag")
                if not flag or not any(flag in str(entry.get("output") or "") for entry in solution_commands(solution)):
                    raise ValueError("The verified flag must occur in successful executed command output.")
                if any(solution_key(solution) == solution_key(saved) for saved in workspace.verified_solutions):
                    append_event(workspace, "hybrid", {"event": "duplicate_path_rejected", "solve_attempt": attempt})
                    continue
                with workspace.panel_lock:
                    budget.check()
                    workspace.verified_solutions.append(copy.deepcopy(solution))
                append_event(workspace, "hybrid", {"event": "solution_verified", "solve_attempt": attempt,
                    "steps": len(solution["history"]), "saved_paths": len(workspace.verified_solutions)})
                integrate(solution, attempt)
                integrated += 1
            except (TimeoutError, RuntimeError):
                budget.check()
                raise
            except Exception as exc:
                last_error = str(exc)
                append_event(workspace, "hybrid", {"event": "attempt_failed", "solve_attempt": attempt, "message": last_error})
            finally:
                if solver:
                    stop(solver)
                    with workspace.resource_lock:
                        if solver in workspace.solvers:
                            workspace.solvers.remove(solver)
        budget.check()
        if (not workspace.verified_solutions or workspace.shell.hybrid_system is None
                or integrated < len(workspace.verified_solutions)):
            raise ValueError(last_error)
        with workspace.panel_lock:
            workspace.hybrid_status = "ready"
        found = len(workspace.verified_solutions)
        append_event(workspace, "hybrid", {"event": "generation_completed", "verified_solutions": found,
            "requested_paths": target_paths, "target_reached": target_paths is not None and found >= target_paths})
    except GenerationCancelled:
        if not workspace.cancelled.is_set():
            with workspace.panel_lock:
                workspace.hybrid_status = "cancelled"
                workspace.hybrid_error = None
            append_event(workspace, "hybrid", {"event": "generation_cancelled"})
    except Exception as exc:
        if not workspace.cancelled.is_set():
            with workspace.panel_lock:
                workspace.hybrid_status = "failed"
                workspace.hybrid_error = str(exc)
            append_event(workspace, "hybrid", {"event": "failed", "message": str(exc)})
    finally:
        budget.finished.set()
        if timer is not None:
            timer.cancel()
