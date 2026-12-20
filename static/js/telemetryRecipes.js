// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2622`. Add a device: a copy-paste setup for every common thing that can
// send Pantheon its telemetry, already holding this Pantheon's address and
// the sender token just made. The owner, 2026-12-20: "add more than just
// Grafana and Prometheus.. but more of the other big name exporters as well
// (industry based). Make it easy".
//
// Two kinds of recipe:
//   * push — the device runs a sender (Grafana Alloy for most, or the sender
//     it already has) that pushes to `/api/v1/write` or `/v1/metrics` with a
//     `metrics:write` token;
//   * watch — gear with nothing to install: the steps that make a read-only
//     account on the device, then Settings → Telemetry → Watch a device.
//
// Grafana Alloy carries the industry exporters inside it (node, windows,
// cAdvisor, postgres, mysql, redis, mongodb), so one small config replaces an
// exporter plus a sender. Every Alloy recipe names the device by its host
// name, so the agent's `health` and `devices` say "r630a", not
// "localhost:9100". Each Alloy config here passed `alloy fmt` and ran under
// Alloy v1.23.0 against a Prometheus receiver.

const ALLOY = 'docker.io/grafana/alloy:v1.23.0';

function pushBlock(o, t) {
  return `prometheus.remote_write "pantheon" {\n  endpoint {\n    url          = "${o}/api/v1/write"\n    bearer_token = "${t}"\n  }\n}\n`;
}

// One exporter inside Alloy, named by the host it runs on.
function alloyFor(component, label, body, o, t) {
  return `${component} "${label}" {${body ? `\n${body}\n` : ''}}\n\n`
    + `discovery.relabel "${label}" {\n  targets = ${component}.${label}.targets\n  rule {\n    target_label = "instance"\n    replacement  = constants.hostname\n  }\n}\n\n`
    + `prometheus.scrape "${label}" {\n  targets    = discovery.relabel.${label}.output\n  forward_to = [prometheus.remote_write.pantheon.receiver]\n}\n\n`
    + pushBlock(o, t);
}

// An exporter already listening on this machine, scraped by Alloy.
function alloyLocal(label, port, path, o, t) {
  return `discovery.relabel "${label}" {\n  targets = [{"__address__" = "127.0.0.1:${port}"}]\n  rule {\n    target_label = "instance"\n    replacement  = constants.hostname\n  }\n}\n\n`
    + `prometheus.scrape "${label}" {\n  targets      = discovery.relabel.${label}.output\n${path ? `  metrics_path = "${path}"\n` : ''}  forward_to   = [prometheus.remote_write.pantheon.receiver]\n}\n\n`
    + pushBlock(o, t);
}

function alloyDocker(config, extraMounts = '') {
  return `# Save the config below as /etc/pantheon-alloy/config.alloy, then:\n`
    + `sudo docker run -d --name pantheon-alloy --restart unless-stopped --network host --pid host \\\n`
    + `  -v /etc/pantheon-alloy/config.alloy:/etc/alloy/config.alloy:ro${extraMounts} \\\n`
    + `  ${ALLOY} run /etc/alloy/config.alloy\n\n# /etc/pantheon-alloy/config.alloy\n${config}`;
}

const HOST_MOUNTS = ' \\\n  -v /:/host/root:ro,rslave -v /proc:/host/proc:ro -v /sys:/host/sys:ro';
const UNIX_BODY = '  procfs_path    = "/host/proc"\n  sysfs_path     = "/host/sys"\n  rootfs_path    = "/host/root"\n  udev_data_path = "/host/root/run/udev/data"';

export const RECIPES = [
  // ── hosts ──────────────────────────────────────────────────────────────
  {
    id: 'linux', group: 'Hosts', kind: 'push', title: 'Linux server or VM (Alloy in Docker)',
    setup: (o, t) => alloyDocker(alloyFor('prometheus.exporter.unix', 'host', UNIX_BODY, o, t), HOST_MOUNTS),
  },
  {
    id: 'docker', group: 'Hosts', kind: 'push', title: 'Docker host: the host and every container (Alloy)',
    setup: (o, t) => alloyDocker(
      alloyFor('prometheus.exporter.unix', 'host', UNIX_BODY, o, t).replace(/prometheus\.remote_write "pantheon"[\s\S]*$/, '')
      + alloyFor('prometheus.exporter.cadvisor', 'containers', '  docker_host = "unix:///var/run/docker.sock"', o, t),
      `${HOST_MOUNTS} \\\n  -v /var/run/docker.sock:/var/run/docker.sock:ro -v /var/lib/docker:/var/lib/docker:ro`),
  },
  {
    id: 'windows', group: 'Hosts', kind: 'push', title: 'Windows PC or server (Alloy, PowerShell)',
    setup: (o, t) => `# In an elevated PowerShell. 1. Install Grafana Alloy:\n`
      + `Invoke-WebRequest https://github.com/grafana/alloy/releases/download/v1.23.0/alloy-installer-windows-amd64.exe.zip -OutFile $env:TEMP\\alloy.zip\n`
      + `Expand-Archive $env:TEMP\\alloy.zip -DestinationPath $env:TEMP\\alloy -Force\n`
      + `Start-Process $env:TEMP\\alloy\\alloy-installer-windows-amd64.exe -ArgumentList '/S' -Wait\n`
      + `# 2. Give it this config and restart it:\n@'\n`
      + alloyFor('prometheus.exporter.windows', 'host', '', o, t)
      + `'@ | Set-Content -Encoding utf8 "C:\\Program Files\\GrafanaLabs\\Alloy\\config.alloy"\nRestart-Service Alloy\n`,
  },
  {
    id: 'macos', group: 'Hosts', kind: 'push', title: 'Mac (Alloy through Homebrew)',
    setup: (o, t) => `brew install grafana/grafana/alloy\n# Save this as $(brew --prefix)/etc/alloy/config.alloy, then: brew services restart alloy\n\n`
      + alloyFor('prometheus.exporter.unix', 'host', '', o, t),
  },
  {
    id: 'kubernetes', group: 'Hosts', kind: 'push', title: 'Kubernetes (kube-prometheus-stack)',
    setup: (o, t) => `kubectl -n monitoring create secret generic pantheon-sender --from-literal=token=${t}\n\n`
      + `# values.yaml for prometheus-community/kube-prometheus-stack\nprometheus:\n  prometheusSpec:\n    remoteWrite:\n      - url: ${o}/api/v1/write\n        authorization:\n          credentials:\n            name: pantheon-sender\n            key: token\n`,
  },
  // ── services ───────────────────────────────────────────────────────────
  {
    id: 'postgres', group: 'Databases and services', kind: 'push', title: 'PostgreSQL (Alloy)',
    setup: (o, t) => `# A login with the pg_monitor role: CREATE USER pantheon_monitor PASSWORD 'choose-one' IN ROLE pg_monitor;\n`
      + alloyDocker(alloyFor('prometheus.exporter.postgres', 'db',
        '  data_source_names = ["postgresql://pantheon_monitor:choose-one@127.0.0.1:5432/postgres?sslmode=disable"]', o, t)),
  },
  {
    id: 'mysql', group: 'Databases and services', kind: 'push', title: 'MySQL or MariaDB (Alloy)',
    setup: (o, t) => `# A login that may read status: CREATE USER 'pantheon_monitor'@'127.0.0.1' IDENTIFIED BY 'choose-one';\n`
      + `#   GRANT PROCESS, REPLICATION CLIENT, SELECT ON *.* TO 'pantheon_monitor'@'127.0.0.1';\n`
      + alloyDocker(alloyFor('prometheus.exporter.mysql', 'db',
        '  data_source_name = "pantheon_monitor:choose-one@(127.0.0.1:3306)/"', o, t)),
  },
  {
    id: 'redis', group: 'Databases and services', kind: 'push', title: 'Redis or Valkey (Alloy)',
    setup: (o, t) => alloyDocker(alloyFor('prometheus.exporter.redis', 'cache', '  redis_addr = "127.0.0.1:6379"', o, t)),
  },
  {
    id: 'mongodb', group: 'Databases and services', kind: 'push', title: 'MongoDB (Alloy)',
    setup: (o, t) => alloyDocker(alloyFor('prometheus.exporter.mongodb', 'db',
      '  mongodb_uri = "mongodb://pantheon_monitor:choose-one@127.0.0.1:27017"', o, t)),
  },
  {
    id: 'nginx', group: 'Databases and services', kind: 'push', title: 'nginx (stub_status exporter and Alloy)',
    setup: (o, t) => `# nginx needs: location = /stub_status { stub_status; allow 127.0.0.1; deny all; }\n`
      + `sudo docker run -d --name nginx-exporter --restart unless-stopped --network host \\\n`
      + `  docker.io/nginx/nginx-prometheus-exporter:1.5.4 --nginx.scrape-uri=http://127.0.0.1/stub_status --web.listen-address=127.0.0.1:9113\n`
      + alloyDocker(alloyLocal('nginx', 9113, '', o, t)),
  },
  // ── hardware on a host ─────────────────────────────────────────────────
  {
    id: 'gpu-nvidia', group: 'Hardware on a host', kind: 'push', title: 'NVIDIA GPUs (nvidia_gpu_exporter and Alloy)',
    setup: (o, t) => `# Needs the NVIDIA driver and the NVIDIA Container Toolkit.\n`
      + `sudo docker run -d --name nvidia_gpu_exporter --restart unless-stopped --gpus all \\\n`
      + `  -e NVIDIA_DRIVER_CAPABILITIES=utility -p 127.0.0.1:9835:9835 docker.io/utkuozdemir/nvidia_gpu_exporter:2.2.0\n`
      + alloyDocker(alloyLocal('gpu', 9835, '', o, t)),
  },
  {
    id: 'gpu-amd', group: 'Hardware on a host', kind: 'push', title: 'AMD GPUs, Instinct and Radeon (ROCm exporter and Alloy)',
    setup: (o, t) => `sudo docker run -d --name device-metrics-exporter --restart unless-stopped --privileged \\\n`
      + `  --device=/dev/dri --device=/dev/kfd -v /sys:/sys:ro -p 127.0.0.1:5000:5000 docker.io/rocm/device-metrics-exporter:v1.5.4\n`
      + alloyDocker(alloyLocal('gpu', 5000, '', o, t)),
  },
  {
    id: 'smart', group: 'Hardware on a host', kind: 'push', title: 'Disk health, SMART (smartctl_exporter and Alloy)',
    setup: (o, t) => `sudo docker run -d --name smartctl-exporter --restart unless-stopped --privileged \\\n`
      + `  -p 127.0.0.1:9633:9633 docker.io/prometheuscommunity/smartctl-exporter:v0.15.0\n`
      + alloyDocker(alloyLocal('disks', 9633, '', o, t)),
  },
  {
    id: 'nut', group: 'Hardware on a host', kind: 'push', title: 'A UPS on USB, through NUT (nut_exporter and Alloy)',
    setup: (o, t) => `# On the machine running NUT (upsd). Name your UPS as NUT does (upsc -l).\n`
      + `sudo docker run -d --name nut-exporter --restart unless-stopped --network host \\\n`
      + `  ghcr.io/druggeri/nut_exporter:3.3.0 --nut.server=127.0.0.1 --web.listen-address=127.0.0.1:9199\n`
      + alloyDocker(alloyLocal('ups', 9199, '/ups_metrics', o, t)),
  },
  // ── senders you may already run ────────────────────────────────────────
  {
    id: 'prometheus', group: 'A sender you already run', kind: 'push', title: 'Prometheus (remote_write)',
    setup: (o, t) => `remote_write:\n  - url: ${o}/api/v1/write\n    authorization:\n      credentials: ${t}\n`,
  },
  {
    id: 'alloy', group: 'A sender you already run', kind: 'push', title: 'Grafana Alloy (any pipeline)',
    setup: (o, t) => pushBlock(o, t),
  },
  {
    id: 'telegraf', group: 'A sender you already run', kind: 'push', title: 'Telegraf',
    setup: (o, t) => `[[outputs.http]]\n  url = "${o}/api/v1/write"\n  method = "POST"\n  data_format = "prometheusremotewrite"\n  [outputs.http.headers]\n    Content-Type = "application/x-protobuf"\n    Content-Encoding = "snappy"\n    X-Prometheus-Remote-Write-Version = "0.1.0"\n    Authorization = "Bearer ${t}"\n`,
  },
  {
    id: 'otel', group: 'A sender you already run', kind: 'push', title: 'OpenTelemetry Collector or an OTel SDK',
    setup: (o, t) => `exporters:\n  otlphttp/pantheon:\n    metrics_endpoint: ${o}/v1/metrics\n    headers:\n      Authorization: "Bearer ${t}"\n\nservice:\n  pipelines:\n    metrics:\n      exporters: [otlphttp/pantheon]\n`,
  },
  {
    id: 'vector', group: 'A sender you already run', kind: 'push', title: 'Vector',
    setup: (o, t) => `[sinks.pantheon]\ntype = "prometheus_remote_write"\ninputs = ["your_metrics"]\nendpoint = "${o}/api/v1/write"\nauth.strategy = "bearer"\nauth.token = "${t}"\n`,
  },
  {
    id: 'fluentbit', group: 'A sender you already run', kind: 'push', title: 'Fluent Bit',
    setup: (o, t) => {
      const u = new URL(o);
      const tls = u.protocol === 'https:';
      return `[OUTPUT]\n    Name   prometheus_remote_write\n    Match  *\n    Host   ${u.hostname}\n    Port   ${u.port || (tls ? 443 : 80)}\n    Uri    /api/v1/write\n    Header Authorization Bearer ${t}\n    tls    ${tls ? 'On' : 'Off'}\n`;
    },
  },
  // ── gear with nothing to install ───────────────────────────────────────
  {
    id: 'w-proxmox', group: 'Gear with nothing to install', kind: 'watch', watch: 'proxmox|', title: 'Proxmox VE',
    setup: () => `# On a Proxmox node's shell: a read-only user and API token for Pantheon.\n`
      + `pveum user add prometheus@pve --comment "Pantheon telemetry"\n`
      + `pveum acl modify / --users prometheus@pve --roles PVEAuditor\n`
      + `pveum user token add prometheus@pve monitoring --privsep 0\n`
      + `# Then Watch a device below: Proxmox VE, the node's address with :8006,\n`
      + `# user prometheus@pve, token id monitoring, and the secret it printed.\n`,
  },
  {
    id: 'w-idrac', group: 'Gear with nothing to install', kind: 'watch', watch: 'redfish|', title: 'Dell iDRAC (Redfish or IPMI)',
    setup: () => `# On a host with racadm, or in the iDRAC's own SSH. Pick a free user slot (3 here).\n`
      + `racadm set iDRAC.Users.3.UserName pantheon\n`
      + `racadm set iDRAC.Users.3.Password choose-one\n`
      + `racadm set iDRAC.Users.3.Privilege 0x1\n`
      + `racadm set iDRAC.Users.3.IpmiLanPrivilege 2\n`
      + `racadm set iDRAC.Users.3.Enable 1\n`
      + `# For IPMI as well: racadm set iDRAC.IPMILan.Enable 1\n`
      + `# Then Watch a device below: Server BMC over Redfish (or IPMI), the iDRAC's address, that login.\n`,
  },
  {
    id: 'w-switch', group: 'Gear with nothing to install', kind: 'watch', watch: 'snmp|if_mib,system', title: 'Switch or router, SNMPv3 (Cisco IOS, Arista EOS)',
    setup: () => `! Read-only SNMPv3 for Pantheon (Cisco IOS; Arista EOS takes "priv aes" without 128).\n`
      + `snmp-server view pantheon iso included\n`
      + `snmp-server group pantheon v3 priv read pantheon\n`
      + `snmp-server user monitor pantheon v3 auth sha choose-an-auth-pass priv aes 128 choose-a-priv-pass\n`
      + `! Then Watch a device below: Switch, router, firewall or AP (SNMP), v3, user monitor,\n`
      + `! auth SHA, privacy AES, and those two passwords.\n`,
  },
  {
    id: 'w-ups', group: 'Gear with nothing to install', kind: 'watch', watch: 'snmp|apcups,system', title: 'APC UPS (Network Management Card)',
    setup: () => `# In the NMC's web interface: Configuration > Network > SNMPv3 > User Profiles,\n`
      + `# set a user with SHA and AES and their passwords, then Access Control: enable it for\n`
      + `# Pantheon's address. (Or SNMPv1 with a read-only community.)\n`
      + `# Then Watch a device below: APC UPS (SNMP), the card's address, that user.\n`,
  },
  {
    id: 'w-opnsense', group: 'Gear with nothing to install', kind: 'watch', watch: 'scrape|', title: 'OPNsense or pfSense',
    setup: () => `# OPNsense: System > Firmware > Plugins > os-node_exporter, then\n`
      + `#   Services > Prometheus Exporter: enable it on the interface Pantheon reaches (port 9100).\n`
      + `# pfSense: System > Package Manager > node_exporter, same port.\n`
      + `# Then Watch a device below: A Prometheus endpoint, the firewall's address with :9100.\n`,
  },
  {
    id: 'w-site', group: 'Gear with nothing to install', kind: 'watch', watch: 'http|', title: 'A website or API',
    setup: () => `# Nothing to set up. Watch a device below: Website or HTTP endpoint, its full address.\n`
      + `# Pantheon checks the status, how long it takes and when its TLS certificate expires.\n`,
  },
  {
    id: 'w-endpoint', group: 'Gear with nothing to install', kind: 'watch', watch: 'scrape|', title: 'Anything with a Prometheus /metrics page',
    setup: () => `# Netdata (/api/v1/allmetrics?format=prometheus), Home Assistant, a router, an app:\n`
      + `# Watch a device below: A Prometheus endpoint, its host:port and the page's path.\n`,
  },
];

export function recipe(id) {
  return RECIPES.find((r) => r.id === id) || RECIPES[0];
}
