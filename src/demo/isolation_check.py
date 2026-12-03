import json

from src.common.artifacts import save_json
from src.common.executor import DockerExecutor
from src.demo.catalog import RUNTIME
from src.demo.runtime import start, stop, docker


def check():
    session = start("operation_oni", role="isolation-check")
    try:
        config = json.loads(docker("inspect", session["container"]).stdout)[0]
        network = json.loads(docker("network", "inspect", session["network"]).stdout)[0]
        target = json.loads(docker("inspect", session["target"]).stdout)[0]
        executor = DockerExecutor(session["container"])
        expected_public = {"disk.img.gz", "CHALLENGE.md"}
        visible = set(executor.run("find /challenge -maxdepth 1 -type f -printf '%f\\n'")["output"].splitlines())
        denied = executor.run("ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new ctf-player@oni-target 'pwd'")
        result = dict(
            student_is_unprivileged=config["Config"]["User"] == "learner",
            student_has_no_host_mounts=config["Mounts"] == [],
            student_has_no_published_ports=not config["HostConfig"]["PortBindings"],
            network_is_internal=network["Internal"],
            target_has_no_published_ports=not target["HostConfig"]["PortBindings"],
            public_files_only=visible == expected_public,
            no_backend_checkout=executor.run("test ! -e /challenge/src && test ! -e /challenge/.runtime")["exit_code"] == 0,
            no_docker_socket=executor.run("test ! -e /var/run/docker.sock")["exit_code"] == 0,
            authentication_without_recovered_key_fails=denied["exit_code"] != 0,
        )
        result["status"] = "passed" if all(result.values()) else "failed"
        save_json(RUNTIME / "isolation.json", result)
        return result
    finally:
        stop(session)


if __name__ == "__main__":
    result = check()
    print(json.dumps(result, indent=2))
    if result["status"] != "passed":
        raise SystemExit(1)
