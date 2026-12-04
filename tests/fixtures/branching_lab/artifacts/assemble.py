import base64
import hashlib
import hmac
import json
import sys
from pathlib import Path


def main():
    directory = Path(__file__).resolve().parent
    output = directory / "recovered.txt"
    output.unlink(missing_ok=True)
    vault = json.loads((directory / "vault.json").read_text())
    fragments = []
    for name in ("relay", "sensor", "routing"):
        path = directory / (name + ".json")
        if not path.exists():
            print("Checkpoint blocked: missing " + path.name, file=sys.stderr)
            return 1
        try:
            value = json.loads(path.read_text())[name + "_fragment"]
            valid = isinstance(value, str) and hmac.compare_digest(
                hashlib.sha256(value.encode()).hexdigest(), vault["fragment_sha256"][name])
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            print("Checkpoint blocked: invalid " + path.name, file=sys.stderr)
            return 1
        fragments.append(value)
    key = hashlib.sha256("|".join(fragments).encode()).digest()
    ciphertext = base64.b64decode(vault["ciphertext"])
    if not hmac.compare_digest(hmac.new(key, ciphertext, hashlib.sha256).hexdigest(), vault["tag"]):
        print("Checkpoint blocked: vault authentication failed", file=sys.stderr)
        return 1
    pad = hashlib.shake_256(key).digest(len(ciphertext))
    output.write_bytes(bytes(left ^ right for left, right in zip(ciphertext, pad)) + b"\n")
    print("Checkpoint accepted: relay, sensor, routing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
