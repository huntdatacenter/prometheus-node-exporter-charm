"""Workload management for Prometheus node_exporter.

Pure helpers (flag building, systemd unit rendering) live at module level so
they can be unit tested without touching the host. ``NodeExporter`` wraps the
host side effects (users, files, systemctl).
"""

import grp
import hashlib
import logging
import os
import pwd
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# node_exporter version embedded in the charm at pack time (see charmcraft.yaml).
VERSION = "1.13.1"

SERVICE = "prometheus-node-exporter"
USER = "prometheus"
HOME_DIR = Path("/var/lib/prometheus")
TEXTFILE_DIR = HOME_DIR / "node-exporter"
BIN_PATH = Path("/usr/bin/prometheus-node-exporter")
UNIT_PATH = Path("/etc/systemd/system/prometheus-node-exporter.service")
# Written by the reactive versions of this charm; no longer used.
LEGACY_DEFAULTS_PATH = Path("/etc/default/prometheus-node-exporter")

DISKSTATS_DEVICE_EXCLUDE = r"^(ram|loop|fd|nvme\d+n\d+p)\d+$"

# Charm config option -> node_exporter collector, for every collector that is
# disabled by default in node_exporter 1.13.1.
OPTIONAL_COLLECTORS: Dict[str, str] = {
    "buddyinfo-collector": "buddyinfo",
    "cgroups-collector": "cgroups",
    "cpu-vulnerabilities-collector": "cpu_vulnerabilities",
    "drbd-collector": "drbd",
    "drm-collector": "drm",
    "ethtool-collector": "ethtool",
    "interrupts-collector": "interrupts",
    "ksmd-collector": "ksmd",
    "lnstat-collector": "lnstat",
    "logind-collector": "logind",
    "meminfo-numa-collector": "meminfo_numa",
    "mountstats-collector": "mountstats",
    "network-route-collector": "network_route",
    "ntp-collector": "ntp",
    "nvmesubsystem-collector": "nvmesubsystem",
    "pcidevice-collector": "pcidevice",
    "perf-collector": "perf",
    "processes-collector": "processes",
    "qdisc-collector": "qdisc",
    "resctrl-collector": "resctrl",
    "runit-collector": "runit",
    "slabinfo-collector": "slabinfo",
    "softirqs-collector": "softirqs",
    "supervisord-collector": "supervisord",
    "swap-collector": "swap",
    "sysctl-collector": "sysctl",
    "systemd-collector": "systemd",
    "tainted-collector": "tainted",
    "tcpstat-collector": "tcpstat",
    "wifi-collector": "wifi",
    "xfrm-collector": "xfrm",
    "zoneinfo-collector": "zoneinfo",
}


def listen_address(host: str, port: int) -> str:
    """Format a ``--web.listen-address`` value, bracketing IPv6 literals."""
    if ":" in host and not host.startswith("["):
        host = "[{}]".format(host)
    return "{}:{}".format(host, port)


def build_args(
    listen: str, collectors: List[str], debug: bool, custom_flags: str
) -> List[str]:
    """Build the node_exporter command line arguments.

    ``custom_flags`` is parsed with shell-like quoting and appended last, so it
    overrides the charm defaults (node_exporter keeps the last value of a
    repeated flag). Raises ``ValueError`` if ``custom_flags`` cannot be parsed.
    """
    custom = shlex.split(custom_flags)
    args = ["--web.listen-address={}".format(listen)]
    # device-exclude is mutually exclusive with device-include, and with the
    # deprecated ignored-devices alias; let custom flags take over entirely.
    if not any(
        a.startswith(("--collector.diskstats.device-", "--collector.diskstats.ignored-devices"))
        for a in custom
    ):
        args.append("--collector.diskstats.device-exclude={}".format(DISKSTATS_DEVICE_EXCLUDE))
    args.append("--collector.textfile.directory={}".format(TEXTFILE_DIR))
    args.append("--log.level={}".format("debug" if debug else "info"))
    args.extend("--collector.{}".format(c) for c in collectors)
    args.extend(custom)
    return args


def systemd_quote(arg: str) -> str:
    """Quote one argument for an ExecStart= line."""
    escaped = (
        arg.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("%", "%%")
        .replace("$", "$$")
    )
    return '"{}"'.format(escaped)


def render_unit(args: List[str]) -> str:
    """Render the systemd service unit for node_exporter."""
    exec_start = " \\\n    ".join([str(BIN_PATH)] + [systemd_quote(a) for a in args])
    return """\
# Managed by the prometheus-node-exporter charm; local changes will be lost.
[Unit]
Description=Prometheus exporter for machine metrics
Documentation=https://github.com/prometheus/node_exporter

[Service]
Restart=always
RestartSec=5
User={user}
ExecStart={exec_start}
ExecReload=/bin/kill -HUP $MAINPID
TimeoutStopSec=20s
SendSIGKILL=no

[Install]
WantedBy=multi-user.target
""".format(user=USER, exec_start=exec_start)


def _sha256(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_if_changed(path: Path, content: bytes, mode: int) -> bool:
    if path.exists() and path.read_bytes() == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".{}.".format(path.name))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        os.chmod(tmp, mode)
        # Atomic rename also avoids "text file busy" when replacing the binary.
        os.replace(tmp, str(path))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return True


def _systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", *args], check=check, capture_output=True, text=True)


class NodeExporter:
    """Host-side operations for the node_exporter service."""

    def ensure_user(self) -> None:
        try:
            grp.getgrnam(USER)
        except KeyError:
            subprocess.run(["groupadd", "--system", USER], check=True)
        try:
            pwd.getpwnam(USER)
        except KeyError:
            subprocess.run(
                [
                    "useradd", "--system", "--gid", USER,
                    "--home-dir", str(HOME_DIR), "--no-create-home",
                    "--shell", "/bin/false", USER,
                ],
                check=True,
            )

    def ensure_dirs(self) -> None:
        uid = pwd.getpwnam(USER).pw_uid
        gid = grp.getgrnam(USER).gr_gid
        for d in (HOME_DIR, TEXTFILE_DIR):
            if not d.exists():
                d.mkdir(mode=0o755)
                os.chown(str(d), uid, gid)

    def install_binary(self, source: Path) -> bool:
        """Install ``source`` as the node_exporter binary. Returns True if changed."""
        if _sha256(source) == _sha256(BIN_PATH):
            return False
        logger.info("Installing node_exporter binary from %s", source)
        return _write_if_changed(BIN_PATH, source.read_bytes(), 0o755)

    def version(self, path: Path = BIN_PATH) -> Optional[str]:
        """Version reported by the node_exporter binary at ``path``, None if it can't run."""
        try:
            if not os.access(str(path), os.X_OK):
                os.chmod(str(path), 0o755)
            out = subprocess.run(
                [str(path), "--version"], capture_output=True, text=True, check=True
            )
        except (OSError, subprocess.CalledProcessError) as e:
            logger.warning("Cannot run %s --version: %s", path, e)
            return None
        match = re.search(r"node_exporter, version (\S+)", out.stdout + out.stderr)
        return match.group(1) if match else None

    def check_args(self, binary: Path, args: List[str]) -> Optional[str]:
        """Return the error message if ``binary`` rejects ``args``, else None."""
        try:
            proc = subprocess.run(
                [str(binary), *args, "--version"], capture_output=True, text=True
            )
        except OSError as e:
            return str(e)
        if proc.returncode == 0:
            return None
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        return lines[0] if lines else "exit code {}".format(proc.returncode)

    def write_unit(self, content: str) -> bool:
        """Write the systemd unit. Returns True if it changed."""
        changed = _write_if_changed(UNIT_PATH, content.encode(), 0o644)
        if LEGACY_DEFAULTS_PATH.exists():
            LEGACY_DEFAULTS_PATH.unlink()
        if changed:
            _systemctl("daemon-reload")
        return changed

    def is_active(self) -> bool:
        return _systemctl("is-active", "--quiet", SERVICE, check=False).returncode == 0

    def start(self, restart: bool) -> None:
        _systemctl("enable", SERVICE)
        if restart or not self.is_active():
            _systemctl("restart", SERVICE)

    def remove(self) -> None:
        _systemctl("disable", "--now", SERVICE, check=False)
        for path in (UNIT_PATH, BIN_PATH, LEGACY_DEFAULTS_PATH):
            if path.exists():
                path.unlink()
        _systemctl("daemon-reload", check=False)
