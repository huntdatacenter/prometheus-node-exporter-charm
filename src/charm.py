#!/usr/bin/env python3
"""Subordinate charm deploying Prometheus node_exporter."""

import json
import logging
import socket
import subprocess
import uuid
from pathlib import Path
from typing import Tuple

import ops

import node_exporter
from node_exporter import OPTIONAL_COLLECTORS, NodeExporter

logger = logging.getLogger(__name__)

RESOURCE = "node-exporter"
TARGET = "prometheus-target"  # interface: http
SCRAPE = "scrape"  # interface: prometheus
MANUAL_JOB = "prometheus-manual-job"  # interface: prometheus-manual


class PrometheusNodeExporterCharm(ops.CharmBase):
    """Install node_exporter as a systemd service and advertise it to Prometheus."""

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        self.workload = NodeExporter()
        observe = framework.observe
        for event in (self.on.install, self.on.upgrade_charm, self.on.config_changed, self.on.start):
            observe(event, self._reconcile)
        for endpoint in (TARGET, SCRAPE, MANUAL_JOB):
            observe(self.on[endpoint].relation_joined, self._reconcile)
            observe(self.on[endpoint].relation_changed, self._reconcile)
        observe(self.on.stop, self._on_stop)

    # --- event handlers -------------------------------------------------

    def _reconcile(self, _event: ops.EventBase) -> None:
        port = int(self.config["port"])
        if not 0 < port < 65536:
            self.unit.status = ops.BlockedStatus("invalid port: {}".format(port))
            return
        try:
            args = node_exporter.build_args(
                listen=node_exporter.listen_address(self._listen_host(), port),
                collectors=[c for key, c in OPTIONAL_COLLECTORS.items() if self.config[key]],
                debug=bool(self.config["debug"]),
                custom_flags=str(self.config["custom-flags"]),
            )
        except ValueError as e:
            self.unit.status = ops.BlockedStatus("invalid custom-flags: {}".format(e))
            return

        self.workload.ensure_user()
        self.workload.ensure_dirs()
        source, from_resource = self._binary_source()
        if from_resource and not self.workload.version(source):
            self.unit.status = ops.BlockedStatus(
                "{} resource is not a node_exporter binary for this machine; "
                "attach an empty file to use the embedded {}".format(RESOURCE, node_exporter.VERSION))
            return
        # Validate before installing anything, so the binary and unit on disk
        # always agree with each other.
        error = self.workload.check_args(source, args)
        if error:
            self.unit.status = ops.BlockedStatus("node_exporter rejected flags: {}".format(error))
            return
        binary_changed = self.workload.install_binary(source)
        unit_changed = self.workload.write_unit(node_exporter.render_unit(args))
        self.workload.start(restart=binary_changed or unit_changed)

        self.unit.set_ports(port)
        version = self.workload.version()
        if version:
            self.unit.set_workload_version(version)
        self._publish(port)

        message = "Running on port {}".format(port)
        if from_resource:
            message += " (binary from {} resource)".format(RESOURCE)
        self.unit.status = ops.ActiveStatus(message)

    def _on_stop(self, _event: ops.StopEvent) -> None:
        self.unit.status = ops.MaintenanceStatus("removing node_exporter")
        self.workload.remove()

    # --- helpers ----------------------------------------------------------

    def _binary_source(self) -> Tuple[Path, bool]:
        """Return the binary to install and whether it came from the resource.

        A non-empty ``node-exporter`` resource overrides the binary embedded
        in the charm; attach an empty file to use the embedded one.
        """
        try:
            path = self.model.resources.fetch(RESOURCE)
            if path.stat().st_size > 0:
                return path, True
        except (ops.ModelError, NameError, OSError) as e:
            logger.debug("No usable %s resource: %s", RESOURCE, e)
        return self.charm_dir / "bin" / "node_exporter", False

    def _private_address(self) -> str:
        binding = self.model.get_binding("juju-info")
        return str(binding.network.bind_address) if binding else socket.gethostbyname(socket.gethostname())

    def _public_address(self) -> str:
        try:
            out = subprocess.run(
                ["unit-get", "public-address"], capture_output=True, text=True, check=True
            )
            if out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.CalledProcessError) as e:
            logger.debug("unit-get public-address failed: %s", e)
        return self._private_address()

    def _listen_host(self) -> str:
        host = str(self.config["host"]).strip()
        if host == "private":
            return self._private_address()
        if host == "public":
            return self._public_address()
        if host.lower() == "none":
            return ""
        return host

    def _target_address(self) -> str:
        """Address Prometheus should scrape."""
        host = self._listen_host()
        if host in ("", "0.0.0.0", "::", "[::]"):
            return self._private_address()
        return host

    def _ingress_address(self, relation: ops.Relation) -> str:
        binding = self.model.get_binding(relation)
        if binding and binding.network.ingress_address:
            return str(binding.network.ingress_address)
        return self._private_address()

    def _publish(self, port: int) -> None:
        target = self._target_address()
        for relation in self.model.relations[TARGET]:
            relation.data[self.unit].update({
                "hostname": self._ingress_address(relation),
                "private-address": target,
                "port": str(port),
            })
        for relation in self.model.relations[SCRAPE]:
            relation.data[self.unit].update({
                "hostname": self._ingress_address(relation),
                "port": str(port),
                "metrics_path": "/metrics",
                "labels": json.dumps({"host": self.unit.name.replace("/", "-")}),
            })
        for relation in self.model.relations[MANUAL_JOB]:
            self._register_manual_job(relation, "{}:{}".format(target, port))

    def _register_manual_job(self, relation: ops.Relation, target: str) -> None:
        """Publish a single job request in the charms.reactive request format."""
        data = relation.data[self.unit]
        existing = sorted(k for k in data if k.startswith("request_"))
        request_id = existing[0][len("request_"):] if existing else str(uuid.uuid4())
        for key in existing[1:]:
            del data[key]
        labels = {"fqdn": socket.getfqdn(), "hostname": socket.gethostname()}
        request = {
            "request_id": request_id,
            "job_name": str(self.config["job-name"]),
            "job_data": {"static_configs": [{"targets": [target], "labels": labels}]},
            "ca_cert": None,
            "client_cert": None,
            "client_key": None,
        }
        data["request_" + request_id] = json.dumps(request, sort_keys=True)


if __name__ == "__main__":  # pragma: nocover
    ops.main(PrometheusNodeExporterCharm)
