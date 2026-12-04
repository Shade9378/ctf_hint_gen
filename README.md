# Progress-aware Hint Systems for Capture the flag (CTF) Cybersecurity Challenges

This repository contains the research prototype of the rule-based hint system developed as part of the Design of Progress-Aware Hint Systems for CTF-Based Cybersecurity Education project during REUSE 2026 program at Carnegie Mellon University.

## Demo

![Demo interface](assets/demo.png)

To allow for easier demonstration, I also included a web-based demo containing nine problems across three categories and difficulty levels, taken from CyLab Academy, as well as a webshell replicating the one in CyLab Academy that users can work directly in, test the hint systems, and see how they work internally. The nine challenges that I used for the demo are:

| Category | Easy | Medium | Hard |
| --- | --- | --- | --- |
| Cryptography | interencdec (2024) | basic-mod2 (2022) | miniRSA (2019) |
| Reverse Engineering | vault-door-1 (2019) | bloat.py (2022) | vault-door-7 (2019) |
| Forensics | information (2021) | Operation Oni (2022) | WebNet1 (2019) |

## Compatible models

- **Local:** `Qwen/Qwen3-1.7B` is tested. Other Hugging Face models are configurable, but thinking mode currently requires Qwen-compatible formatting.
- **API:** OpenAI and Anthropic. Anthropic thinking defaults to adaptive; older models may require `--api-thinking enabled`.

## Setup and run

Because I cannot afford hosting infrastructure or API usage, the demo is currently available for local use only. To set up the demo, please follow the steps below.

### 1. Prepare the demo environments

Use Linux or Ubuntu through WSL2, Python 3.10+, and Docker. Run all commands below in Bash from the repository root:

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[web]'
docker info
.venv/bin/python demo.py setup
.venv/bin/python demo.py reference --all --model none
.venv/bin/python demo.py doctor
```
### 2A. Configure and run the local SLM


Install the additional local-model dependencies and create a personal config:
```bash
.venv/bin/pip install -e '.[local-model]'
cp config/local.example.json config/local.json
```

Start the demo:
```bash

.venv/bin/python -B -m src.web --config config/local.json --port 8000
```
### 2B. Configure and run an LLM API

Choose `provider=openai` with `key_env=OPENAI_API_KEY`, or `provider=anthropic` with `key_env=ANTHROPIC_API_KEY`. Copy the matching example (OpenAI shown):

```bash
provider=openai
key_env=OPENAI_API_KEY
cp "config/${provider}.example.json" "config/${provider}.json"
```

Edit the copied config and replace its `model` placeholder with a model ID available to your API account. For Anthropic, use `thinking: adaptive` when supported, `enabled` for older models (token limit above 1024), or `disabled` to omit explicit thinking configuration.

In the same terminal, enter the key without displaying it or recording its value in shell history, then launch:

```bash
read -rsp "API key: " "$key_env"
export "$key_env"
printf '\n'
.venv/bin/python -B -m src.web --config "config/${provider}.json" --port 8000
```

### Configuration options

| Field | Purpose |
| --- | --- |
| `provider` | `local`, `openai`, `anthropic`, `api` for an OpenAI-compatible endpoint, or `none` for rule-based only |
| `model` | Hugging Face model ID for local mode, or provider model ID for API mode |
| `device` | Local execution device: `auto`, `cuda`, or `cpu` |
| `api_key_env` | Name of the backend environment variable containing the API key, not the key itself |
| `base_url` | Optional API endpoint base URL; defaults to the selected provider's endpoint |
| `thinking` | Anthropic thinking mode: `adaptive`, `enabled`, or `disabled` |
| `reasoning_effort` | Optional reasoning effort accepted by the selected API model |
| `response_format` | `json_object` by default, or `json_schema` if the API model supports the requested schemas |
| `token_field` | OpenAI-compatible token field: `max_completion_tokens` by default, or `max_tokens`; Anthropic always uses `max_tokens` |

Set the API key environment variable in the terminal before starting the server. To switch model providers, stop the server and restart it with another config.

## Key files

| File or directory | Purpose |
| --- | --- |
| `frontend/` | Web interface, terminal, hints, settings, and logs |
| `src/web/` | Backend routes, temporary sessions, generation, and startup configuration |
| `src/systems/` | Rule-based, LLM-only, and hybrid hint systems |
| `src/components/llm/` | Solver controller and milestone-model generation |
| `src/components/rule_based/` | Evidence matching, completion planning, and hint allocation |
| `src/components/retrieval.py` | picoCTF Primer retrieval and supplemental web search |
| `src/local_model.py`, `src/api_model.py` | Local model and API clients |
| `src/demo/` | Challenge catalog, authored hints, Docker lifecycle, and reference workflows |
| `demo.py`, `docker/Dockerfile.demo` | Demo preparation, verification, and challenge image |
| `config/`, `tests/` | Example model configurations and automated tests |

## Limitations

**Limited visibility into student activities:** Right now, the system primarily relies on commands and outputs captured through the provided webshell to track student progress. This can be problematic when students work outside of the webshell, such as writing scripts in VS Code, using GUI-based tools like Wireshark, or manipulating the DOM through browser developer tools. Future work would include exploring ways to capture student activities across different tools and interfaces and determining how to incorporate these different sources of information into the existing progress-tracking mechanism without introducing too much noise or compromising student privacy.

**Incomplete milestone graph coverage:** Many times there are multiple ways to solve a CTF challenge, and the milestone graph may not account for all possible solution paths, so even if a student is making valid progress toward the solution, the system may fail to recognize it and generate hints that direct the student back toward a solution path represented in the graph. For this reason, instructors should try to take into consideration as many alternative solution paths as possible when constructing the graph. For the hybrid system, running the LLM solver multiple times could help discover additional solution paths and improve graph coverage, although this would also increase computational costs.

**Hint quality is not guaranteed:** While the solution verification loop helps ensure that the solution context used to generate hints is valid, this does not necessarily translate into good pedagogical hints. The LLM can still generate hints that are too vague, reveal too much of the solution, or are not appropriate given the student's current understanding.

## Acknowledgement

I would like to thank the CyLab and CyLab Security Academy team for their guidance and support, and the Research Experiences for Undergraduates in Software Engineering (REUSE) program at Carnegie Mellon University for making this project possible.
