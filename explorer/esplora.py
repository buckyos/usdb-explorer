"""Manage one optional electrs project without joining the public stack or owning Core."""
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

import esplora_checks as checks
from public_config import DIGEST_IMAGE, ESPLORA_FEATURES, endpoint, fields, read_json, validate_esplora
import usdb_public as public

SCHEMA = "usdb-explorer-esplora:v1"
DEFAULT = Path.home() / ".config/usdb-public"


def add_parser(actions):
    command = actions.add_parser("esplora", help="Operate an isolated optional Bitcoin address index")
    commands = command.add_subparsers(dest="action", required=True)
    for name in ("prepare", "up", "down", "status", "check", "measure"):
        parser = commands.add_parser(name)
        target = parser.add_mutually_exclusive_group()
        target.add_argument("--state-dir", type=Path, default=DEFAULT / "esplora",
                            help="Dedicated Esplora directory including index data")
        if name == "prepare":
            parser.add_argument("--config", type=Path, default=DEFAULT / "esplora.json")
            parser.add_argument("--replace", action="store_true", help="Replace stopped settings, keeping index data")
        if name in ("check", "measure", "status"):
            target.add_argument("--gateway-state-dir", type=Path,
                                help="Inspect the Esplora source of this prepared Gateway instead (no lifecycle access)")
        if name == "measure":
            parser.add_argument("--phase", choices=["bootstrap", "catchup", "reorg", "steady"], required=True)
            parser.add_argument("--samples", type=int, default=3)
            parser.add_argument("--interval", type=int, default=10, help="Seconds between probes")


def validate(config, root):
    fields(config, {"image", "url", "bitcoin_url", "metrics_url", "auth_file", "memory_gib", "cpus", "min_free_gib"})
    if (not isinstance(config["image"], str) or not DIGEST_IMAGE.fullmatch(config["image"])
            or not re.match("[a-z0-9]", config["image"])):
        raise ValueError("electrs requires a trusted image pinned by sha256 digest")
    origins = ("url", "bitcoin_url", "metrics_url")
    for key in origins:
        url = endpoint(config[key], origin=True)
        if (not url.port or config[key] != f"http://127.0.0.1:{url.port}"
                or url.port < 1024 or any(config[k] == config[key] for k in origins if k != key)):
            raise ValueError("use distinct http://127.0.0.1:<port> origins with unprivileged ports")
    auth = Path(config["auth_file"])
    if not auth.is_absolute() or public.safe_directory(auth) != auth or auth.is_relative_to(root):
        raise ValueError("use a canonical absolute path to a dedicated Core auth file outside the index")
    for key in ("cpus", "memory_gib", "min_free_gib"):
        if type(config[key]) is not int or config[key] < 1:
            raise ValueError(f"{key} must be a positive integer")


def document(config, root, project):
    """Only the index is writable. Never mount the node data directory or expose public ports."""
    def mount(source, target, readonly):
        return {"type": "bind", "source": str(source), "target": target,
                "read_only": readonly, "bind": {"create_host_path": False}}

    return {"name": project, "services": {"electrs": {
        "image": config["image"], "network_mode": "host", "read_only": True,
        "user": f"{os.getuid()}:{os.getgid()}", "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"], "restart": "no", "stop_grace_period": "2m",
        "cpus": config["cpus"], "mem_limit": f'{config["memory_gib"]}g',
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
        "ulimits": {"nofile": {"soft": 100000, "hard": 100000}},
        "volumes": [mount(root / "index", "/data", False), mount(config["auth_file"], "/auth/.cookie", True)],
        "entrypoint": ["/usr/local/bin/electrs"],
        "command": ["--network", "mainnet", "--jsonrpc-import", "--daemon-dir", "/auth",
                    "--daemon-rpc-addr", endpoint(config["bitcoin_url"]).netloc, "--db-dir", "/data",
                    "--http-addr", endpoint(config["url"]).netloc, "--daemon-parallelism", "2",
                    "--db-parallelism", str(config["cpus"]),
                    "--electrum-rpc-addr", "127.0.0.1:0", "--monitoring-addr", endpoint(config["metrics_url"]).netloc]
    }}}


def deployment(root):
    runtime = root / "runtime"
    manifest = read_json(runtime / "esplora.json")
    if (runtime.is_symlink() or manifest.get("schema_version") != SCHEMA
            or manifest.get("state_dir") != str(root)
            or not re.fullmatch(r"usdb-esplora-[a-f0-9]{16}", manifest["project"])
            or set(manifest["files"]) != {"compose.json", "config.json"}):
        raise ValueError("invalid Esplora deployment or location")
    public.verify_files(runtime, manifest["files"])
    config = read_json(runtime / "config.json")
    doc = read_json(runtime / "compose.json")
    if doc["name"] != manifest["project"] or set(doc["services"]) != {"electrs"}:
        raise ValueError("unexpected Compose project")
    return config, doc


def containers(root, doc):
    public.require_local_docker()
    found = public.project_containers(doc["name"])
    for item in found:
        labels = item["Config"].get("Labels") or {}
        if (labels.get("com.docker.compose.project.working_dir") != str(root / "runtime")
                or labels.get("com.docker.compose.service") != "electrs"):
            raise ValueError("another deployment owns this Compose project")
    return found


def validate_index(root):
    data = root / "index"
    if data.is_symlink() or not data.is_dir() or data.stat().st_uid != os.getuid():
        raise ValueError("missing or unsafe Esplora index directory")


def prepare(root, args):
    config = read_json(args.config.expanduser())
    validate(config, root)
    checks.credentials(config["auth_file"])
    runtime = root / "runtime"
    if os.getuid() == 0:
        raise ValueError("prepare Esplora as a non-root operator")
    replacing = root.exists()
    if replacing:
        if not args.replace or not runtime.is_dir():
            raise ValueError("use a new Esplora directory or --replace after esplora down")
        _, previous = deployment(root)
        validate_index(root)
        if containers(root, previous):
            raise ValueError("run esplora down before replacing configuration")
        project = previous["name"]
    else:
        project = "usdb-esplora-" + secrets.token_hex(8)
    # Publish a new generation atomically. Never copy, traverse or unlink an existing database.
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".esplora-") as tmp:
        base = Path(tmp) / "state"
        base.mkdir(mode=0o700)
        stage = base / "runtime"
        stage.mkdir(mode=0o700)
        public.write_json(stage / "config.json", config)
        public.write_json(stage / "compose.json", document(config, root, project))
        public.write_json(stage / "esplora.json", dict(schema_version=SCHEMA, state_dir=str(root),
                                                       project=project, files=public.file_hashes(stage)))
        if replacing:
            backup = root / ("runtime.backup-" + secrets.token_hex(6))
            runtime.rename(backup)
            try:
                stage.rename(runtime)
            except OSError:
                backup.rename(runtime)
                raise
        else:
            (base / "index").mkdir(mode=0o700)
            base.rename(root)
    return dict(status="PREPARED", gateway_source={"url": config["url"]})


def lifecycle(root, args):
    if args.action in {"prepare", "up"}:
        public.verify_kit(public.KIT)
    if args.action == "prepare":
        return prepare(root, args)
    config, doc = deployment(root)
    containers(root, doc)
    command = ["--project-name", doc["name"]]
    if args.action == "down":
        public.compose(root / "runtime", command + ["down"], capture=True, timeout=180)
        return dict(status="STOPPED", index_retained=True)
    validate(config, root)
    validate_index(root)
    if not os.getuid() or document(config, root, doc["name"]) != doc:
        raise ValueError("unexpected user or runtime settings; re-prepare as the original operator")
    if checks.storage(root, config)["below_reserve"]:
        raise ValueError("insufficient disk space for the configured Esplora reserve")
    public.require_resources({"resources": {"memory_budget_gib": config["memory_gib"],
                                            "other_services_memory_gib": "auto"}}, doc, quiet=True)
    height = checks.core_tip(config)
    public.compose(root / "runtime", command + ["up", "-d", "electrs"], capture=True, timeout=600)
    return dict(status="START_REQUESTED", core_height=height, next="Run esplora check after indexing")


def report(args, root):
    config = None
    if args.gateway_state_dir:
        gateway = public.safe_directory(args.gateway_state_dir)
        public.verify(gateway)
        settings = read_json(gateway / "config.json")
        source = settings.get("bitcoin_addresses", {}).get("esplora")
        if source is None:
            return dict(status="DISABLED")
        validate_esplora(source, local=settings["rpc"].get("mode") == "local-node")
        if args.action == "status":
            return dict(status="CONFIGURED", features=[k for k in ESPLORA_FEATURES if source.get(k, True)])
        url = source["url"]
    else:
        if not root.exists() and args.action == "status":
            return dict(status="NOT_PREPARED")
        config, doc = deployment(root)
        validate_index(root)
        if args.action == "status":
            found = containers(root, doc)
            validate(config, root)
            return dict(status="OBSERVED", containers=[item["State"]["Status"] for item in found],
                        metrics=checks.metrics(config),
                        **checks.storage(root, config, allocated=True))
        validate(config, root)
        url = config["url"]

    options = {}
    if args.action == "measure":
        if not 2 <= args.samples <= 1440 or not 1 <= args.interval <= 3600:
            raise ValueError("use 2-1440 samples at intervals of 1-3600 seconds")
        options = dict(phase=args.phase, samples=args.samples, interval=args.interval)
    return checks.observe(url, managed=config, root=root, **options)


def execute(args, root):
    if args.action in {"prepare", "up", "down"}:
        # Check before creating a lock or missing parent directories inside another deployment.
        if ((root / "deployment.json").exists()
                or any((path / "deployment.json").exists() or (path / "runtime/esplora.json").exists()
                       for path in root.parents)):
            raise ValueError("use an independent state directory")
        if args.action != "prepare" and not root.is_dir():
            raise ValueError("Esplora is not prepared")
        with public.operation_lock(root):
            result = lifecycle(root, args)
    else:
        result = report(args, root)
    print(json.dumps(dict(schema_version="usdb-explorer-esplora-report:v1", **result), indent=2))
    if args.action in {"check", "measure"}:
        return int(result["status"] != "OK" or result.get("below_reserve", False))
    return 0
