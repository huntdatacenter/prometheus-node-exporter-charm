import shlex

import pytest
import yaml

import node_exporter
from node_exporter import (
    DISKSTATS_DEVICE_EXCLUDE,
    build_args,
    listen_address,
    render_unit,
    systemd_quote
)


def test_listen_address():
    assert listen_address("0.0.0.0", 9100) == "0.0.0.0:9100"
    assert listen_address("", 9100) == ":9100"
    assert listen_address("fd00::1", 9100) == "[fd00::1]:9100"
    assert listen_address("[fd00::1]", 9100) == "[fd00::1]:9100"


def test_build_args_defaults():
    assert build_args(":9100", [], False, "") == [
        "--web.listen-address=:9100",
        "--collector.diskstats.device-exclude=" + DISKSTATS_DEVICE_EXCLUDE,
        "--collector.textfile.directory=/var/lib/prometheus/node-exporter",
        "--log.level=info",
    ]


def test_build_args_collectors_debug_and_custom_flags_last():
    args = build_args(":9100", ["systemd", "meminfo_numa"], True,
                      "--collector.systemd.unit-include='(ssh|cron)\\.service'")
    assert "--log.level=debug" in args
    assert args[-3:] == [
        "--collector.systemd",
        "--collector.meminfo_numa",
        "--collector.systemd.unit-include=(ssh|cron)\\.service",
    ]


@pytest.mark.parametrize("flag", [
    "--collector.diskstats.device-include=^sd",
    "--collector.diskstats.device-exclude=^loop",
    "--collector.diskstats.ignored-devices=^loop",
])
def test_custom_diskstats_filter_replaces_default(flag):
    args = build_args(":9100", [], False, flag)
    assert not any(a.startswith("--collector.diskstats.device-exclude=^(ram") for a in args)
    assert args[-1] == flag


def test_build_args_rejects_unbalanced_quotes():
    with pytest.raises(ValueError):
        build_args(":9100", [], False, "--foo='bar")


def test_systemd_quote_escapes_specials():
    assert systemd_quote(r'^a\d$%"') == r'"^a\\d$$%%\""'


def test_render_unit_execstart():
    unit = render_unit(["--web.listen-address=:9100", r"--x=^(a|b)\d+$"])
    assert "User=prometheus\n" in unit
    assert (
        'ExecStart=/usr/bin/prometheus-node-exporter \\\n'
        '    "--web.listen-address=:9100" \\\n'
        '    "--x=^(a|b)\\\\d+$$"\n'
    ) in unit


def test_optional_collectors_match_charm_config():
    with open("charmcraft.yaml") as f:
        options = yaml.safe_load(f)["config"]["options"]
    collector_options = {k for k in options if k.endswith("-collector")}
    assert collector_options == set(node_exporter.OPTIONAL_COLLECTORS)


def test_deprecated_collectors_are_marked():
    with open("charmcraft.yaml") as f:
        options = yaml.safe_load(f)["config"]["options"]
    for name in ("ntp", "runit", "supervisord"):
        assert options["{}-collector".format(name)]["description"].startswith("[DEPRECATED]")


def test_custom_flags_example_in_config_parses():
    with open("charmcraft.yaml") as f:
        description = yaml.safe_load(f)["config"]["options"]["custom-flags"]["description"]
    example = description.split('e.g. "', 1)[1].split('"', 1)[0]
    assert shlex.split(example) == [r"--collector.systemd.unit-include=(ssh|cron)\.service"]
