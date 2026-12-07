import json
from unittest import mock

import pytest
from ops import testing

from charm import PrometheusNodeExporterCharm


@pytest.fixture
def workload():
    with mock.patch("charm.NodeExporter", autospec=True) as cls:
        instance = cls.return_value
        instance.install_binary.return_value = True
        instance.check_args.return_value = None
        instance.write_unit.return_value = True
        instance.version.return_value = "1.13.1"
        yield instance


@pytest.fixture
def ctx():
    return testing.Context(PrometheusNodeExporterCharm)


def _rendered_unit(workload):
    return workload.write_unit.call_args.args[0]


def test_install_starts_service_and_opens_port(ctx, workload):
    out = ctx.run(ctx.on.install(), testing.State())

    workload.ensure_user.assert_called_once()
    workload.ensure_dirs.assert_called_once()
    workload.start.assert_called_once_with(restart=True)
    assert out.unit_status == testing.ActiveStatus("Running on port 9100")
    assert out.opened_ports == {testing.TCPPort(9100)}
    assert out.workload_version == "1.13.1"
    source = workload.install_binary.call_args.args[0]
    assert source.parts[-2:] == ("bin", "node_exporter")


def test_config_enables_collectors_and_custom_flags(ctx, workload):
    config = {"systemd-collector": True, "zoneinfo-collector": True, "debug": True,
              "custom-flags": "--collector.cpu.info"}
    ctx.run(ctx.on.config_changed(), testing.State(config=config))

    binary, args = workload.check_args.call_args.args
    assert binary.parts[-2:] == ("bin", "node_exporter")
    assert "--collector.systemd" in args
    assert "--collector.zoneinfo" in args
    assert "--log.level=debug" in args
    assert args[-1] == "--collector.cpu.info"
    assert '"--collector.zoneinfo"' in _rendered_unit(workload)


def test_port_change_reopens_port(ctx, workload):
    state = testing.State(config={"port": 9200}, opened_ports={testing.TCPPort(9100)})
    out = ctx.run(ctx.on.config_changed(), state)
    assert out.opened_ports == {testing.TCPPort(9200)}
    assert '"--web.listen-address=0.0.0.0:9200"' in _rendered_unit(workload)


def test_invalid_custom_flags_blocks_without_touching_service(ctx, workload):
    out = ctx.run(ctx.on.config_changed(), testing.State(config={"custom-flags": "--a='b"}))
    assert out.unit_status.name == "blocked"
    workload.write_unit.assert_not_called()
    workload.start.assert_not_called()


def test_rejected_flags_block(ctx, workload):
    workload.check_args.return_value = "unknown long flag '--nope'"
    out = ctx.run(ctx.on.config_changed(), testing.State(config={"custom-flags": "--nope"}))
    assert out.unit_status == testing.BlockedStatus(
        "node_exporter rejected flags: unknown long flag '--nope'")
    workload.install_binary.assert_not_called()
    workload.write_unit.assert_not_called()


def test_invalid_port_blocks(ctx, workload):
    out = ctx.run(ctx.on.config_changed(), testing.State(config={"port": 70000}))
    assert out.unit_status == testing.BlockedStatus("invalid port: 70000")


def test_non_empty_resource_overrides_embedded_binary(ctx, workload, tmp_path):
    binary = tmp_path / "node_exporter"
    binary.write_bytes(b"\x7fELF")
    state = testing.State(resources={testing.Resource(name="node-exporter", path=binary)})
    out = ctx.run(ctx.on.upgrade_charm(), state)
    assert workload.install_binary.call_args.args[0] == binary
    assert workload.check_args.call_args.args[0] == binary
    assert out.unit_status == testing.ActiveStatus(
        "Running on port 9100 (binary from node-exporter resource)")


def test_unrunnable_resource_blocks_without_installing(ctx, workload, tmp_path):
    binary = tmp_path / "node_exporter"
    binary.write_bytes(b"not an executable for this arch")
    workload.version.return_value = None
    state = testing.State(resources={testing.Resource(name="node-exporter", path=binary)})
    out = ctx.run(ctx.on.upgrade_charm(), state)
    assert out.unit_status.name == "blocked"
    assert "attach an empty file to use the embedded 1.13.1" in out.unit_status.message
    workload.install_binary.assert_not_called()
    workload.start.assert_not_called()


def test_empty_resource_uses_embedded_binary(ctx, workload, tmp_path):
    empty = tmp_path / "node_exporter"
    empty.write_bytes(b"")
    state = testing.State(resources={testing.Resource(name="node-exporter", path=empty)})
    ctx.run(ctx.on.upgrade_charm(), state)
    assert workload.install_binary.call_args.args[0].parts[-2:] == ("bin", "node_exporter")


def test_scrape_relation_data(ctx, workload):
    rel = testing.Relation("scrape")
    out = ctx.run(ctx.on.relation_joined(rel), testing.State(relations={rel}))
    data = out.get_relation(rel.id).local_unit_data
    assert data["hostname"] == "192.0.2.0"
    assert data["port"] == "9100"
    assert data["metrics_path"] == "/metrics"
    assert json.loads(data["labels"]) == {"host": "prometheus-node-exporter-0"}


def test_http_target_relation_data(ctx, workload):
    rel = testing.Relation("prometheus-target")
    out = ctx.run(ctx.on.relation_joined(rel), testing.State(relations={rel}, config={"port": 9101}))
    data = out.get_relation(rel.id).local_unit_data
    assert data["hostname"] == "192.0.2.0"
    assert data["private-address"] == "192.0.2.0"
    assert data["port"] == "9101"


def test_http_target_uses_explicit_host(ctx, workload):
    rel = testing.Relation("prometheus-target")
    state = testing.State(relations={rel}, config={"host": "10.1.2.3"})
    out = ctx.run(ctx.on.relation_changed(rel), state)
    assert out.get_relation(rel.id).local_unit_data["private-address"] == "10.1.2.3"
    assert '"--web.listen-address=10.1.2.3:9100"' in _rendered_unit(workload)


def test_manual_job_request_format(ctx, workload):
    rel = testing.Relation("prometheus-manual-job")
    out = ctx.run(ctx.on.relation_joined(rel), testing.State(relations={rel}, config={"job-name": "nodes"}))
    data = out.get_relation(rel.id).local_unit_data
    keys = [k for k in data if k.startswith("request_")]
    assert len(keys) == 1
    request = json.loads(data[keys[0]])
    assert keys[0] == "request_" + request["request_id"]
    assert request["job_name"] == "nodes"
    assert request["ca_cert"] is None and request["client_cert"] is None and request["client_key"] is None
    static = request["job_data"]["static_configs"][0]
    assert static["targets"] == ["192.0.2.0:9100"]
    assert set(static["labels"]) == {"fqdn", "hostname"}


def test_manual_job_keeps_existing_request_id(ctx, workload):
    old = json.dumps({"request_id": "abc", "job_name": "old"})
    rel = testing.Relation("prometheus-manual-job", local_unit_data={"request_abc": old, "request_zzz": old})
    out = ctx.run(ctx.on.config_changed(), testing.State(relations={rel}, config={"job-name": "new"}))
    data = out.get_relation(rel.id).local_unit_data
    assert [k for k in data if k.startswith("request_")] == ["request_abc"]
    assert json.loads(data["request_abc"])["job_name"] == "new"


def test_stop_removes_service(ctx, workload):
    ctx.run(ctx.on.stop(), testing.State())
    workload.remove.assert_called_once()
