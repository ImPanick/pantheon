# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2622` — Add a device: a copy-paste setup for every common thing that can
send Pantheon telemetry, and a watch kind for anything with a /metrics page
(phase 8 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

**Measured before this file:** the Receive card offered four sender snippets
(Prometheus, Alloy, Telegraf, the OpenTelemetry Collector), each assuming the
person already ran an exporter. A Windows box, a Postgres, a GPU, a UPS on
USB, a Kubernetes cluster or a firewall's node_exporter had no setup, and the
store could not scrape an endpoint it was simply pointed at.

Driven: every recipe rendered by node with an address and a token, the
`scrape` kind's validation and rendering, and the shipped store config. The
Alloy configs were checked with `alloy fmt` and run under Alloy v1.23.0
against a Prometheus 3.17.0 receiver: the Linux recipe's node metrics landed
named by the host's name. A rendered `scrape` target with a Netdata-style
query string was scraped by the shipped job from Prometheus 3.17.0.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from src import telemetry_targets as W

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://pantheon.example:8443"
TOKEN = "pan_recipe_token_7f3a"

_RENDER = """
import { RECIPES } from %s;
const out = RECIPES.map((r) => ({ id: r.id, group: r.group, kind: r.kind, watch: r.watch || null,
  title: r.title, text: r.setup(%s, %s) }));
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def recipes():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    src = _RENDER % (json.dumps((ROOT / "static/js/telemetryRecipes.js").as_uri()),
                     json.dumps(ORIGIN), json.dumps(TOKEN))
    run = subprocess.run([node, "--input-type=module", "-e", src], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_every_recipe_has_a_unique_id_a_group_and_a_setup(recipes):
    ids = [r["id"] for r in recipes]
    assert len(ids) == len(set(ids)) and len(ids) >= 25
    assert {r["group"] for r in recipes} == {
        "Hosts", "Databases and services", "Hardware on a host", "A sender you already run",
        "Gear with nothing to install"}
    for r in recipes:
        assert r["title"] and r["text"].strip(), r["id"]


@pytest.mark.parametrize("wanted", ["linux", "windows", "macos", "docker", "kubernetes", "postgres",
                                    "mysql", "redis", "mongodb", "nginx", "gpu-nvidia", "gpu-amd",
                                    "smart", "nut", "prometheus", "alloy", "telegraf", "otel",
                                    "vector", "fluentbit", "w-proxmox", "w-idrac", "w-switch",
                                    "w-ups", "w-opnsense", "w-site", "w-endpoint"])
def test_the_big_names_each_have_a_recipe(recipes, wanted):
    assert wanted in {r["id"] for r in recipes}


def test_a_push_recipe_carries_this_pantheons_address_and_the_token(recipes):
    for r in (r for r in recipes if r["kind"] == "push"):
        text = r["text"]
        assert TOKEN in text, r["id"]
        if r["id"] == "fluentbit":  # host, port and path are separate keys
            assert "pantheon.example" in text and "8443" in text and "/api/v1/write" in text
            assert "tls    On" in text
        else:
            assert f"{ORIGIN}/api/v1/write" in text or f"{ORIGIN}/v1/metrics" in text, r["id"]


def test_a_watch_recipe_holds_no_token_and_picks_a_kind_the_watch_card_offers(recipes):
    html = (ROOT / "static/index.html").read_text(encoding="utf-8")
    for r in (r for r in recipes if r["kind"] == "watch"):
        assert TOKEN not in r["text"] and ORIGIN not in r["text"], r["id"]
        assert f'<option value="{r["watch"]}">' in html, r["id"]
        assert r["watch"].split("|")[0] in W.WATCH_KINDS


def test_every_alloy_recipe_names_the_device_by_its_host_and_pushes_once(recipes):
    alloy = [r for r in recipes if "prometheus.scrape" in r["text"]]
    assert len(alloy) >= 12
    for r in alloy:
        text = r["text"]
        assert text.count('prometheus.remote_write "pantheon"') == 1, r["id"]
        assert text.count("replacement  = constants.hostname") == text.count("prometheus.scrape"), r["id"]
        # Every placeholder filled; the configs' syntax was checked with `alloy fmt`.
        assert "${" not in text and "undefined" not in text and "null" not in text, r["id"]


def test_the_alloy_in_docker_recipes_read_the_host_not_the_container(recipes):
    by = {r["id"]: r["text"] for r in recipes}
    for rid in ("linux", "docker"):
        text = by[rid]
        assert "--pid host" in text and "-v /proc:/host/proc:ro" in text and "/:/host/root:ro,rslave" in text
        assert 'procfs_path    = "/host/proc"' in text and 'udev_data_path = "/host/root/run/udev/data"' in text
    assert "prometheus.exporter.cadvisor" in by["docker"] and "/var/run/docker.sock:ro" in by["docker"]
    assert "prometheus.exporter.windows" in by["windows"] and "Restart-Service Alloy" in by["windows"]


def test_every_image_a_recipe_runs_is_pinned(recipes):
    import re
    for r in recipes:
        for image in re.findall(r"(?:docker\.io|ghcr\.io)/[\w./-]+(?::[\w.-]+)?", r["text"]):
            assert ":" in image.split("/")[-1] and not image.endswith(":latest"), (r["id"], image)


def test_the_local_exporter_recipes_listen_only_on_loopback(recipes):
    by = {r["id"]: r["text"] for r in recipes}
    for rid, port in (("gpu-nvidia", 9835), ("gpu-amd", 5000), ("smart", 9633)):
        assert f"-p 127.0.0.1:{port}:{port}" in by[rid], rid
        assert f'"127.0.0.1:{port}"' in by[rid], rid
    assert 'metrics_path = "/ups_metrics"' in by["nut"] and "127.0.0.1:9199" in by["nut"]


def test_kubernetes_keeps_the_token_in_a_secret(recipes):
    text = next(r["text"] for r in recipes if r["id"] == "kubernetes")
    assert f"--from-literal=token={TOKEN}" in text and f"credentials:\n            name" in text
    assert text.count(TOKEN) == 1


def test_the_receive_card_is_filled_from_the_catalogue():
    js = (ROOT / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    assert "import { RECIPES, recipe } from './telemetryRecipes.js';" in js
    assert "_fillRecipes();\n  _drawSnippet();" in js and "createElement('optgroup')" in js
    assert "preset.value = r.watch" in js


# ── a Prometheus endpoint ────────────────────────────────────────────────────

@pytest.mark.parametrize("given,options,address,want", [
    ("10.10.0.1:9100", {}, "10.10.0.1:9100",
     {"scheme": "http", "path": "/metrics", "params": {}, "verify_tls": True}),
    ("http://192.168.1.5:19999/api/v1/allmetrics?format=prometheus", {}, "192.168.1.5:19999",
     {"scheme": "http", "path": "/api/v1/allmetrics", "params": {"format": "prometheus"}, "verify_tls": True}),
    ("https://fw.lan:9100/metrics", {"verify_tls": False}, "fw.lan:9100",
     {"scheme": "https", "path": "/metrics", "params": {}, "verify_tls": False}),
    ("https://ha.lan/api/prometheus", {}, "ha.lan:443",
     {"scheme": "https", "path": "/api/prometheus", "params": {}, "verify_tls": True}),
    ("nas.lan:9100", {"scheme": "https", "path": "/node"}, "nas.lan:9100",
     {"scheme": "https", "path": "/node", "params": {}, "verify_tls": True}),
])
def test_an_endpoint_is_taken_as_host_port_or_pasted_whole(given, options, address, want):
    clean = W.validate({"name": "e", "kind": "scrape", "address": given, "options": options})
    assert clean["address"] == address and clean["options"] == want
    assert clean["secret"] is None and clean["username"] is None


@pytest.mark.parametrize("given,options,says", [
    ("10.10.0.1", {}, "needs its port"),
    ("http://127.0.0.1:9100/metrics", {}, "loopback"),
    ("http://169.254.169.254:80/latest", {}, "link-local"),
    ("ftp://nas.lan:21/metrics", {}, "http:// or https://"),
    ("http://u:p@nas.lan:9100/metrics", {}, "Leave the user name"),
    ("nas.lan:9100", {"path": "metrics"}, "starts with /"),
    ("nas.lan:9100", {"path": "/m etrics"}, "starts with /"),
    ("nas.lan:9100", {"scheme": "gopher"}, "http or https"),
    ("http://nas.lan:9100/m?a-b=1", {}, "parameter"),
])
def test_an_endpoint_that_cannot_be_scraped_is_refused_with_a_sentence(given, options, says):
    with pytest.raises(W.TargetError) as err:
        W.validate({"name": "e", "kind": "scrape", "address": given, "options": options})
    assert says in str(err.value)


def test_an_endpoint_lands_in_the_list_for_its_tls_choice_with_its_path_and_parameters():
    def one(i, address, options):
        c = W.validate({"name": f"e{i}", "kind": "scrape", "address": address, "options": options})
        c["id"] = f"id{i}"
        return c
    files = W.render([one(1, "http://nas.lan:19999/api/v1/allmetrics?format=prometheus", {}),
                      one(2, "https://fw.lan:9100/metrics", {"verify_tls": False}),
                      one(3, "http://plain.lan:9100", {"verify_tls": False})])
    checked, unchecked = files["scrape.json"], files["scrape-insecure.json"]
    assert [t["labels"]["pantheon_name"] for t in checked] == ["e1", "e3"]
    assert [t["labels"]["pantheon_name"] for t in unchecked] == ["e2"]
    assert checked[0] == {"targets": ["nas.lan:19999"], "labels": {
        "pantheon_name": "e1", "pantheon_kind": "scrape", "__scheme__": "http",
        "__metrics_path__": "/api/v1/allmetrics", "__param_format": "prometheus"}}
    assert unchecked[0]["labels"]["__scheme__"] == "https"
    empty = W.render([])
    assert empty["scrape.json"] == [] and empty["scrape-insecure.json"] == []


def test_the_store_scrapes_both_endpoint_lists_and_only_one_skips_the_certificate():
    cfg = yaml.safe_load((ROOT / "docker" / "prometheus" / "prometheus.yml").read_text())
    jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
    for job, file in zip(("scrape", "scrape-insecure"), W.SCRAPE_FILES):
        j = jobs[job]
        assert j["file_sd_configs"] == [{"files": [f"/etc/prometheus/targets/{file}"]}]
        assert {"source_labels": ["pantheon_name"], "target_label": "instance"} in j["relabel_configs"]
        assert {"regex": "pantheon_name", "action": "labeldrop"} in j["relabel_configs"]
        assert "metrics_path" not in j and "params" not in j
    assert jobs["scrape-insecure"]["tls_config"] == {"insecure_skip_verify": True}
    assert "tls_config" not in jobs["scrape"]


def test_the_watch_card_offers_an_endpoint_and_its_certificate_choice():
    html = (ROOT / "static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    assert '<option value="scrape|">' in html
    assert "show('telemetry-watch-tls-field', kind === 'proxmox' || kind === 'scrape');" in js
    assert "if (kind === 'scrape') options.verify_tls" in js
    assert "scrape" in W.WATCH_TITLES
