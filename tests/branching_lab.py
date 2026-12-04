import base64
import codecs
import csv
import gzip
import hashlib
import hmac
import json
import shlex
from pathlib import Path

from src.common.milestones import DEFAULT_FLAG_PATTERN, normalize_model


CHALLENGE_ID = "branching_lab"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / CHALLENGE_ID
ARTIFACT_DIR = FIXTURE_DIR / "artifacts"
FILES = ["relay.export", "sensor.csv", "dispatch.b64", "vault.json", "assemble.py"]
DESCRIPTION = """Three exports, one recovery checkpoint.

Recover a fragment from each of relay.export, sensor.csv and dispatch.b64.
The relay export wraps compressed JSON in hexadecimal text. The sensor export
contains byte samples indexed by sequence; its acquisition mask is XOR 0x23.
The dispatch export uses Base64 around ROT13-transformed JSON.

Create these recovered JSON files beside assemble.py:
- relay.json with a relay_fragment field
- sensor.json with a sensor_fragment field
- routing.json with a routing_fragment field

You can process the exports in any order. The dispatch export can be handled
in separate decoding stages or in one Python pipeline; either route is enough.
Once all three fragments are recovered, run python3 assemble.py to validate the
checkpoint and unlock recovered.txt. Read that file and submit the flag.

This fixture runs locally with Python, Bash, gzip, file and base64. It is an original
challenge for testing required branches (all) and alternative routes (any).
"""


def build_assets(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fragments = {name: hashlib.sha256(("branching-lab:" + name).encode()).hexdigest()[:24]
                 for name in ("relay", "sensor", "routing")}
    relay = json.dumps({"relay_fragment": fragments["relay"]}).encode()
    compressed = gzip.compress(relay, mtime=0)
    (directory / "relay.export").write_text(json.dumps({"format": "hex/gzip", "payload": compressed.hex()}, indent=2) + "\n")
    samples = [(index, byte ^ 0x23) for index, byte in enumerate(fragments["sensor"].encode())]
    with (directory / "sensor.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("sequence", "value"))
        writer.writerows(samples[::2][::-1] + samples[1::2][::-1])
    routing = json.dumps({"routing_fragment": fragments["routing"]})
    (directory / "dispatch.b64").write_text(base64.b64encode(codecs.encode(routing, "rot_13").encode()).decode() + "\n")
    plaintext = b"academy{required_branches_and_alternative_routes}"
    key = hashlib.sha256("|".join(fragments[name] for name in ("relay", "sensor", "routing")).encode()).digest()
    pad = hashlib.shake_256(key).digest(len(plaintext))
    ciphertext = bytes(left ^ right for left, right in zip(plaintext, pad))
    vault = {"ciphertext": base64.b64encode(ciphertext).decode(),
             "tag": hmac.new(key, ciphertext, hashlib.sha256).hexdigest(),
             "fragment_sha256": {name: hashlib.sha256(value.encode()).hexdigest() for name, value in fragments.items()}}
    (directory / "vault.json").write_text(json.dumps(vault, indent=2) + "\n")
    (directory / "description.txt").write_text(DESCRIPTION)


def model():
    path = FIXTURE_DIR / "model.json"
    return normalize_model(json.loads(path.read_text()), require_graph=True)


def reference_steps(*, route="staged", order=("relay", "sensor", "routing")):
    if route not in {"staged", "python"} or sorted(order) != ["relay", "routing", "sensor"]:
        raise ValueError("Choose staged/python and each recovery branch exactly once.")

    def py(code):
        return "python3 -c " + shlex.quote(code)

    def step(goal, command, evidence, branch):
        return dict(goal=goal, cmd=command, output_evidence=evidence, branch=branch)

    branches = {
        "relay": [
            step("Extract the compressed relay payload", py("import json; from pathlib import Path; data=json.loads(Path('relay.export').read_text()); Path('relay.gz').write_bytes(bytes.fromhex(data['payload']))") + "; file relay.gz", "gzip compressed data", "relay"),
            step("Recover the relay fragment", "gzip -dc relay.gz > relay.json; cat relay.json", r'"relay_fragment"\s*:\s*"[0-9a-f]{24}"', "relay"),
        ],
        "sensor": [
            step("Order the sensor samples", py("import csv,json; from pathlib import Path; rows=sorted(csv.DictReader(Path('sensor.csv').open()),key=lambda row:int(row['sequence'])); values=[int(row['value']) for row in rows]; Path('sensor_ordered.json').write_text(json.dumps(values)); print(json.dumps(values))"), r"(?m)^\[(?:\d+, ){23}\d+\]$", "sensor"),
            step("Undo the sensor acquisition mask", py("import json; from pathlib import Path; values=json.loads(Path('sensor_ordered.json').read_text()); value=bytes(x^0x23 for x in values).decode(); data={'sensor_fragment':value}; Path('sensor.json').write_text(json.dumps(data)); print(json.dumps(data))"), r'"sensor_fragment"\s*:\s*"[0-9a-f]{24}"', "sensor"),
        ],
        "routing": [
            step("Decode the dispatch transport", "base64 -d dispatch.b64 > dispatch.rot13; cat dispatch.rot13", r'"ebhgvat_sentzrag"\s*:', "routing"),
            step("Undo the dispatch letter rotation", py("import codecs,json; from pathlib import Path; value=json.loads(codecs.decode(Path('dispatch.rot13').read_text(),'rot_13')); Path('routing.json').write_text(json.dumps(value)); print(json.dumps(value))"), r'"routing_fragment"\s*:\s*"[0-9a-f]{24}"', "routing"),
        ],
    }
    if route == "python":
        branches["routing"] = [step("Recover dispatch in one Python pipeline", py("import base64,codecs,json; from pathlib import Path; text=base64.b64decode(Path('dispatch.b64').read_bytes()).decode(); value=json.loads(codecs.decode(text,'rot_13')); Path('routing.json').write_text(json.dumps(value)); print(json.dumps(value))"), r'"routing_fragment"\s*:\s*"[0-9a-f]{24}"', "routing")]
    return ([step("Inspect the supplied exports", "ls -1", r"(?s)(?=.*relay\.export)(?=.*sensor\.csv)(?=.*dispatch\.b64)", "start")]
            + [entry for branch in order for entry in branches[branch]]
            + [step("Validate all three recovery fragments", "python3 assemble.py", "Checkpoint accepted: relay, sensor, routing", "checkpoint"),
               step("Read the unlocked result", "cat recovered.txt", DEFAULT_FLAG_PATTERN, "finish")])


if __name__ == "__main__":
    build_assets(ARTIFACT_DIR)
    print("Prepared branching_lab artifacts")
