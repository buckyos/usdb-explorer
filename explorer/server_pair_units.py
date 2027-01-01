"""Generate and operate only the two user units owned by one pairing directory."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess

from server_link import Refused, check, digest, encode, parse, protected, save

ROLES = ("collector", "reader")
PROPERTIES = ("LoadState", "ActiveState", "SubState", "UnitFileState", "FragmentPath", "DropInPaths",
              "NeedDaemonReload", "Result", "NRestarts", "MainPID")


def unit_directory():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    check(base.is_absolute(), "INVALID_CONFIG_HOME")
    return base / "systemd/user"


def names(root):
    key = digest(os.fsencode(root))[:20]
    return {role: f"usdb-explorer-pair-{key}-{role}.service" for role in ROLES}


def quote(value):
    """Quote one literal systemd argument. ExecStart's ':' prefix disables environment expansion."""
    value = str(value)
    check(value.isprintable(), "INVALID_PATH")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def render(config):
    root = Path(config["directory"])
    binary = Path(config["kit"]) / "usdb-explorer"
    units = names(root)
    result = {}
    for role, name in units.items():
        order = ("After=" + units["collector"] + "\n") if role == "reader" else ""
        args = (config["python"], "-B", binary, "server", "pair", "--dir", root, "service",
                "run", role, "--revision", config["revision"])
        result[name] = (f"""# Managed by usdb-explorer server pair service
[Unit]
Description=USDB Explorer paired snapshot {role}
{order}StartLimitIntervalSec=0

[Service]
Type=notify
NotifyAccess=main
ExecStart=:{' '.join(map(quote, args))}
Restart=always
RestartSec=15s
TimeoutStartSec=120s
TimeoutStopSec=20s
UMask=0077
NoNewPrivileges=yes
StandardInput=null

[Install]
WantedBy=default.target
""").encode()
    return result


def command(*args, timeout=30):
    """Never include raw systemctl responses, environment variables or journal text in reports."""
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "LC_ALL": "C", "SYSTEMD_COLORS": "0"})


def linger():
    try:
        reply = command("loginctl", "show-user", str(os.geteuid()), "--property=Linger", "--value")
        if not reply.returncode and reply.stdout.strip() in ("yes", "no"):
            return reply.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def require_linger(opt_in):
    if linger() == "yes":
        return
    check(opt_in, "LINGER_REQUIRED")
    try:
        result = command("loginctl", "--no-ask-password", "enable-linger", str(os.geteuid()))
    except (OSError, subprocess.SubprocessError):
        raise Refused("LINGER_NOT_ENABLED") from None
    check(result.returncode == 0 and linger() == "yes", "LINGER_NOT_ENABLED")


def control(action, *units):
    """Call a user manager directly and bound the wait for the initial collection."""
    try:
        reply = command("systemctl", "--user", "--no-pager", "--no-ask-password", action, *units,
                        timeout=270 if action in ("start", "restart") else 55)
    except (OSError, subprocess.SubprocessError):
        raise Refused("USER_MANAGER_UNAVAILABLE") from None
    check(reply.returncode == 0, "SYSTEMD_" + action.upper().replace("-", "_") + "_FAILED")


def observe(name, directory):
    """Read the manager's effective fragment, including shadowing and overrides."""
    try:
        reply = command("systemctl", "--user", "--no-pager", "show", "--property=" + ",".join(PROPERTIES), name)
    except (OSError, subprocess.SubprocessError):
        raise Refused("USER_MANAGER_UNAVAILABLE") from None
    fields = dict(line.split("=", 1) for line in reply.stdout.splitlines() if "=" in line)
    load = fields.get("LoadState")
    check(load and (not reply.returncode or load == "not-found"), "USER_MANAGER_UNAVAILABLE")
    fragment = fields.get("FragmentPath", "")
    check(not fields.get("DropInPaths") and (
        (load == "loaded" and fragment == str(directory / name)) or (load == "not-found" and not fragment)
    ), "UNIT_CONFLICT")
    check(fields.get("NeedDaemonReload") != "yes", "RELOAD_REQUIRED")

    def label(key):
        value = fields.get(key, "")
        return value if re.fullmatch("[a-z0-9-]{1,64}", value) else "unknown"

    return dict(name=name, load=load, active=label("ActiveState"), sub=label("SubState"),
                startup=label("UnitFileState"), result=label("Result"),
                restarts=int(fields.get("NRestarts") or 0), pid=int(fields.get("MainPID") or 0))


def check_folder(directory):
    check(directory.resolve() == directory, "UNSAFE_UNIT_DIRECTORY")
    for path in (directory.parent.parent, directory.parent, directory):
        if path.exists():
            st = path.lstat()
            check(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o022,
                  "UNSAFE_UNIT_DIRECTORY")


class Units:
    """Bind unit ownership to private metadata and exact generated contents, never a name prefix."""

    def __init__(self, root):
        self.root = root
        self.directory = unit_directory()
        self.names = names(root)
        self.record = root / "service.json"
        self.pin = root / "service-site.json"
        check_folder(self.directory)

    def read(self):
        if not os.path.lexists(self.record):
            return None
        data = parse(protected(self.record))
        check(data["directory"] == str(self.root) and data["unit_dir"] == str(self.directory)
              and set(data["hashes"]) == set(self.names.values()), "INSTALLATION_MISMATCH")
        return data

    def inspect(self, record):
        result = {}
        for role, name in self.names.items():
            path = self.directory / name
            if record:
                check(os.path.lexists(path) and digest(protected(path)) == record["hashes"][name], "UNIT_DRIFT")
            else:
                check(not os.path.lexists(path), "UNIT_CONFLICT")
            row = observe(name, self.directory)
            if record:
                check(row["load"] == "loaded" and row["startup"] in ("disabled", "enabled"), "UNIT_CONFLICT")
            else:
                check(row["load"] == "not-found" and row["active"] == "inactive", "UNIT_CONFLICT")
            result[role] = row
        return result

    def replace(self, old, new, pin):
        """Only change disabled, stopped units. Restore the old files if loading the new units fails."""
        for folder in (self.directory.parent.parent, self.directory.parent, self.directory):
            folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        check_folder(self.directory)
        before = {}
        try:
            if pin is not None:
                # A binding survives uninstall, including the case where a new CLI is installed later.
                with self.pin.open("xb"):
                    pass
                before[self.pin] = None
                save(self.pin, pin)
            for name in self.names.values():
                path = self.directory / name
                if old:
                    value = protected(path)
                    check(digest(value) == old["hashes"][name], "UNIT_DRIFT")
                    before[path] = value
                else:
                    # Reserve unknown paths exclusively so a concurrent file cannot be replaced.
                    with path.open("xb"):
                        pass
                    before[path] = None
                if new:
                    save(path, new[1][name])
                else:
                    path.unlink()
            if new:
                save(self.record, encode(new[0]))
            else:
                self.record.unlink()
            control("daemon-reload")
            rows = self.inspect(new[0] if new else None)
            if new:
                # A dangling wants link could otherwise turn a new installation into boot-time activation.
                check(all(row["startup"] == "disabled" and row["active"] in ("inactive", "failed")
                          for row in rows.values()), "UNIT_CONFLICT")
        except (Refused, ValueError, OSError, KeyError, KeyboardInterrupt):
            for path, previous in before.items():
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    save(path, previous)
            if old:
                save(self.record, encode(old))
            else:
                self.record.unlink(missing_ok=True)
            control("daemon-reload")
            raise
