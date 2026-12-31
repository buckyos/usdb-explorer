"""Reviewed local changes to a single Explorer deployment, independent of the node."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tempfile

import node_discovery
from public_config import image_lock, load_config, read_json
from server_connect import BASE
from server_snapshot import RELEASE, SERVICES
import usdb_public as public

SCHEMA = "usdb-explorer-maintenance:v1"
BACKUP = re.compile(r"[0-9]{8}T[0-9]{6}-[0-9a-f]{6}")
VOLUMES = {"postgres-data", "backend-data", "anchor-data", "faucet-data", "rpc-socket"}
ERRORS = (*node_discovery.ERRORS, subprocess.SubprocessError)


class Blocked(ValueError):
    """A fixed diagnostic safe for logs and terminal output."""


def require(condition, message):
    if not condition:
        raise Blocked(message)


def add_parser(commands):
    """All downtime operations are previews until the operator repeats the reviewed digest."""
    for name, help_text in (
        ("install", "Plan a new site from an operator config or node draft"),
        ("upgrade", "Plan a replacement preserving the deployment ID and credentials"),
        ("backup", "Copy and verify the prepared configuration, excluding data volumes"),
        ("backups", "List adjacent configuration backups without contacting Docker"),
        ("restore", "Plan recovery from a verified backup ID in the same location"),
        ("uninstall", "Plan removal of site containers, preserving tools, credentials and volumes"),
    ):
        cmd = commands.add_parser(name, help=help_text)
        cmd.set_defaults(maintenance=True)
        cmd.add_argument("--state-dir", type=Path, default=BASE / "default")
        if name in ("install", "upgrade"):
            cmd.add_argument("--config", type=Path, default=BASE / "config.json")
        if name == "restore":
            cmd.add_argument("--backup", required=True, help="ID printed by server backups")
        if name in ("restore", "upgrade"):
            cmd.add_argument("--data-compatible", action="store_true",
                             help="Confirm the target release can open the current or separately restored data")
        if name not in ("backup", "backups"):
            cmd.add_argument("--apply", metavar="PLAN_ID", help="Apply this exact preview after rechecking")
            if name != "uninstall":
                cmd.add_argument("--accept-limited", action="store_true",
                                 help="Accept the reviewed upstream capability limitations")


def identifier():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(3)


def backup_path(root, key):
    require(isinstance(key, str) and BACKUP.fullmatch(key), "Invalid backup ID. Use server backups.")
    return root.with_name(root.name + ".backup-" + key)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass
class Generation:
    path: Path
    manifest: dict
    config: dict
    identity: dict
    document: dict

    @property
    def version(self):
        return self.manifest.get("release_version")

    @property
    def project(self):
        return self.document["name"]

    @classmethod
    def read(cls, path, root):
        """Even a renamed backup must target the exact original mount paths and project."""
        require(path.is_dir() and not path.is_symlink() and path.stat().st_uid == os.geteuid()
                and not path.stat().st_mode & 0o077, "Use a private deployment directory owned by this user.")
        require(all(not item.is_symlink() and (item.is_file() or item.is_dir()) for item in path.rglob("*")),
                "Unexpected links or special files in deployment.")
        manifest = public.verify(path, location=root)
        actual = {str(p.relative_to(path)) for p in path.rglob("*") if p.is_file()}
        require(actual == set(manifest["files"]) | {"deployment.json"}, "Unexpected files in deployment.")
        config, identity, doc = (read_json(path / name) for name in ("config.json", "identity.json", "compose.json"))
        require(RELEASE.fullmatch(manifest.get("release_version", "development"))
                and re.fullmatch(r"[a-z][a-z0-9-]{1,47}", doc["name"]) and doc["name"] == config["deployment_id"]
                and config["network"] == identity["bundle_id"] and set(doc["services"]) <= set(SERVICES)
                and {"postgres", "backend", "frontend", "gateway", "redis"} <= set(doc["services"])
                and {"postgres-data", "backend-data"} <= set(doc["volumes"]) <= VOLUMES,
                "Deployment identity or Compose service set requires review.")
        return cls(path, manifest, config, identity, doc)

    def compatible(self, other):
        keys = ("bundle_id", "chain_id", "network_id", "genesis_block_hash")
        require(self.project == other.project and all(self.identity[k] == other.identity[k] for k in keys),
                "Deployment ID or network changed. Use a new deployment and volumes.")
        require(self.manifest["files"]["credentials.json"] == other.manifest["files"]["credentials.json"],
                "Credential mismatch. Verify the original deployment and volume backups.")


def backups(root):
    """Only list validly named siblings. Never accept arbitrary restore paths."""
    prefix = root.name + ".backup-"
    entries = []
    for path in sorted(root.parent.iterdir(), reverse=True):
        key = path.name[len(prefix):]
        if path.name.startswith(prefix) and BACKUP.fullmatch(key):
            try:
                gen = Generation.read(path, root)
                entries.append({"id": key, "status": "verified", "release": gen.version, "deployment_id": gen.project})
            except ERRORS:
                entries.append({"id": key, "status": "invalid"})
    return entries


def make_backup(old, root, key):
    """Copy the effective source and private generated files, never a live Docker volume."""
    dest = backup_path(root, key)
    require(not os.path.lexists(dest), "Backup ID already exists.")
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        copy = Path(tmp) / "snapshot"
        shutil.copytree(old.path, copy, symlinks=True)
        require(Generation.read(copy, root).manifest == old.manifest, "Deployment changed during backup.")
        copy.rename(dest)


def differences(old, new, prefix=""):
    """Expose paths and non-sensitive policy values only. Never include endpoints or file names."""
    if old == new:
        return []
    if isinstance(old, dict) and isinstance(new, dict):
        return [item for key in sorted(old.keys() | new.keys())
                for item in differences(old.get(key), new.get(key), f"{prefix}.{key}" if prefix else key)]
    if isinstance(old, dict) and new is None:
        return differences(old, {}, prefix)
    if isinstance(new, dict) and old is None:
        return differences({}, new, prefix)
    result = {"field": prefix}
    if prefix.startswith("resources.") or prefix in ("ingress.mode", "ingress.exposure", "rpc.mode") or \
            prefix.endswith((".enabled", ".client_preview", "_port")):
        result.update(before=old, after=new)
    return [result]


def ownership(root, old, target):
    """Compose names are global to an Engine. Do not stop another directory's stack."""
    project = target.project
    rows = public.project_containers(project)
    running = []
    for row in rows:
        labels = row["Config"]["Labels"] or {}
        name = labels.get("com.docker.compose.service")
        require(old and name in old.document["services"]
                and labels.get("com.docker.compose.project.working_dir") == str(root)
                and labels.get("com.docker.compose.project.config_files") == str(root / "compose.json"),
                "Another deployment owns this Compose project. Check the state directory.")
        if row["State"]["Running"]:
            running.append(name)
    return sorted(running)


def inventory(old, target, action):
    """Require matching labels before reusing named volumes, including disabled optional features."""
    prefix = target.project + "_"
    existing = set(public.docker(["volume", "ls", "-q", "--filter", f"name=^{prefix}"]).stdout.split())
    # A first start can fail after booting the private RPC relay but before creating any
    # persistent data. Never delete its socket volume. Reuse it only after checking labels.
    if action == "install" and existing:
        require(existing == {prefix + "rpc-socket"} and "rpc-socket" in target.document["volumes"],
                "Existing volumes found. Use restore or a new deployment ID.")
    keys = set(target.document["volumes"]) | (set(old.document["volumes"]) if old else set())
    present = sorted(key for key in keys if prefix + key in existing)
    # A missing volume can otherwise cause Compose to silently create a new database or wallet.
    required = set(old.document["volumes"]) if old else set()
    if action == "restore":
        required.update(target.document["volumes"])
    require(required - {"rpc-socket"} <= set(present),
            "Persistent volumes missing. Restore matching data before replacing this site.")
    if present:
        rows = json.loads(public.docker(["volume", "inspect", *(prefix + key for key in present)]).stdout)
        labels = {row["Name"]: row.get("Labels") or {} for row in rows}
        for key in present:
            expected = {"com.docker.compose.project": target.project, "com.docker.compose.volume": key}
            for generation in (old, target):
                if generation:
                    expected.update(generation.document["volumes"].get(key, {}).get("labels", {}))
            actual = labels.get(prefix + key, {})
            require(all(actual.get(k) == v for k, v in expected.items()), "Existing volume identity mismatch.")
    return present


def candidate(args, root, staging, old, version):
    """Render exactly once per invocation. Backup restores reuse the original pinned files."""
    action = args.server_command
    if action == "uninstall":
        return old
    if action == "restore":
        saved = backup_path(root, args.backup)
        generation = Generation.read(saved, root)
        # Check the current network contract and availability of operator-managed external files.
        _, identity = load_config(saved / "config.json", public.KIT)
        require(identity == generation.identity, "Backup does not match the installed network contract.")
        shutil.copytree(saved, staging, dirs_exist_ok=True, symlinks=True)
    else:
        config, identity = load_config(args.config, public.KIT)
        credentials = read_json(root / "credentials.json") if old else {
            "database": secrets.token_hex(32), "backend": secrets.token_hex(64)}
        public.render_generation(staging, root, config, identity, credentials, image_lock(public.KIT), version, public.KIT)
    target = Generation.read(staging, root)
    if old:
        old.compatible(target)
    return target


def needs_data_review(previous, target):
    """Do not assume an older CLI or an unorderable build can open newer volumes."""
    if previous == target and previous:
        return False
    if not all(v and re.fullmatch(r"\d+\.\d+\.\d+", v) for v in (previous, target)):
        return True
    return tuple(map(int, previous.split("."))) > tuple(map(int, target.split(".")))


def engine_id():
    """Pin the Engine selected by the operator, without exposing the daemon address."""
    info = json.loads(public.docker(["info", "--format", "{{json .}}"]).stdout)
    require(isinstance(info.get("ID"), str) and info["ID"], "Docker Engine identity unavailable.")
    return info["ID"]


def inspect_plan(args, root, old, target, result, engine):
    """Recheck ownership, resource limits, Compose and upstream before requesting downtime."""
    action = args.server_command
    doc = target.document
    running = ownership(root, old, target)
    services = doc["services"]
    before = old.document["services"] if old else {}
    result.update(deployment_id=target.project, previous_release=old.version if old else None,
                  target_release=None if action == "uninstall" else target.version,
                  running=running, volumes_preserved=True, backup_scope="prepared_files_only",
                  stop_required=bool(running), site_check="not_run")
    if action != "uninstall":
        result.update(changes=differences(old.config if old else {}, target.config),
                      changed_images=sorted(k for k in before.keys() | services.keys()
                                            if before.get(k, {}).get("image") != services.get(k, {}).get("image")),
                      memory_budget_gib=target.config["resources"]["memory_budget_gib"],
                      service_limit_mib=sum(public.memory_bytes(s["mem_limit"]) for s in services.values()) // 2**20,
                      image_qualified=read_json(target.path / "images.lock.json")["qualified_for_public_exposure"])
        result["stage"] = "docker_preflight"
        public.check_host(root, target.config, doc, replacing=bool(old), quiet=True)
        public.compose(target.path, ["config", "--quiet"], capture=True, timeout=30, project=target.project)
        result["stage"] = "volume_identity"
        result["existing_volumes"] = inventory(old, target, action)
        result["stage"] = "discovery"
        discovery = node_discovery.discover(target.config, target.identity)
        result["capabilities"] = {key: {k: v for k, v in row.items() if k in ("status", "code")}
                                  for key, row in discovery["checks"].items()}
        result["upstream"] = discovery["status"]
        require(discovery["status"] in ("ready", "limited"),
                "Upstream blocked. Review server discover before applying.")
    # Random credentials for a fresh site do not exist until apply. All other files are deterministic.
    files = dict(target.manifest["files"])
    if action == "install":
        for name in ("credentials.json", "compose.json", "nginx.conf", "nginx.locations.conf"):
            files.pop(name, None)
    result["stage"] = "review"
    result["plan_id"] = fingerprint([str(root), engine, result, args.backup if action == "restore" else None,
                                     old.manifest if old else None, files])[:24]
    result["required_flags"] = []
    if result.get("upstream") == "limited":
        result["required_flags"].append("--accept-limited")
    if action == "restore" or (action == "upgrade" and (
            {"postgres", "backend"}.intersection(result["changed_images"])
            or needs_data_review(old.version, target.version))):
        result["required_flags"].append("--data-compatible")


def audit(root, result):
    """Append a bounded set of fields, never Compose output, URLs, credentials or operator paths."""
    path = root.with_name("." + root.name + ".maintenance.jsonl")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077
                and info.st_nlink == 1, "Unsafe maintenance journal.")
        record = {k: result[k] for k in ("action", "site_check", "plan_id", "deployment_id", "previous_release", "target_release",
                                         "stage", "status", "planned_backup_id", "backup_id", "rollback") if k in result}
        record["time"] = datetime.now(timezone.utc).isoformat()
        line = (json.dumps(record, sort_keys=True) + "\n").encode()
        require(os.write(fd, line) == len(line), "Incomplete maintenance journal entry.")
        os.fsync(fd)
    finally:
        os.close(fd)


def check_unchanged(root, old, target):
    if old:
        require(Generation.read(root, root).manifest == old.manifest, "Deployment changed during review.")
    else:
        require(not os.path.lexists(root), "Deployment appeared during review.")
    require(Generation.read(target.path, root).manifest == target.manifest, "Candidate changed during review.")


def stop(root, project):
    public.compose(root, ["down"], capture=True, timeout=300, project=project)


def pinned_preflight(config, identity):
    return public.preflight(config, identity, rpc_factory=node_discovery.Transport(
        config["rpc"]["mode"], budget=45).usdb)


def check_before_start(root, target, *, rebuild):
    """Only start data consumers after verifying the new local relay and proxy."""
    if rebuild:
        public.stage_images(root, target.document, quiet=True, project=target.project)
    report = pinned_preflight(target.config, target.identity)
    public.check_runtime(root, target.config, target.identity, report, quiet=True, project=target.project)


def activate(root, project):
    public.compose(root, ["up", "-d", "--wait", "--wait-timeout", "180"], capture=True, timeout=240, project=project)


def switch(args, root, old, target, result, engine):
    """Revert on pre-consumer errors only. Once up is attempted migrations may already have committed."""
    remove = result["action"] == "uninstall"
    builds = any("build" in item for item in target.document["services"].values())
    if not remove and not builds:
        result["stage"] = "pull"
        public.stage_images(target.path, target.document, quiet=True, project=target.project)
    result["stage"] = "recheck"
    require(engine_id() == engine, "Docker Engine changed. Review again.")
    check_unchanged(root, old, target)
    if hasattr(args, "config"):
        require(load_config(args.config, public.KIT) == (target.config, target.identity),
                "Source configuration changed. Review again.")
    if result["action"] == "restore":
        saved = Generation.read(backup_path(root, args.backup), root)
        require(saved.manifest == target.manifest, "Backup changed. Review again.")
    require(ownership(root, old, target) == result["running"], "Running services changed. Review a new plan.")
    if not remove:
        require(inventory(old, target, result["action"]) == result["existing_volumes"],
                "Volume inventory changed. Review a new plan.")
    if old:
        key = identifier()
        dest = backup_path(root, key)
        require(not os.path.lexists(dest), "Backup name already exists.")
        result["planned_backup_id"] = key
    result.update(stage="stop" if old else "install", status="applying")
    audit(root, result)
    retired = installed = False
    try:
        if old:
            stop(root, target.project)
            require(not public.project_containers(target.project, running=True),
                    "Compose did not stop all site containers. Inspect before retrying.")
            result["stage"] = "backup"
            check_unchanged(root, old, target)
            old.path.rename(dest)
            retired = True
            result["backup_id"] = key
            if remove:
                result.update(status="uninstalled", stage="complete")
                return
        result["stage"] = "switch"
        target.path.rename(root)
        installed = True
        result["stage"] = "runtime_preflight"
        require(engine_id() == engine, "Docker Engine changed. Check the active context.")
        current = Generation.read(root, root)
        require(current.manifest == target.manifest, "Unexpected candidate after switch.")
        public.check_host(root, target.config, target.document, quiet=True)
        require(inventory(old, target, result["action"]) == result["existing_volumes"],
                "Persistent volumes changed during maintenance.")
        check_before_start(root, target, rebuild=builds)
        result["stage"] = "start_consumers"
        audit(root, result)
    except (*ERRORS, KeyboardInterrupt):
        # Do not remove a candidate if Docker cannot confirm shutdown. Its files may still be mounted.
        result["rollback"] = "manual_review"
        try:
            if installed:
                require(engine_id() == engine, "Docker Engine changed.")
                stop(root, target.project)
                require(not public.project_containers(target.project, running=True),
                        "Candidate shutdown not confirmed.")
                root.rename(target.path)
            if retired:
                dest.rename(root)
                result.pop("backup_id", None)
            if old and result["stage"] != "stop":
                if result["running"] and set(result["running"]) == set(old.document["services"]):
                    require(Generation.read(root, root).manifest == old.manifest, "Previous files changed.")
                    require(engine_id() == engine, "Docker Engine changed.")
                    public.check_host(root, old.config, old.document, quiet=True)
                    inventory(old, old, "upgrade")
                    check_before_start(root, old, rebuild=any("build" in s for s in old.document["services"].values()))
                    activate(root, target.project)
                    result["rollback"] = "previous_started"
                else:
                    result["rollback"] = "previous_stopped"
            elif not old:
                result["rollback"] = "not_installed"
        except (*ERRORS, KeyboardInterrupt):
            result["rollback"] = "manual_review"
        raise
    # The backend entrypoint can migrate databases even if Compose times out or exits non-zero.
    result["rollback"] = "data_review_required"
    activate(root, target.project)
    result.update(stage="site_check", status="started", rollback="not_needed", site_check="unavailable")
    try:
        check = public.check_ingresses(target.config, target.identity, upstream_check=pinned_preflight)
        result["site_check"] = check["status"]
        result["paths"] = {row["name"]: row["status"] for row in check["ingress_results"]}
    except (*ERRORS, KeyboardInterrupt):
        # A missing observation is never a reason to reopen a migrated database with old images.
        pass
    if result["site_check"] in ("CHECKED", "CHECKED_NO_TRANSACTION_SAMPLE"):
        result.update(stage="complete", next="Verify the public origin separately from an external client.")
    else:
        result["next"] = "Containers started. Inspect status, indexing and check before publishing the site."


def maintain(args, root, version, result):
    """The caller holds the same locks as legacy prepare, setup and up."""
    action = args.server_command
    result["stage"] = "deployment"
    if action == "backups":
        result.update(status="listed", backups=backups(root), backup_scope="prepared_files_only")
        return
    old = Generation.read(root, root) if os.path.lexists(root) else None
    if action == "install":
        require(not old, "Deployment already exists. Use server upgrade.")
    elif action != "restore":
        require(old, "Missing deployment. Use server install or restore a verified backup.")
    if action == "backup":
        result.update(stage="backup", deployment_id=old.project, previous_release=old.version,
                      backup_id=identifier(), backup_scope="prepared_files_only")
        make_backup(old, root, result["backup_id"])
        result.update(status="saved", stage="complete")
        audit(root, result)
        return
    require(not any(os.environ.get(k) for k in ("COMPOSE_PROJECT_NAME", "COMPOSE_ENV_FILES", "COMPOSE_REMOVE_ORPHANS")),
            "Unset Compose project, environment file and orphan removal overrides before maintenance.")
    with tempfile.TemporaryDirectory(prefix=".usdb-candidate-", dir=root.parent) as tmp:
        result["stage"] = "candidate"
        target = candidate(args, root, Path(tmp), old, version)
        result["stage"] = "ownership"
        engine = engine_id()
        inspect_plan(args, root, old, target, result, engine)
        if args.apply is None:
            result["status"] = "planned"
            return
        require(args.apply == result["plan_id"], "Plan changed. Review again before applying.")
        for flag in result["required_flags"]:
            require(getattr(args, flag[2:].replace("-", "_")), f"Review the preview and confirm with {flag}.")
        try:
            switch(args, root, old, target, result, engine)
        except (*ERRORS, KeyboardInterrupt):
            result["status"] = "failed"
            audit(root, result)
            raise
        audit(root, result)


def execute(args, version):
    """Return one machine-readable result. Never echo arbitrary Docker or configuration errors."""
    result = {"schema_version": SCHEMA, "action": args.server_command, "tool": version,
              "status": "blocked", "stage": "lock"}
    code = 0
    try:
        require(not args.state_dir.expanduser().is_symlink(), "Select a real state directory.")
        root = public.safe_directory(args.state_dir)
        require(root.name and not public.KIT.is_relative_to(root) and not root.is_relative_to(public.KIT), "Invalid deployment directory.")
        require(not re.search(r"\.backup-\d{8}T\d{6}-[a-f0-9]{6}$", root.name),
                "Select the deployment directory, not a backup.")
        with ExitStack() as stack:
            if hasattr(args, "config"):
                args.config = public.safe_directory(args.config)
                require(not args.config.is_relative_to(root), "Keep the source config outside the deployment.")
                stack.enter_context(public.operation_lock(args.config))
            stack.enter_context(public.operation_lock(root))
            maintain(args, root, version, result)
            if result["stage"] == "site_check":
                code = 1
    except (*ERRORS, KeyboardInterrupt) as error:
        code = 1
        if result["status"] == "applying":
            result["status"] = "failed"
        if result["status"] in ("started", "saved", "uninstalled"):
            result["error"] = "Operation completed but final bookkeeping failed. Inspect state before retrying."
        elif isinstance(error, Blocked):
            result["error"] = str(error)
        elif isinstance(error, subprocess.SubprocessError):
            result["error"] = "Docker failed or timed out. Inspect status and logs before retrying."
        else:
            result["error"] = "Check the reported stage, operation locks, file integrity, host and deployment settings."
    print(json.dumps(result, indent=2))
    return code
