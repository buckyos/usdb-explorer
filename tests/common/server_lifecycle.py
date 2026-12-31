"""In-memory Docker Engine for deployment tests. Never contact a real daemon."""
import json
import subprocess
from types import SimpleNamespace

from common.public_services import rpc_response


class Docker:
    def __init__(self, root, chain):
        self.root = root
        self.chain = chain
        self.commands = []
        self.volumes = {}
        self.running = []
        self.failure = None
        self.memory = 128
        self.api = "1.55"
        self.context = "test-daemon"
        self.workdir = str(root)

    def rows(self):
        return [{"Config": {"Labels": {"com.docker.compose.project": self.doc["name"],
                                       "com.docker.compose.project.working_dir": self.workdir,
                                       "com.docker.compose.project.config_files": str(self.root / "compose.json"),
                                       "com.docker.compose.service": service}},
                 "State": {"Running": True}, "HostConfig": {"Memory": 1 << 30}} for service in self.running]

    def attach(self, running=True):
        self.doc = json.loads((self.root / "compose.json").read_text())
        name = self.doc["name"]
        self.running = sorted(self.doc["services"]) if running else []
        for key, volume in self.doc["volumes"].items():
            self.volumes.setdefault(name + "_" + key, {
                "com.docker.compose.project": name, "com.docker.compose.volume": key, **volume.get("labels", {})})

    def __call__(self, args, **kwargs):
        self.commands.append(args)
        result = ""
        if args[0] == "version":
            result = self.api
        elif args[0] == "context":
            result = [{"Endpoints": {"docker": {"Host": "unix:///var/run/docker.sock"}}}]
        elif args[0] == "info":
            result = {"MemTotal": self.memory * 1024**3, "OSType": "linux", "ID": self.context}
        elif args[0] == "ps":
            result = "\n".join(self.running)
        elif args[0] == "inspect":
            result = self.rows()
        elif args[:2] == ["volume", "ls"]:
            result = "\n".join(self.volumes) if not args[-1].endswith("$") else (
                args[-1][6:-1] if args[-1][6:-1] in self.volumes else "")
        elif args[:2] == ["volume", "inspect"]:
            result = [{"Name": name, "Labels": self.volumes[name]} for name in args[2:]]
        elif args[0] == "compose":
            assert args[1:3] == ["--project-name", "usdb-testnet-explorer"]
            command = args[args.index("-f") + 2:]
            if command[0] != "config":
                assert kwargs.get("capture") and kwargs.get("timeout"), command
            if self.failure and self.failure(command):
                raise subprocess.CalledProcessError(1, args, stderr="do-not-print-secret")
            if command == ["down"]:
                self.running = []
            elif command[:2] == ["up", "-d"] and "rpc-relay" not in command:
                self.attach()
            elif command[0] == "exec":
                request = json.loads(next(x.split("=", 1)[1] for x in command if x.startswith("--post-data=")))
                result = rpc_response(self.chain, request)
            else:
                assert command[0] in ("config", "pull", "build", "run", "up"), command
        else:
            raise AssertionError(args)
        return SimpleNamespace(stdout=result if isinstance(result, str) else json.dumps(result))

    @property
    def mutations(self):
        return [args[args.index("-f") + 2:] for args in self.commands
                if args[0] == "compose" and args[-1] != "--quiet"]


def docker_cli(executable, root, kit):
    """Keep simulated volumes and running state across subprocesses for the packaged CLI."""
    from pathlib import Path
    tests = Path(__file__).resolve().parents[1]
    executable.write_text(f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
sys.path.insert(0, {str(tests)!r})
from common.server_lifecycle import Docker
from common.public_services import PublicRpcFixture
root = Path({str(root)!r})
fixture = PublicRpcFixture(json.loads(Path({str(kit / 'networks/usdb-testnet-v1.json')!r}).read_text()))
docker = Docker(root, fixture)
state = Path("engine.json")
if state.exists():
    docker.__dict__.update(json.loads(state.read_text()))
args = sys.argv[1:]
if "pull" in args and os.environ.get("FAIL_PULL"):
    print("do-not-print-secret", file=sys.stderr)
    sys.exit(1)
if "down" in args:
    Path("down").touch()
print(docker(args, capture=True, timeout=30).stdout)
state.write_text(json.dumps({{k:v for k,v in vars(docker).items() if k in ("running","volumes","doc")}}))
""")
    executable.chmod(0o700)
