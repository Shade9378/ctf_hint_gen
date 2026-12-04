import json
import shutil
import subprocess
import uuid
import shlex

from src.common.artifacts import save_json
from src.common.executor import DockerExecutor
from src.common.milestones import HINT_LEVELS, normalize_model
from src.demo.catalog import RUNTIME, select, challenge_dir, digest, flags_in, check_answer
from src.demo.reference_steps import reference_steps
from src.demo.hints import HINTS
from src.demo.milestone_evidence import ACTION_PATTERNS, verification_hints

IMAGE = "hint-demo:local"
LABEL = "hint_gen.demo=1"


def docker(*args, check=True, timeout=180):
    result = subprocess.run(["docker", *map(str, args)], capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError("Docker operation failed: " + result.stderr.strip()[:1500])
    return result


def stage(challenge_id):
    spec = select(challenge_id)
    directory = challenge_dir(challenge_id)
    public = directory / "public"
    import hashlib
    hashes = {}
    for name in spec["files"]:
        source = spec["source_dir"] / name
        if not source.is_file():
            raise ValueError("Missing supplied challenge file: " + str(source))
        destination = "capture.pcap" if name == "webnet1-capture.pcap" else name
        hashes[destination] = hashlib.sha256(source.read_bytes()).hexdigest()
    prior = directory / "manifest.json"
    if prior.exists() and json.loads(prior.read_text())["artifact_sha256"] != hashes:
        raise ValueError("Challenge artifacts changed; use a separate demo directory or archive old generated state before reinitializing.")
    public.mkdir(parents=True, exist_ok=True)
    for name in spec["files"]:
        destination = "capture.pcap" if name == "webnet1-capture.pcap" else name
        shutil.copyfile(spec["source_dir"] / name, public / destination)
    (public / "CHALLENGE.md").write_text(spec["context"] + "\n", encoding="utf-8")
    save_json(prior, dict(id=challenge_id, artifact_sha256=hashes))
    save_json(directory / "rule_model.json", rule_model(challenge_id))
    return public


def rule_model(challenge_id):
    spec = select(challenge_id)
    steps = reference_steps(challenge_id)
    nodes = []
    for index, step in enumerate(steps):
        node_id = f"m{index+1}"
        action_id = node_id + "_input"
        final = index == len(steps)-1
        action_hints = dict(zip(HINT_LEVELS, HINTS[challenge_id][index]))
        checks = verification_hints(challenge_id, index)
        nodes.append(dict(
            id=action_id, goal=step["goal"], input_evidence=ACTION_PATTERNS[challenge_id][index],
            successors=[node_id], is_success=False, hints=action_hints, verification_hints=checks,
        ))
        nodes.append(dict(
            id=node_id, milestone=node_id, goal=step["goal"],
            output_evidence=spec["flag_pattern"] if final else step["output_evidence"],
            successors=[] if final else [f"m{index+2}_input"],
            is_success=final,
            hints=checks if final else dict(zip(HINT_LEVELS, HINTS[challenge_id][index+1])),
        ))
    return normalize_model(dict(challenge_id=challenge_id, challenge_name=spec["title"],
                                success_evidence=spec["flag_pattern"], milestones=nodes,
                                provenance="instructor_authored_demo"))


def ensure_oni():
    directory = challenge_dir("operation_oni")
    config = directory / "oni.json"
    if config.exists():
        return json.loads(config.read_text())
    session = start("operation_oni", role="bootstrap", with_target=False)
    try:
        executor = DockerExecutor(session["container"])
        for step in reference_steps("operation_oni")[:4]:
            result = executor.run(step["cmd"])
            if result["exit_code"] != 0:
                raise RuntimeError("Operation Oni key preparation failed: " + result["output"][:500])
        key = executor.run("ssh-keygen -y -f key_file")
        if key["exit_code"] != 0 or not key["output"].startswith("ssh-"):
            raise RuntimeError("Recovered key could not produce an SSH public key.")
        flag = "picoCTF{local_oni_" + uuid.uuid4().hex[:16] + "}"
        data = dict(authorized_key=key["output"].strip(), flag=flag,
                    adaptation="Original supplied disk; local SSH instance and locally generated flag")
        save_json(config, data)
        save_json(directory / "checker.json", dict(flag_sha256=digest(flag), verification="local_instance_configuration"))
        return data
    finally:
        stop(session)


def persist_session(session):
    if session.get("persistent", True):
        save_json(RUNTIME / "sessions" / (session["id"] + ".json"), session)


def inspect_resource(name, *, network=False):
    inspected = docker(*(("network", "inspect", name) if network else ("inspect", name)), check=False)
    if inspected.returncode == 0:
        return json.loads(inspected.stdout)[0]
    error = inspected.stderr.strip()
    if "no such" in error.lower() or "not found" in error.lower():
        return None
    raise RuntimeError("Could not inspect demo resource: " + error)


def remove_container(name):
    resource = inspect_resource(name)
    if resource is None:
        return
    labels = resource["Config"].get("Labels") or {}
    if labels.get("hint_gen.demo") != "1":
        raise ValueError("Refusing to remove a container not owned by this demo.")
    removed = docker("rm", "-f", name, check=False)
    if removed.returncode and inspect_resource(name) is not None:
        raise RuntimeError("Could not remove demo container: " + removed.stderr.strip())


def start_student(session, *, public=None):
    if session.get("container"):
        return
    name = session["network"].removesuffix("-net")
    persistent = session.get("persistent", True)
    public = (public or stage(session["challenge_id"])) if persistent else None
    session["container"] = name
    try:
        docker("create", "--name", name, "--label", LABEL, "--network", session["network"],
               "--cap-drop", "ALL", "--cap-add", "CHOWN", "--security-opt", "no-new-privileges",
               "--memory", "1g", "--cpus", "2", "--pids-limit", "128",
               "--env", "HOME=/home/learner", IMAGE)
        if persistent:
            docker("cp", str(public) + "/.", name + ":/challenge")
        else:
            spec = select(session["challenge_id"])
            for filename in spec["files"]:
                destination = "capture.pcap" if filename == "webnet1-capture.pcap" else filename
                docker("cp", str(spec["source_dir"] / filename), name + ":/challenge/" + destination)
        docker("start", name)
        if not persistent:
            docker("exec", "--user", "1000", name, "bash", "-c",
                   "printf %s " + shlex.quote(spec["context"] + "\n") + " > /challenge/CHALLENGE.md")
        docker("exec", "--user", "root", name, "chown", "-R", "1000:1000", "/challenge")
        persist_session(session)
    except Exception:
        remove_container(name)
        session["container"] = None
        persist_session(session)
        raise


def stop_instance(session):
    if session.get("target"):
        remove_container(session["target"])
        session["target"] = None
        persist_session(session)


def launch_instance(session):
    if session["challenge_id"] != "operation_oni":
        raise ValueError("This challenge has no remote instance.")
    if session.get("target"):
        return
    persistent = session.get("persistent", True)
    config = ensure_oni() if persistent else json.loads((challenge_dir("operation_oni") / "oni.json").read_text())
    target = session["network"].removesuffix("-net") + "-ssh"
    session["target"] = target
    private = challenge_dir("operation_oni") / "service"
    if persistent:
        private.mkdir(exist_ok=True)
        (private / "authorized_keys").write_text(config["authorized_key"] + "\n")
        (private / "flag.txt").write_text(config["flag"] + "\n")
    network = session["network"]
    try:
        command = (
            "mkdir -p /run/sshd /home/ctf-player/.ssh; "
            "chown -R ctf-player:ctf-player /home/ctf-player; "
            "chmod 700 /home/ctf-player/.ssh; chmod 600 /home/ctf-player/.ssh/authorized_keys; "
            "chmod 400 /home/ctf-player/flag.txt; usermod -p '*' ctf-player; "
            "rm -f /etc/ssh/ssh_host_*; ssh-keygen -A; "
            "exec /usr/sbin/sshd -D -e -o PasswordAuthentication=no "
            "-o KbdInteractiveAuthentication=no -o UsePAM=no -o PermitRootLogin=no "
            "-o AllowUsers=ctf-player -o PrintMotd=no -o PrintLastLog=no"
        )
        docker("create", "--name", target, "--label", LABEL, "--network", network,
               "--network-alias", "oni-target", "--user", "root",
               "--memory", "256m", "--cpus", "1", "--pids-limit", "64",
               IMAGE, "bash", "-c", command)
        if persistent:
            docker("cp", private / "flag.txt", target + ":/home/ctf-player/flag.txt")
            keys_folder = private / ".ssh"
            keys_folder.mkdir(exist_ok=True)
            shutil.copyfile(private / "authorized_keys", keys_folder / "authorized_keys")
            docker("cp", keys_folder, target + ":/home/ctf-player/.ssh")
        else:
            docker("start", target)
            docker("exec", "--user", "root", target, "bash", "-c",
                   "mkdir -p /home/ctf-player/.ssh; printf %s " + shlex.quote(config["flag"] + "\n") +
                   " > /home/ctf-player/flag.txt; printf %s " + shlex.quote(config["authorized_key"] + "\n") +
                   " > /home/ctf-player/.ssh/authorized_keys; chown -R ctf-player:ctf-player /home/ctf-player; "
                   "chmod 700 /home/ctf-player/.ssh; chmod 600 /home/ctf-player/.ssh/authorized_keys; chmod 400 /home/ctf-player/flag.txt")
        if persistent:
            docker("start", target)
        ready = DockerExecutor(target).run(
            "for n in $(seq 1 30); do ssh-keyscan -T 1 localhost >/dev/null 2>&1 && exit 0; sleep 0.2; done; exit 1")
        if ready["exit_code"] != 0:
            raise RuntimeError("Local Operation Oni SSH target did not become ready.")
        if session.get("container"):
            # a restarted target get new host keys under the same local name
            DockerExecutor(session["container"]).run("ssh-keygen -R oni-target >/dev/null 2>&1 || true")
        persist_session(session)
    except Exception:
        stop_instance(session)
        raise


def start(challenge_id, *, role="student", with_target=True, with_student=True, persistent=True):
    public = stage(challenge_id) if persistent else None
    token = uuid.uuid4().hex[:12]
    name = f"hint-{challenge_id.replace('_','-')}-{role}-{token}"
    network = name + "-net"
    session = dict(id=token, challenge_id=challenge_id, role=role, container=None,
                   network=network, target=None, persistent=persistent)
    docker("network", "create", "--internal", "--label", LABEL, network)
    try:
        if with_student:
            start_student(session, public=public)
        if challenge_id == "operation_oni" and with_target:
            launch_instance(session)
        persist_session(session)
        return session
    except Exception:
        stop(session)
        raise


def stop(session):
    errors = []
    for key in ("container", "target"):
        if session.get(key):
            try:
                remove_container(session[key])
            except Exception as exc:
                errors.append(exc)
    if session.get("network"):
        try:
            resource = inspect_resource(session["network"], network=True)
            if resource is not None:
                if (resource.get("Labels") or {}).get("hint_gen.demo") != "1":
                    raise ValueError("Refusing to remove a network not owned by this demo.")
                removed = docker("network", "rm", session["network"], check=False)
                if removed.returncode and inspect_resource(session["network"], network=True) is not None:
                    raise RuntimeError("Could not remove demo network: " + removed.stderr.strip())
        except Exception as exc:
            errors.append(exc)
    if errors:
        raise errors[0]
    path = RUNTIME / "sessions" / (session["id"] + ".json")
    if session.get("persistent", True) and path.exists():
        path.unlink()


def reference_solve(challenge_id):
    session = start(challenge_id, role="reference")
    directory = challenge_dir(challenge_id)
    try:
        executor = DockerExecutor(session["container"])
        history = []
        for index, step in enumerate(reference_steps(challenge_id), 1):
            result = executor.run(step["cmd"])
            entry = dict(result, action_type="shell_command", step=index, goal=step["goal"])
            history.append(entry)
            save_json(directory / "reference_attempt.json", dict(history=history))
            if result["exit_code"] != 0:
                raise RuntimeError(f"{challenge_id}: reference step {index} failed; see private reference_attempt.json")
        candidates = flags_in(history[-1]["output"])
        if len(set(candidates)) != 1:
            raise RuntimeError(challenge_id + ": expected exactly one recovered flag.")
        flag = candidates[0]
        checker = directory / "checker.json"
        if checker.exists() and not check_answer(challenge_id, flag):
            raise ValueError("Recovered value disagrees with the registered checker for " + challenge_id)
        if not checker.exists():
            save_json(checker, dict(flag_sha256=digest(flag), verification="instructor_reference_bootstrap",
                                   artifact_sha256=json.loads((directory / "manifest.json").read_text())["artifact_sha256"]))
        solution = dict(status="solved", execution_verified=True, final_flag_found=True,
                        verified_flag=flag, history=history, origin="executed_instructor_reference",
                        note="This is a reference solve, not an autonomous SLM solve.")
        save_json(directory / "solution.json", solution)
        (directory / "reference_attempt.json").unlink(missing_ok=True)
        return solution
    finally:
        stop(session)


def doctor():
    required = "python3 java javac file xxd base64 openssl mmls fls icat exiftool tshark capinfos ssh ssh-keygen strings"
    docker("run", "--rm", "--network", "none", IMAGE, "bash", "-c",
                    "for x in " + required + "; do command -v \"$x\" >/dev/null || exit 1; done; "
                    "python3 -c 'import sympy, PIL, cryptography; from Crypto.Cipher import AES'; test $(id -u) = 1000")
    return dict(status="passed", tools=required.split(), unprivileged_student=True)
