# prometheus-node-exporter

Subordinate charm (ops framework) deploying [Prometheus node_exporter](https://github.com/prometheus/node_exporter) **1.13.1**.

Supported bases: `ubuntu@22.04`, `ubuntu@24.04` and `ubuntu@26.04` (amd64 and arm64).


## Usage

This charm relates to the prometheus charm on the `scrape` interface, and provides a metrics endpoint for prometheus to scrape on port 9100 by default.

A simple workflow to describe the usage of this charm is as follows:

```bash
juju deploy prometheus2 prometheus

juju deploy ubuntu --base ubuntu@26.04

juju deploy prometheus-node-exporter

juju integrate prometheus-node-exporter ubuntu

juju integrate prometheus-node-exporter:prometheus-target prometheus:target

# juju integrate prometheus-node-exporter:prometheus-manual-job prometheus:manual-jobs

# juju integrate prometheus-node-exporter:scrape prometheus:scrape
```

## node_exporter binary

The node_exporter 1.13.1 release binary for the target architecture is embedded in the
charm at pack time (download verified against the upstream sha256 checksum), so no
resource or internet access is needed on the units. The deployed version is shown as
the application version in `juju status`.

The `node-exporter` file resource is an optional override: when a non-empty file is
attached it is installed instead of the embedded binary. Attach an empty file to go back
to the embedded binary, e.g. when refreshing from older revisions of this charm that
required the resource:

```bash
touch empty && juju attach-resource prometheus-node-exporter node-exporter=./empty
```

To build a custom override:

```
pne_version=1.13.1
# Arch: amd64 / arm64
arch="$(dpkg --print-architecture)"
wget "https://github.com/prometheus/node_exporter/releases/download/v${pne_version}/node_exporter-${pne_version}.linux-${arch}.tar.gz" -O ../node_exporter.tar.gz
(cd ..; tar -xzvf "node_exporter.tar.gz" --strip-components=1 "node_exporter-${pne_version}.linux-${arch}/node_exporter" && ls -la node_exporter && rm node_exporter.tar.gz)
juju attach-resource prometheus-node-exporter node-exporter=../node_exporter
```

## Configuration

Charm allows setting host and port to on which prometheus node exporter will listen. Host can be set also to "public" or "private" for charm to set according to unit.

Every collector that is disabled by default in node_exporter 1.13.1 can be enabled with
a `<collector>-collector` option (e.g. `systemd-collector`, `meminfo-numa-collector`,
`tainted-collector`); see `juju config prometheus-node-exporter`. The `ntp`, `runit` and
`supervisord` collectors are deprecated upstream and will be removed in node_exporter 2.0.

Any other node_exporter flag can be passed with `custom-flags` (shell-like quoting, appended
last so it overrides charm defaults). The charm validates the flags with node_exporter
before restarting it, and sets the unit to blocked if they are rejected:

```bash
juju config prometheus-node-exporter custom-flags="--collector.systemd.unit-include='(ssh|cron)\.service'"
```

## Development

```bash
make up                       # multipass VM with juju + charmcraft (see juju.yaml)
tox -e lint,unit              # linters and unit tests
charmcraft pack --platform ubuntu@26.04:amd64
make CHARM_BASE=26.04 deploy
```

### Copyright

* James Beedy (c) 2017 <jamesbeedy@gmail.com>
* Tilman Baumann (c) 2019 <tilman.baumann@canonical.com>

### License
* AGPLv3 - see LICENSE
