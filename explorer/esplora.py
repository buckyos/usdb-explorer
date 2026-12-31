"""Manage one optional electrs project without joining the public stack or owning Core."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

import esplora_checks as checks
from public_config import DIGEST_IMAGE, ESPLORA_FEATURES, GIB, endpoint, fields, read_json, validate_esplora
import usdb_public as public

SCHEMA = "usdb-explorer-esplora:v1"
LOCAL_ID = re.compile(r"sha256:[a-f0-9]{64}")
ELECTRS_REVISION = "251e99dbc49be93ca61fbc2541d7219374a3cf80"
DEFAULT = Path.home() / ".config/usdb-public"


def add_parser(actions):
    command = actions.add_parser("esplora", help="Operate an isolated optional Bitcoin address index")
    commands = command.add_subparsers(dest="action", required=True)
    descriptions = {
        "install": "Build or pull the index image and prepare settings without starting it",
        "prepare": "Prepare settings offline for a pinned image, without starting the index",
        "up": "Check resources and start the managed index",
        "down": "Stop the managed index, keeping all data",
        "status": "Inspect installation, mode, guard and space",
        "check": "Check index consistency and optional Core agreement",
        "measure": "Sample index progress, consistency and resource usage",
    }
    for name, description in descriptions.items():
        parser = commands.add_parser(name, help=description, description=description)
        target = parser.add_mutually_exclusive_group()
        target.add_argument("--state-dir", type=Path, default=DEFAULT / "esplora",
                            help="Dedicated Esplora directory including index data")
        if name in ("install", "prepare"):
            parser.add_argument("--config", type=Path, default=DEFAULT / "esplora.json",
                                help="Private operator settings (default ~/.config/usdb-public/esplora.json)")
            parser.add_argument("--replace", action="store_true", help="Replace stopped settings, keeping index data")
        if name in ("check", "measure", "status"):
            target.add_argument("--gateway-state-dir", type=Path,
                                help="Inspect the Esplora source of this prepared Gateway instead (no lifecycle access)")
        if name == "measure":
            parser.add_argument("--phase", choices=["bootstrap", "catchup", "reorg", "steady"], required=True)
            parser.add_argument("--samples", type=int, default=3)
            parser.add_argument("--interval", type=int, default=10, help="Seconds between probes")


def validate(config, root, *, install=False):
    fields(config, {"image", "url", "bitcoin_url", "metrics_url", "auth_file", "memory_gib", "cpus",
                    "min_free_gib"}, {"mode"})
    if config.get("mode", "full") not in ("light", "full"):
        raise ValueError("Esplora mode must be light or full")
    image = config["image"]
    if image == "build":
        if not install:
            raise ValueError("use esplora install to build a local image")
    elif not isinstance(image, str) or not (LOCAL_ID.fullmatch(image) or (
            DIGEST_IMAGE.fullmatch(image) and re.match("[a-z0-9]", image))):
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
    if config["min_free_gib"] >= 2**33:
        raise ValueError("disk threshold exceeds signed 64-bit byte range")


def document(config, root, project):
    """Only the index is writable. Never mount the node data directory or expose public ports."""
    def mount(source, target, readonly):
        return {"type": "bind", "source": str(source), "target": target,
                "read_only": readonly, "bind": {"create_host_path": False}}

    return {"name": project, "services": {"electrs": {
        **({"pull_policy": "never"} if LOCAL_ID.fullmatch(config["image"]) else {}),
        "image": config["image"], "network_mode": "host", "read_only": True,
        "user": f"{os.getuid()}:{os.getgid()}", "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"], "restart": "no", "stop_grace_period": "2m",
        "cpus": config["cpus"], "mem_limit": f'{config["memory_gib"]}g',
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
        "ulimits": {"nofile": {"soft": 100000, "hard": 100000}},
        "volumes": [mount(root / "index", "/data", False), mount(config["auth_file"], "/auth/.cookie", True),
                    mount(root / "runtime/guard-electrs.sh", "/guard-electrs.sh", True)],
        "entrypoint": ["/bin/sh", "/guard-electrs.sh", str(config["min_free_gib"] * GIB),
                       "/usr/local/bin/electrs"],
        "command": ["--network", "mainnet", *(["--lightmode"] if config.get("mode") == "light" else []),
                    "--jsonrpc-import", "--daemon-dir", "/auth",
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
            or set(manifest["files"]) not in ({"compose.json", "config.json"},
                                             {"compose.json", "config.json", "guard-electrs.sh"})):
        raise ValueError("invalid Esplora deployment or location")
    public.verify_files(runtime, manifest["files"])
    config = read_json(runtime / "config.json")
    doc = read_json(runtime / "compose.json")
    guarded = "guard-electrs.sh" in manifest["files"]
    if (doc["name"] != manifest["project"] or set(doc["services"]) != {"electrs"}
            or manifest.get("mode", "full") != config.get("mode", "full")
            or ("/guard-electrs.sh" in doc["services"]["electrs"]["entrypoint"]) != guarded):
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


def image_info(reference):
    info = json.loads(public.docker(["image", "inspect", reference]).stdout)
    if not isinstance(info, list) or len(info) != 1 or not LOCAL_ID.fullmatch(info[0].get("Id", "")):
        raise ValueError("cannot resolve exact electrs image identity")
    return info[0]


def verify_built_image(reference):
    info = image_info(reference)
    labels = info["Config"].get("Labels") or {}
    if ((LOCAL_ID.fullmatch(reference) and info["Id"] != reference)
            or labels.get("org.opencontainers.image.source") != "https://github.com/Blockstream/electrs"
            or labels.get("org.opencontainers.image.revision") != ELECTRS_REVISION):
        raise ValueError("local electrs image ID, source or revision mismatch")
    return info["Id"]


def install_image(reference):
    """Keep Docker build context separate from operator state, credentials, and node data."""
    if reference == "build":
        tag = "usdb-explorer-electrs:local-" + secrets.token_hex(8)
        print("Building electrs locally. The first build may take up to two hours.", file=sys.stderr, flush=True)
        with tempfile.TemporaryDirectory(prefix="esplora-build-") as context:
            recipe = public.KIT / "assets/Dockerfile.electrs"
            (Path(context) / "Dockerfile").write_bytes(recipe.read_bytes())
            try:
                public.docker(["buildx", "build", "--load", "--platform", "linux/amd64",
                               "--tag", tag, context], timeout=7200)
            except subprocess.CalledProcessError:
                raise ValueError("electrs build failed; check Buildx, network access, Docker storage and build history") from None
        return verify_built_image(tag)
    if LOCAL_ID.fullmatch(reference):
        return verify_built_image(reference)
    print("Pulling the pinned electrs image.", file=sys.stderr, flush=True)
    try:
        public.docker(["pull", reference], timeout=1800)
    except subprocess.CalledProcessError:
        raise ValueError("electrs pull failed; check the repository, digest and registry access") from None
    # Docker may canonicalize repository aliases. Inspect the requested reference, then match its digest.
    digest = reference.split("@")[1]
    if not any(value.endswith("@" + digest) for value in image_info(reference).get("RepoDigests") or []):
        raise ValueError("pulled electrs image digest mismatch")
    return reference


def prepare(root, args):
    config = read_json(args.config.expanduser())
    install = args.action == "install"
    validate(config, root, install=install)
    checks.credentials(config["auth_file"])
    runtime = root / "runtime"
    if os.getuid() == 0:
        raise ValueError("prepare Esplora as a non-root operator")
    replacing = root.exists()
    if replacing:
        if not args.replace or not runtime.is_dir():
            raise ValueError("use a new Esplora directory or --replace after esplora down")
        old, previous = deployment(root)
        if old.get("mode", "full") != config.get("mode", "full"):
            raise ValueError("index mode cannot change in place; choose a new Esplora state directory")
        validate_index(root)
        if containers(root, previous):
            raise ValueError("run esplora down before replacing configuration")
        project = previous["name"]
    else:
        project = "usdb-esplora-" + secrets.token_hex(8)
    if install:
        public.require_local_docker()
        if checks.storage(root, config, preparing=True)["below_reserve"]:
            raise ValueError("insufficient disk space for the configured Esplora reserve")
        config["image"] = install_image(config["image"])
        if checks.storage(root, config, preparing=True)["below_reserve"]:
            raise ValueError("disk reserve reached during installation; existing settings retained")
    # Publish a new generation atomically. Never copy, traverse or unlink an existing database.
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".esplora-") as tmp:
        base = Path(tmp) / "state"
        base.mkdir(mode=0o700)
        stage = base / "runtime"
        stage.mkdir(mode=0o700)
        guard = stage / "guard-electrs.sh"
        guard.write_bytes((public.KIT / "assets/guard-electrs.sh").read_bytes())
        guard.chmod(0o600)
        public.write_json(stage / "config.json", config)
        public.write_json(stage / "compose.json", document(config, root, project))
        public.write_json(stage / "esplora.json", dict(schema_version=SCHEMA, state_dir=str(root),
                                                      mode=config.get("mode", "full"), project=project,
                                                      files=public.file_hashes(stage)))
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
    return dict(status="INSTALLED" if install else "PREPARED", gateway_source={"url": config["url"]},
                mode=config.get("mode", "full"), image=config["image"], disk_guard=True)


def lifecycle(root, args):
    if args.action in {"install", "prepare", "up"}:
        public.verify_kit(public.KIT)
    if args.action in {"install", "prepare"}:
        return prepare(root, args)
    config, doc = deployment(root)
    containers(root, doc)
    command = ["--project-name", doc["name"]]
    if args.action == "down":
        public.compose(root / "runtime", command + ["down"], capture=True, timeout=180)
        return dict(status="STOPPED", index_retained=True)
    validate(config, root)
    validate_index(root)
    if "/guard-electrs.sh" not in doc["services"]["electrs"]["entrypoint"]:
        raise ValueError("legacy index has no disk guard; run esplora down then esplora prepare --replace")
    if not os.getuid() or document(config, root, doc["name"]) != doc:
        raise ValueError("unexpected user or runtime settings; re-prepare as the original operator")
    if checks.storage(root, config)["below_reserve"]:
        raise ValueError("insufficient disk space for the configured Esplora reserve")
    public.require_resources({"resources": {"memory_budget_gib": config["memory_gib"],
                                            "other_services_memory_gib": "auto"}}, doc, quiet=True)
    if LOCAL_ID.fullmatch(config["image"]):
        verify_built_image(config["image"])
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
        validate(config, root)
        if args.action == "status":
            found = containers(root, doc)
            guarded = "/guard-electrs.sh" in doc["services"]["electrs"]["entrypoint"]
            stopped = [item["State"]["ExitCode"] for item in found if item["State"]["Status"] == "exited"]
            return dict(status="OBSERVED", containers=[item["State"]["Status"] for item in found],
                        mode=config.get("mode", "full"), disk_guard=guarded, exit_codes=stopped,
                        guard_stop=guarded and any(code in (75, 76) for code in stopped),
                        metrics=checks.metrics(config),
                        **checks.storage(root, config, allocated=True))
        url = config["url"]

    options = {}
    if args.action == "measure":
        if not 2 <= args.samples <= 1440 or not 1 <= args.interval <= 3600:
            raise ValueError("use 2-1440 samples at intervals of 1-3600 seconds")
        options = dict(phase=args.phase, samples=args.samples, interval=args.interval)
    return checks.observe(url, managed=config, root=root, **options)


def execute(args, root):
    if args.action in {"install", "prepare", "up", "down"}:
        # Check before creating a lock or missing parent directories inside another deployment.
        if ((root / "deployment.json").exists()
                or any((path / "deployment.json").exists() or (path / "runtime/esplora.json").exists()
                       for path in root.parents)):
            raise ValueError("use an independent state directory")
        if args.action not in {"install", "prepare"} and not root.is_dir():
            raise ValueError("Esplora is not prepared")
        with public.operation_lock(root):
            result = lifecycle(root, args)
    else:
        result = report(args, root)
    print(json.dumps(dict(schema_version="usdb-explorer-esplora-report:v1", **result), indent=2))
    if args.action in {"check", "measure"}:
        return int(result["status"] != "OK" or result.get("below_reserve", False))
    return 0
