import argparse
from pathlib import Path

from src.components.retrieval import KnowledgeRetriever
from src.student_shell import StudentShell


def main():
    parser = argparse.ArgumentParser(description="Progress-aware CTF hint systems")
    parser.add_argument("--container", default="student_shell")
    parser.add_argument("--solver-container", default="llm_shell")
    parser.add_argument("--context", required=True, help="UTF-8 public challenge description file")
    parser.add_argument("--rule-model", help="Instructor-authored milestone JSON")
    parser.add_argument("--private-challenge", help="Private JSON with the checker flag")
    parser.add_argument("--solution", help="Private verified solution cache JSON")
    parser.add_argument("--hybrid-model", help="Generated hybrid graph JSON")
    parser.add_argument("--knowledge-dir", help="Local knowledge base of .md, .txt, or .json files")
    parser.add_argument("--web-retrieval", action="store_true", help="Enable web search during hybrid solving")
    parser.add_argument("--provider", choices=["hf", "openai", "anthropic", "api"], default="hf")
    parser.add_argument("--api-model", help="API model ID, or use the provider model environment variable")
    parser.add_argument("--hf-model", default="Qwen/Qwen3-1.7B")
    parser.add_argument("--use-llm", action="store_true", help="Enable the selected model provider")
    parser.add_argument("--refresh-solution", action="store_true", help="Solve again and incorporate a novel verified path")
    args = parser.parse_args()
    if args.refresh_solution and (not args.use_llm or not args.solution or not args.private_challenge):
        parser.error("--refresh-solution requires --use-llm, --solution, and --private-challenge")
    model = None
    if args.use_llm:
        if args.provider == "hf":
            from src.local_model import HuggingFaceModelClient
            model = HuggingFaceModelClient(args.hf_model)
        else:
            from src.api_model import APIModelClient
            model = APIModelClient.from_environment("compatible" if args.provider == "api" else args.provider,
                                                   model=args.api_model)
    shell = StudentShell(
        container_name=args.container, solver_container_name=args.solver_container,
        model_client=model, challenge_context=Path(args.context).read_text(encoding="utf-8"),
        private_challenge_path=args.private_challenge, solution_path=args.solution,
        solution_model_path=args.rule_model, hybrid_model_path=args.hybrid_model,
        retriever=KnowledgeRetriever(args.knowledge_dir, allow_web=args.web_retrieval),
        prewarm_solution=bool(model and args.solution and not args.refresh_solution),
    )
    if args.refresh_solution:
        shell.start_solution_generation(force=True)
    shell.repl()


if __name__ == "__main__":
    main()
