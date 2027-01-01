"""Stateful systemd user manager stand-in. Never submit jobs to the machine running tests."""
from pathlib import Path
from subprocess import CompletedProcess


class Manager:
    def __init__(self, directory):
        self.directory = directory
        self.linger = "no"
        self.running = set()
        self.enabled = set()
        self.calls = []
        self.fail = None
        self.overrides = {}
        self.start = lambda: None

    def __call__(self, *cmd, timeout=0):
        self.calls.append(cmd)
        if cmd[0] == "loginctl":
            if cmd[1] == "show-user":
                return CompletedProcess(cmd, 0, self.linger)
            assert cmd[1:3] == ("--no-ask-password", "enable-linger")
            if self.fail == "linger":
                return CompletedProcess(cmd, 1, "")
            self.linger = "yes"
            return CompletedProcess(cmd, 0, "")
        assert cmd[:3] == ("systemctl", "--user", "--no-pager")
        if cmd[3] == "show":
            name = cmd[-1]
            path = self.directory / name
            up = name in self.running
            enabled = name in self.enabled
            fields = dict(LoadState="loaded" if path.exists() else "not-found",
                          ActiveState="active" if up else "inactive", SubState="running" if up else "dead",
                          UnitFileState=("enabled" if enabled else "disabled") if path.exists() else "",
                          FragmentPath=str(path) if path.exists() else "", Result="success", MainPID="345" if up else "0",
                          NRestarts="0", DropInPaths="", NeedDaemonReload="no")
            fields.update(self.overrides.get(name, {}))
            return CompletedProcess(cmd, 0, "\n".join(k + "=" + v for k, v in fields.items()))
        assert cmd[3] == "--no-ask-password"
        op, *units = cmd[4:]
        assert all(Path(n).name == n and n.startswith("usdb-explorer-pair-") for n in units)
        if self.fail == op:
            self.fail = None
            if op == "enable":
                self.enabled.add(units[0])
            if op in ("start", "restart"):
                self.running.add(units[0])
            return CompletedProcess(cmd, 1, "NEVER_LOG")
        if op in ("start", "restart"):
            self.running.update(units)
            self.start()
        elif op == "stop":
            self.running.difference_update(units)
        elif op == "enable":
            self.enabled.update(units)
        elif op == "disable":
            self.enabled.difference_update(units)
        else:
            assert op == "daemon-reload" and not units
        return CompletedProcess(cmd, 0, "")
