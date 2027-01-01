"""Manage an existing private pairing on Linux without changing its grants or the site."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import time

import server_collector as collector
from server_connect import BASE
from server_lifecycle import Generation
from server_link import Refused, check, digest, encode, openssl, private_dir, protected, save
from server_pair import FAILURES, Listener, Reader, open_lock
import server_pair_units as systemd
import server_snapshot as model
import usdb_public as public

SCHEMA = "usdb-explorer-pair-service:v1"
HINTS = {
    "LINGER_REQUIRED": "Use enable --enable-linger to allow this user's services to run without a login.",
    "LINGER_NOT_ENABLED": "An administrator may need to run loginctl enable-linger for this user.",
    "USER_MANAGER_UNAVAILABLE": "Use a login session with a working systemctl --user and user bus.",
    "UNIT_CONFLICT": "Inspect the named user units, their origins and overrides. No foreign unit is managed.",
    "UNIT_DRIFT": "Restore the managed unit files before retrying.",
    "RELOAD_REQUIRED": "Review the changes and run systemctl --user daemon-reload before retrying.",
    "REVIEW_REQUIRED": "Rerun this command with --apply and the current plan ID.",
    "STOP_REQUIRED": "Run service disable before replacing or removing a managed installation.",
    "SITE_MISMATCH": "Check the prepared deployment. Use a separate pairing identity for another site.",
    "INVALID_CERTIFICATE": "Check the site clock, server certificate, private key and dedicated CA.",
    "SYSTEMD_START_FAILED": "Check both unit journals for a port conflict, another collector or an unavailable deployment.",
    "SERVICE_NOT_READY": "Inspect the two user units and the snapshot with service status.",
}


def add_parser(actions):
    service = actions.add_parser("service", help="Manage a dedicated systemd user collector and private reader")
    commands = service.add_subparsers(dest="operation", required=True)
    for action, description in (
        ("install", "Preview or apply installation/update of two stopped user services"),
        ("status", "Inspect registration, current runtime, linger and snapshot freshness"),
        ("start", "Start both units for this user session without changing startup policy"),
        ("stop", "Stop both units now without changing startup policy"),
        ("restart", "Restart the collector and reader, retaining pairing credentials"),
        ("enable", "Start both units and enable startup without an interactive login"),
        ("disable", "Stop both units and disable future startup, keeping account linger"),
        ("uninstall", "Remove disabled units only, retaining the pairing directory and snapshot"),
        ("run", "Internal systemd service entry point"),
    ):
        cmd = commands.add_parser(action, help=description)
        if action in ("install", "uninstall"):
            cmd.add_argument("--apply", metavar="PLAN_ID", help="Apply this exact preview after rechecking")
        if action == "install":
            cmd.add_argument("--state-dir", type=Path, help="Prepared site directory (default: current or CLI default)")
            cmd.add_argument("--interval", type=int, help="Seconds between collections, 30 to 90 (default: current or 60)")
        if action == "enable":
            cmd.add_argument("--enable-linger", action="store_true",
                             help="Allow loginctl to enable account-wide persistence for the current user")
        if action == "run":
            cmd.add_argument("role", choices=systemd.ROLES)
            cmd.add_argument("--revision", required=True)


def identity(state):
    try:
        generation = Generation.read(state, state)
        return collector.site_identity(generation.config, generation.identity)
    except FAILURES:
        raise Refused("SITE_MISMATCH") from None


def certificate_status(reader):
    """Inspect the actual private listener identity, independently of App grant lifetimes."""
    try:
        reader.tls()
        ca, leaf = reader.root / "ca.pem", reader.root / "server.pem"
        openssl("verify", "-CAfile", str(ca), "-purpose", "sslserver", "-verify_ip", reader.profile["host"], str(leaf))
        dates = []
        for path in (ca, leaf):
            end = openssl("x509", "-in", str(path), "-noout", "-enddate").decode().strip()
            dates.append(ssl.cert_time_to_seconds(end.split("=", 1)[1]))
        expires = min(dates)
        return {"state": "expiring" if expires - time.time() <= 30 * 86400 else "valid", "expires_at": expires}
    except FAILURES:
        raise Refused("INVALID_CERTIFICATE") from None


def validate_reader(root):
    reader = Reader(root)
    data = reader.ledger()
    check(int(time.time()) >= data["clock"], "CLOCK_ROLLBACK")
    return reader


def binding(reader):
    return digest(encode(reader.binding))


def site_pin(record):
    return encode({key: record[key] for key in ("binding", "state", "site")})


def verify_pin(root, record):
    check(protected(root / "service-site.json") == site_pin(record), "SITE_MISMATCH")


def candidate(units, old, args, version):
    reader = validate_reader(units.root)
    certificate_status(reader)
    previous = old or {}
    state = args.state_dir or Path(previous.get("state", BASE / "default"))
    interval = args.interval if args.interval is not None else previous.get("interval", 60)
    check(30 <= interval <= 90, "INVALID_INTERVAL")
    check(not state.expanduser().is_symlink(), "INVALID_STATE_DIRECTORY")
    state = public.safe_directory(state)
    target = reader.snapshot
    check(target.is_absolute() and target.resolve() == target and not target.is_relative_to(units.root)
          and not target.is_relative_to(state) and not units.root.is_relative_to(state)
          and not state.is_relative_to(units.root) and not target.is_relative_to(public.KIT)
          and not units.root.is_relative_to(public.KIT), "INVALID_SNAPSHOT_PATH")
    if target.parent.exists():
        parent = target.parent.stat()
        check(parent.st_uid == os.geteuid() and not parent.st_mode & 0o022, "UNSAFE_SNAPSHOT_DIRECTORY")
    site = identity(state)
    if os.path.lexists(target):
        try:
            sample = model.read_snapshot(target)
            if sample["site"]:
                check(all(sample["site"][k] == site[k] for k in ("network", "chain_id")), "SITE_MISMATCH")
        except FAILURES:
            raise Refused("INVALID_SNAPSHOT") from None
    data = dict(schema=SCHEMA, directory=str(units.root), unit_dir=str(units.directory), state=str(state),
                kit=str(public.KIT), python=sys.executable, tool=version, site=site, binding=binding(reader),
                snapshot=str(target), interval=interval)
    if old:
        check(site_pin(old) == site_pin(data), "SITE_MISMATCH")
    if old or os.path.lexists(units.pin):
        verify_pin(units.root, data)
    data["revision"] = digest(encode(data))
    files = systemd.render(data)
    data["hashes"] = {name: digest(body) for name, body in files.items()}
    return data, files


def validate_record(record):
    check(record, "NOT_INSTALLED")
    fields = {k: v for k, v in record.items() if k not in ("revision", "hashes")}
    check(record["schema"] == SCHEMA and record["revision"] == digest(encode(fields))
          and type(record["interval"]) is int and 30 <= record["interval"] <= 90, "INSTALLATION_MISMATCH")


def validate_input(reader, record, *, read_site=True):
    verify_pin(reader.root, record)
    check(binding(reader) == record["binding"] and str(reader.snapshot) == record["snapshot"], "INVALID_BINDING")
    if read_site:
        check(identity(Path(record["state"])) == record["site"], "SITE_MISMATCH")


def notify_ready():
    """Only report readiness from the main process, after the write or listen has succeeded."""
    address = os.environ["NOTIFY_SOCKET"]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"READY=1", "\0" + address[1:] if address.startswith("@") else address)


def sample_proof(record, doc):
    return encode({"revision": record["revision"], "digest": digest(encode(doc))})


def check_sample(root, record, doc):
    # A still-fresh file left by a previous collector must not be exposed under a different grant.
    verify_pin(root, record)
    check(doc["deployment"] == "prepared" and all(doc["site"][k] == record["site"][k] for k in ("network", "chain_id"))
          and protected(root / "collected.json") == sample_proof(record, doc),
          "SNAPSHOT_UNAVAILABLE", 503)


def run(units, args, version):
    check(os.environ.get("NOTIFY_SOCKET"), "SYSTEMD_REQUIRED")
    record = units.read()
    validate_record(record)
    check(record["revision"] == args.revision and record["tool"] == version
          and record["kit"] == str(public.KIT), "INSTALLATION_MISMATCH")
    reader = validate_reader(units.root)
    validate_input(reader, record, read_site=args.role == "collector")
    if args.role == "reader":
        certificate_status(reader)
        reader.validate_sample = lambda doc: check_sample(units.root, record, doc)
        with Listener(reader) as listener:
            notify_ready()
            print("Private paired snapshot reader listening.", flush=True)
            listener.serve_forever()
        return
    with collector.snapshot_writer(reader.snapshot):
        first = True
        while True:
            # Fail before probing if the directory or identity was replaced after startup.
            verify_pin(units.root, record)
            doc = collector.collect(Path(record["state"]), version, expected_site=record["site"])
            check(doc["deployment"] == "prepared", "SITE_MISMATCH")
            # Access already holds this lock. Publish the proof and sample together for mTLS clients.
            with open_lock(units.root / "grants.lock"):
                verify_pin(units.root, record)
                model.write_snapshot(reader.snapshot, doc)
                save(units.root / "collected.json", sample_proof(record, doc))
            print("Server snapshot updated:", model.report(doc, "paired")["health"], flush=True)
            if first:
                notify_ready()
                first = False
            time.sleep(record["interval"])


def snapshot_status(root, record):
    try:
        doc = model.read_snapshot(Path(record["snapshot"]))
        check_sample(root, record, doc)
        age = time.time() - doc["captured_at"]
        return dict(state="fresh" if 0 <= age <= model.TTL else "stale", age_seconds=int(age),
                    health=model.report(doc, "paired")["health"], captured_at=doc["captured_at"])
    except FileNotFoundError:
        return {"state": "missing"}
    except (Refused, *FAILURES):
        return {"state": "invalid"}


def status(result, units, record, rows):
    result.update(linger=systemd.linger(), units=rows, installed=bool(record))
    if not record:
        result.update(status="not_installed", ready=False, persistent=False, startup_enabled=False)
        return
    enabled = all(row["startup"] == "enabled" for row in rows.values())
    running = all(row["active"] == "active" and row["sub"] == "running" and row["pid"] > 0 for row in rows.values())
    snapshot = snapshot_status(units.root, record)
    try:
        reader = validate_reader(units.root)
        validate_input(reader, record, read_site=False)
        result["identity"] = certificate_status(reader)
    except (Refused, *FAILURES) as error:
        reason = error.code if isinstance(error, Refused) else "INVALID_BINDING"
        result["identity"] = {"state": "invalid", "error": reason}
    ready = running and snapshot["state"] == "fresh" and result["identity"]["state"] != "invalid"
    result.update(snapshot=snapshot, ready=ready, persistent=enabled and result["linger"] == "yes",
                  startup_enabled=enabled, installed_tool=record["tool"], interval=record["interval"],
                  deployment_id=record["site"]["project"],
                  update_available=record["kit"] != str(public.KIT) or record["tool"] != result["tool"],
                  status="ready" if ready else "stopped" if all(r["active"] == "inactive" for r in rows.values())
                  else "degraded")


def idle(rows):
    return all(row["active"] in ("inactive", "failed") and row["startup"] == "disabled" for row in rows.values())


def review(units, old, rows, args, version, result):
    install = args.operation == "install"
    new = candidate(units, old, args, version) if install else None
    if old == (new[0] if new else None):
        result["status"] = "unchanged" if old else "not_installed"
        return
    target = new[0] if new else old
    plan = digest(encode([args.operation, old, target]))[:24]
    result.update(status="planned", plan_id=plan, change="update" if old and new else args.operation,
                  disable_required=bool(old) and not idle(rows), deployment_id=target["site"]["project"],
                  network=target["site"]["network"], chain_id=target["site"]["chain_id"],
                  genesis=target["site"]["genesis"], target_kit=target["kit"],
                  interval=target["interval"], target_tool=target["tool"], state_dir=target["state"],
                  snapshot=target["snapshot"], preserves_grants=True)
    if old:
        result["current"] = {k: old[k] for k in ("tool", "kit", "interval")}
    if args.apply is None:
        return
    check(args.apply == plan, "REVIEW_REQUIRED")
    check(not result["disable_required"], "STOP_REQUIRED")
    pin = site_pin(target) if new and not old and not os.path.lexists(units.pin) else None
    units.replace(old, new, pin)
    result["status"] = "installed" if new else "uninstalled"


def operate(units, record, rows, args, result):
    action = args.operation
    if action == "status":
        status(result, units, record, rows)
        return
    validate_record(record)
    names = list(units.names.values())
    if action in ("stop", "disable"):
        systemd.control("stop", *names)
        enabled = [row["name"] for row in rows.values() if row["startup"] == "enabled"]
        if action == "disable" and enabled:
            systemd.control("disable", *enabled)
        after = units.inspect(record)
        status(result, units, record, after)
        check(result["status"] == "stopped" and (action == "stop" or idle(after)), "STOP_FAILED")
        return
    reader = validate_reader(units.root)
    validate_input(reader, record)
    certificate_status(reader)
    if action == "enable":
        systemd.require_linger(args.enable_linger)
    # Roll back only the units and startup links newly activated by this operation.
    stop = [row["name"] for row in rows.values() if row["active"] in ("inactive", "failed")]
    disable = []
    try:
        systemd.control("restart" if action == "restart" else "start", *names)
        status(result, units, record, units.inspect(record))
        check(result["ready"], "SERVICE_NOT_READY")
        if action == "enable":
            disable = [row["name"] for row in rows.values() if row["startup"] != "enabled"]
            if disable:
                systemd.control("enable", *disable)
            status(result, units, record, units.inspect(record))
            check(result["persistent"] and result["ready"], "SERVICE_NOT_READY")
    except (Refused, *FAILURES, KeyboardInterrupt):
        try:
            if disable:
                systemd.control("disable", *disable)
        finally:
            if stop:
                systemd.control("stop", *stop)
        status(result, units, record, units.inspect(record))
        raise


@contextmanager
def management_lock(units):
    """Use the existing private directory inode so a preview need not create any files."""
    fd = os.open(units.root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("SERVICE_BUSY") from None
        yield
    finally:
        os.close(fd)


def execute(root, args, version):
    result = dict(schema_version=SCHEMA, action=args.operation, tool=version, status="blocked")
    try:
        check(root.is_dir() and root.resolve() == root, "INVALID_PAIR_DIRECTORY")
        private_dir(root)
        units = systemd.Units(root)
        if args.operation == "run":
            run(units, args, version)
            return 0
        result["unit_names"] = units.names
        with management_lock(units):
            record = units.read()
            if record:
                validate_record(record)
            rows = units.inspect(record)
            if args.operation in ("install", "uninstall"):
                review(units, record, rows, args, version, result)
            else:
                operate(units, record, rows, args, result)
        code = 0
    except (Refused, *FAILURES, KeyboardInterrupt) as exc:
        error = exc.code if isinstance(exc, Refused) else "SERVICE_OPERATION_FAILED"
        result.update(status="failed", error=error)
        if error in HINTS:
            result["hint"] = HINTS[error]
        code = 1
    print(json.dumps(result, indent=2))
    return code
