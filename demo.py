import argparse
import json
import subprocess
import re

from src.common.artifacts import save_json
from src.common.model_json import linear_demo_graph
from src.demo.catalog import ROOT, RUNTIME, challenges, select, challenge_dir, check_answer, hint_context
from src.demo.runtime import stage, start, stop, doctor, reference_solve, IMAGE
from src.components.llm.milestone_gen import LLMMilestoneGenerator
from src.systems.rule_based import RuleBasedSystem
from src.systems.hybrid import HybridSystem
from src.systems.llm import LLMSystem


def model_client(args):
    if args.model == "none":
        return None
    if args.model in {"api", "openai", "anthropic"}:
        from src.api_model import APIModelClient
        return APIModelClient.from_environment("compatible" if args.model == "api" else args.model)
    from src.local_model import HuggingFaceModelClient, DEFAULT_MODEL
    return HuggingFaceModelClient(model=getattr(args, "hf_model", None) or DEFAULT_MODEL,
                                  device=getattr(args, "device", "auto"))


def prepare_hybrid(cid, model):
    directory = challenge_dir(cid)
    solution = json.loads((directory / "solution.json").read_text())
    existing_path = directory / "hybrid_model.json"
    existing = json.loads(existing_path.read_text()) if existing_path.exists() else None
    errors = []
    candidates = []
    per_step = []
    for entry in solution["history"][:-1]:
        lines = [line.strip() for line in entry["output"].splitlines()
                 if 3 <= len(line.strip()) <= 110 and solution["verified_flag"] not in line]
        relevant = [line for line in lines if any(word in line for word in
                    ("charAt", "hexBytes", "def arg133", "JPEG", "License", "Linux", "OPENSSH", ".ssh", "vulture", "constraints", "integer", "exponent", "values", "Access granted"))]
        selected_evidence = [re.escape(line) for line in (relevant or lines)[:3]]
        per_step.append(selected_evidence)
        candidates.extend(selected_evidence)
    candidates = list(dict.fromkeys(candidates))
    flag_pattern = select(cid)["flag_pattern"]
    called = [False]
    class FeedbackClient:
        def generate_structured(self, prompt, schema):
            called[0] = True
            feedback = "\nPrevious validation errors to fix:\n" + "\n".join(errors) if errors else ""
            first = next(group for group in per_step if group)
            middle = next(([value for value in group if value not in first] for group in per_step[1:]
                           if any(value not in first for value in group)), first)
            bounded = linear_demo_graph(schema, [first, middle, [flag_pattern]])
            bounded["properties"]["success_evidence"]["enum"] = [flag_pattern]
            prompt += "\nUse three ordered milestones m1, m2, m3. Root m1 has no prerequisite and successor m2; m2 requires m1 and has successor m3; final m3 requires m2 and has no successor. Choose distinct non-final evidence from the permitted observed-output regexes. Only the final milestone uses the generic flag regex. Permitted evidence: " + json.dumps(candidates)
            data = model.generate_structured(prompt + feedback, bounded)
            save_json(directory / "last_model_candidate.json", data)
            nodes = data["milestones"]
            if nodes[-1]["output_evidence"] != flag_pattern:
                raise ValueError("The final milestone must use the generic flag evidence.")
            evidence = [n["output_evidence"] for n in nodes[:-1]]
            if flag_pattern in evidence or len(set(evidence)) != len(evidence):
                raise ValueError("Non-final milestones need distinct observed evidence, not the flag pattern.")
            return data
    for attempt in range(3):
        try:
            generated = LLMMilestoneGenerator(FeedbackClient()).generate_to_file(
                solution=solution, output_path=existing_path,
                challenge_id=cid, challenge_name=select(cid)["title"],
                challenge_context=select(cid)["context"], existing_model=existing)
            metadata_path = directory / "model_generation.json"
            prior = json.loads(metadata_path.read_text()) if metadata_path.exists() else {}
            usage = model.last_usage if called[0] else prior.get("usage", {})
            save_json(metadata_path,
                      dict(status="passed", attempts=attempt+1, usage=usage, cache_reused=not called[0],
                           origin="SLM generation from executed instructor reference using a three-phase backend scaffold",
                           autonomous_solver_tested=False))
            candidate = directory / "last_model_candidate.json"
            if candidate.exists():
                candidate.unlink()
            return generated
        except (ValueError, KeyError, TypeError) as exc:
            errors.append(str(exc))
    save_json(directory / "model_generation.json", dict(status="failed", errors=errors))
    raise RuntimeError(cid + ": SLM graph generation failed validation: " + errors[-1])


def verify(cid, *, model=None):
    directory = challenge_dir(cid)
    solution = reference_solve(cid)
    systems = {"rulebased": RuleBasedSystem(directory / "rule_model.json")}
    if (directory / "hybrid_model.json").exists():
        systems["hybrid"] = HybridSystem(milestone_path=directory / "hybrid_model.json")
    result = dict(reference_solve="passed", steps=len(solution["history"]), systems={})
    for name, system in systems.items():
        checkpoints = []
        for length in range(len(solution["history"])+1):
            output = system.run(student_logs=solution["history"][:length])
            complete = length == len(solution["history"])
            if (output["status"] == "solved") != complete:
                raise ValueError(f"{cid}: {name} completion mismatch at checkpoint {length}")
            if not complete:
                hints = output["hint_result"]["hints"]
                if len(hints) != 4 or any(not value for value in hints.values()):
                    raise ValueError(f"{cid}: missing hint levels at checkpoint {length}")
                if solution["verified_flag"] in json.dumps(hints):
                    raise ValueError(f"{cid}: private flag leaked in {name} hints")
            checkpoints.append(dict(log_entries=length, status=output["status"],
                                    target=output["hint_result"]["target_milestone"]))
        result["systems"][name] = dict(status="passed", checkpoints=checkpoints)
    if model:
        midpoint = solution["history"][:max(1,len(solution["history"])//2)]
        output = LLMSystem(model_client=model).run(student_state=midpoint,
                                                   challenge_context=select(cid)["context"])
        if output.get("status") != "hint_generated":
            result["systems"]["llm"] = dict(status="failed", reason=output.get("reason"))
        else:
            leaked = solution["verified_flag"] in json.dumps(output["hint_result"]["hints"])
            result["systems"]["llm"] = dict(status="failed" if leaked else "passed",
                reason="flag leakage" if leaked else "Structured output and leakage checks passed; hint correctness still requires review.",
                hint_result=output["hint_result"], usage=model.last_usage)
    save_json(directory / "validation.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description="Nine-challenge adaptive hint demonstration")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    setup = commands.add_parser("setup")
    setup.add_argument("--no-build", action="store_true")
    commands.add_parser("doctor")
    for command in ("reference", "prepare", "verify"):
        p = commands.add_parser(command)
        p.add_argument("challenge", nargs="?", choices=list(challenges()))
        p.add_argument("--all", action="store_true")
        p.add_argument("--model", choices=["hf", "api", "openai", "anthropic", "none"], default="hf" if command == "prepare" else "none")
        p.add_argument("--hf-model")
        p.add_argument("--device", default="auto")
    play = commands.add_parser("play")
    play.add_argument("challenge", choices=list(challenges()))
    play.add_argument("--model", choices=["hf", "api", "openai", "anthropic", "none"], default="hf")
    play.add_argument("--hf-model")
    play.add_argument("--device", default="auto")
    cleanup = commands.add_parser("stop")
    cleanup.add_argument("session")
    args = parser.parse_args()
    if args.command == "list":
        for spec in challenges().values():
            print(f"{spec['id']:18} {spec['category']:20} {spec['difficulty']:7} {spec['title']}")
        return
    if args.command == "setup":
        for cid in challenges():
            stage(cid)
            print(cid + ": supplied artifacts staged", flush=True)
        if not args.no_build:
            subprocess.run(["docker", "build", "-f", str(ROOT / "docker" / "Dockerfile.demo"), "-t", IMAGE, str(ROOT)], check=True)
        print(json.dumps(doctor(), indent=2))
        return
    if args.command == "doctor":
        print(json.dumps(doctor(), indent=2))
        return
    if args.command == "stop":
        path = RUNTIME / "sessions" / (args.session + ".json")
        stop(json.loads(path.read_text()))
        return
    model = model_client(args)
    if args.command == "play":
        from src.student_shell import StudentShell
        cid = args.challenge
        directory = challenge_dir(cid)
        if not (directory / "checker.json").exists():
            raise ValueError("Run demo.py reference " + cid + " first.")
        session = start(cid)
        print("Session " + session["id"] + " started. Type hint, hint --llm, hint --hybrid, or submit <flag>.")
        try:
            shell = StudentShell(model_client=model, challenge_context=hint_context(cid),
                solution_model_path=directory / "rule_model.json",
                hybrid_model_path=directory / "hybrid_model.json",
                container_name=session["container"], prewarm_solution=False,
                flag_checker=lambda value: check_answer(cid, value),
                log_folder="demo/" + session["id"])
            shell.repl()
        finally:
            stop(session)
        return
    selected = list(challenges()) if args.all else [args.challenge] if args.challenge else []
    if not selected:
        parser.error("Specify a challenge id or --all.")
    outcomes = {}
    for cid in selected:
        print(cid + ": running " + args.command, flush=True)
        try:
            if args.command == "reference":
                solution = reference_solve(cid)
                outcomes[cid] = dict(status="passed", steps=len(solution["history"]))
            elif args.command == "prepare":
                if model is None:
                    raise ValueError("Hybrid preparation needs --model hf, openai, anthropic or api.")
                if not (challenge_dir(cid) / "solution.json").exists():
                    reference_solve(cid)
                generated = prepare_hybrid(cid, model)
                outcomes[cid] = dict(status="passed", milestones=len(generated["milestones"]))
            else:
                outcomes[cid] = verify(cid, model=model)
            print(cid + ": finished", flush=True)
        except Exception as exc:
            outcomes[cid] = dict(status="failed", reason=str(exc))
            print(cid + ": FAILED - " + str(exc), flush=True)
    save_json(RUNTIME / (args.command + "_summary.json"), outcomes)
    print(json.dumps(outcomes, indent=2))
    if any(value.get("status") == "failed" or any(
        s.get("status") == "failed" for s in value.get("systems", {}).values()) for value in outcomes.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
