import json
from pathlib import Path


def read_log(log_path: str | Path) -> list[dict]:
    log_path = Path(log_path)

    entries = []

    with log_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()

            if not line:
                continue

            entries.append(json.loads(line))

    return entries
