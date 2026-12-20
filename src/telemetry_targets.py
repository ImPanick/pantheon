# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gear that cannot push its own telemetry, polled for it by the bundled store
(`B2621`, phase 7 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

A switch, a UPS, a firewall, a server's BMC, a Proxmox cluster and a website
have no agent to install. The industry answer is a collector that polls them:
`snmp_exporter`, `blackbox_exporter`, `ipmi_exporter`, `idrac_exporter`
(Redfish: iDRAC, iLO, XClarity) and `prometheus-pve-exporter`. They run in the
`telemetry` compose profile beside the store. An admin adds a device in
Settings → Telemetry → Watch a device, and this module:

  * keeps it (`telemetry_targets`; its credentials sealed at rest like a
    source's);
  * writes what the store and the collectors read, under
    `<data>/telemetry-targets/`: a `file_sd` list per collector, which the
    store rereads by itself, and the credentials files the collectors need
    (SNMP `auths`, IPMI and Proxmox `modules`, Redfish `hosts`), as JSON,
    which every YAML loader reads;
  * asks the collectors that read credentials to reload (`/-/reload`,
    `/reload`). The Proxmox exporter has no reload; its compose wrapper
    restarts it when its file changes.

The device's name is its `instance`, so the agent's `devices` names it the way
the admin did. Nothing is polled until a device is added (Law 16 clause 4).

Credentials leave the database only into those files, readable by the
collector containers on the compose network and never by the model. The
setup steps ask for read-only accounts: SNMPv3 `authPriv` with a read-only
view, a BMC `user`-level account, a Proxmox `PVEAuditor` token.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlsplit

logger = logging.getLogger(__name__)


class TargetError(ValueError):
    """A sentence for the admin: why a device was not saved."""


WATCH_KINDS = ("snmp", "ping", "http", "tcp", "ipmi", "redfish", "proxmox", "scrape")
MAX_NAME_CHARS = 80
MAX_TARGETS = 2000

# The modules `snmp_exporter` v0.31.0's own `snmp.yml` ships, by name.
SNMP_MODULES = (
    "if_mib", "system", "ip_mib", "apcats", "apcups", "ups_mib", "arista_sw", "cisco_device",
    "cisco_fc_fe", "cisco_imc", "cisco_wlc", "cyberpower", "dell", "dell_network", "dell_rac",
    "dlink", "eap", "eltex_mes", "fieldserver", "hpe", "infrapower_pdu", "juniper",
    "juniper_optics", "keepalived", "kemp_loadmaster", "liebert_pdu", "mikrotik", "nec_ix",
    "paloalto_fw", "powercom", "printer_mib", "raritan", "raritan_assetmanagement",
    "raritan_pdu2", "readynas", "servertech_sentry3", "servertech_sentry4", "sophos_xg",
    "synology", "ubiquiti_airfiber", "ubiquiti_airmax", "ubiquiti_airos", "ubiquiti_unifi",
    "ucd_la_table", "ucd_memory", "ucd_system_stats", "yamaha_rt",
)
SNMP_DEFAULT_MODULES = ("if_mib", "system")
SNMP_VERSIONS = ("1", "2c", "3")
SNMP_LEVELS = ("noAuthNoPriv", "authNoPriv", "authPriv")
SNMP_AUTH = ("MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512")
SNMP_PRIV = ("DES", "AES", "AES192", "AES256", "AES192C", "AES256C")
IPMI_PRIVILEGES = ("user", "operator", "admin")

# What each kind is called on screen and in the agent's words.
WATCH_TITLES = {
    "snmp": "SNMP (switches, routers, firewalls, APs, UPSes, PDUs, NAS)",
    "ping": "Ping (is it up)",
    "http": "Website or HTTP endpoint (status, latency, TLS expiry)",
    "tcp": "TCP port (does it accept connections)",
    "ipmi": "Server BMC over IPMI",
    "redfish": "Server BMC over Redfish (iDRAC, iLO, XClarity)",
    "proxmox": "Proxmox VE (an API token)",
    "scrape": "A Prometheus endpoint (anything with a /metrics page)",
}

# The collector each kind goes through, as the store reaches it, and the
# file_sd list it is in. Names are overridable for a stack that renames them.
COLLECTORS = {
    "snmp": ("PANTHEON_TELEMETRY_SNMP", "snmp-exporter:9116", "snmp.json"),
    "blackbox": ("PANTHEON_TELEMETRY_BLACKBOX", "blackbox-exporter:9115", "blackbox.json"),
    "ipmi": ("PANTHEON_TELEMETRY_IPMI", "ipmi-exporter:9290", "ipmi.json"),
    "redfish": ("PANTHEON_TELEMETRY_REDFISH", "idrac-exporter:9348", "redfish.json"),
    "proxmox": ("PANTHEON_TELEMETRY_PROXMOX", "pve-exporter:9221", "proxmox.json"),
}
_BLACKBOX_MODULE = {"ping": "icmp", "http": "http_2xx", "tcp": "tcp_connect"}

# `B2622`. A Prometheus endpoint needs no collector: the store scrapes it
# itself. One list for endpoints whose TLS certificate is checked and one for
# those whose is not (a firewall's self-signed one), since the store sets
# certificate checking per job, not per target.
SCRAPE_FILES = ("scrape.json", "scrape-insecure.json")
_SCRAPE_PATH = re.compile(r"^/[A-Za-z0-9._~/%+-]{0,200}$")
_SCRAPE_PARAM = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

# Where a collector reloads its credentials file; Proxmox has none (see above).
_RELOAD = {"snmp": "/-/reload", "ipmi": "/-/reload", "redfish": "/reload"}

_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9-]{1,63})*$")
_TOKEN_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_PVE_USER = re.compile(r"^[^\s@]{1,64}@[A-Za-z0-9_.-]{1,32}$")


def collector(name: str) -> str:
    env, default, _ = COLLECTORS[name]
    return (os.getenv(env) or default).strip()


def targets_dir() -> Path:
    from src.constants import DATA_DIR
    return Path(os.getenv("PANTHEON_TELEMETRY_TARGETS_DIR") or Path(DATA_DIR) / "telemetry-targets")


# ── addresses ────────────────────────────────────────────────────────────────

def _host_ok(host: str) -> None:
    """Refuse what a device is never at: link-local (where clouds keep their
    metadata service), loopback (inside a collector that is the collector),
    unspecified and multicast."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        from src.local_hosts import is_never_fetched_name
        # `B2177`: the one list of loopback aliases and metadata names.
        if not _HOST.match(host) or is_never_fetched_name(host):
            raise TargetError("The address is a host name or an IP address, like 192.168.1.20 "
                              "or s4048.lan.")
        return
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        raise TargetError("That address is loopback, link-local, multicast or unspecified, so "
                          "no device is there to poll.")


def _host_port(raw: str, *, need_port: bool = False,
               what: str = "A TCP check needs a port, like 10.10.0.30:443.") -> str:
    text = str(raw or "").strip()
    if not text:
        raise TargetError("Give the device's address.")
    if "://" in text or "/" in text or "@" in text or " " in text:
        raise TargetError("Give just the host or IP, with a port after a colon if it needs one.")
    host, port = text, None
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise TargetError("An IPv6 address with a port is written [address]:port.")
        host, rest = text[1:end], text[end + 1:]
        port = rest[1:] if rest.startswith(":") else None
    elif text.count(":") == 1:
        host, port = text.split(":")
    _host_ok(host)
    if port is not None:
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise TargetError("The port is a number from 1 to 65535.")
    elif need_port:
        raise TargetError(what)
    return text


def _url(raw: str) -> str:
    text = str(raw or "").strip()
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise TargetError("A website check is a full address starting with http:// or https://.")
    if parts.username or parts.password:
        raise TargetError("Leave the user name and password out of the address.")
    _host_ok(parts.hostname)
    return text


def _endpoint(raw: str, opts_in: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """A Prometheus endpoint, given as host:port with the path and scheme in
    the options, or pasted whole (https://10.10.0.1:9100/metrics). Returns
    host:port and {scheme, path, params, verify_tls}; a query string becomes
    the scrape's parameters (Netdata's ?format=prometheus)."""
    text = str(raw or "").strip()
    scheme = str(opts_in.get("scheme") or "http").lower()
    path = str(opts_in.get("path") or "/metrics").strip() or "/metrics"
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise TargetError("A Prometheus endpoint is host:port, or a full address starting "
                              "with http:// or https://.")
        if parts.username or parts.password:
            raise TargetError("Leave the user name and password out of the address.")
        scheme = parts.scheme
        text = parts.netloc
        if parts.port is None:  # a pasted address may lean on the scheme's port
            text = f"{text}:{443 if scheme == 'https' else 80}"
        path = (parts.path or "/metrics") + (f"?{parts.query}" if parts.query else "")
    if scheme not in ("http", "https"):
        raise TargetError("The scheme is http or https.")
    path, _, query = path.partition("?")
    if not _SCRAPE_PATH.match(path):
        raise TargetError("The metrics path starts with / and has no spaces, like /metrics.")
    params: Dict[str, str] = {}
    for key, value in parse_qsl(query, keep_blank_values=True):
        if not _SCRAPE_PARAM.match(key) or len(value) > 200 or any(c in value for c in '"\\\n'):
            raise TargetError(f"The address's parameter {key!r} is not one the store can send.")
        params[key] = value
    address = _host_port(text, need_port=True, what="A Prometheus endpoint needs its port, "
                         "like 10.10.0.1:9100.")
    return address, {"scheme": scheme, "path": path, "params": params,
                     "verify_tls": bool(opts_in.get("verify_tls", True))}


# ── the store ────────────────────────────────────────────────────────────────

def _session():
    from core.database import SessionLocal
    return SessionLocal()


def _options(row) -> Dict[str, Any]:
    try:
        value = json.loads(row.options or "{}")
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def _row_dict(row) -> Dict[str, Any]:
    """Everything but the secrets; only whether each is set."""
    return {"id": row.id, "name": row.name, "kind": row.kind, "address": row.address,
            "options": _options(row), "username": row.username or "",
            "has_secret": bool(row.secret), "has_secret2": bool(row.secret2),
            "enabled": bool(row.enabled)}


def list_targets() -> List[Dict[str, Any]]:
    from core.database import TelemetryTarget
    db = _session()
    try:
        return [_row_dict(r) for r in db.query(TelemetryTarget).order_by(TelemetryTarget.name).all()]
    finally:
        db.close()


def any_enabled() -> bool:
    try:
        return any(t["enabled"] for t in list_targets())
    except Exception:  # noqa: BLE001 — no table yet is no device
        logger.debug("telemetry targets unreadable", exc_info=True)
        return False


def _with_secrets() -> List[Dict[str, Any]]:
    from core.database import TelemetryTarget
    db = _session()
    try:
        out = []
        for r in db.query(TelemetryTarget).filter(TelemetryTarget.enabled.is_(True)).all():
            d = _row_dict(r)
            d["secret"] = r.secret or ""
            d["secret2"] = r.secret2 or ""
            out.append(d)
        return sorted(out, key=lambda d: d["name"])
    finally:
        db.close()


def validate(data: Dict[str, Any], *, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A cleaned device, or `TargetError` with the sentence that says why not.
    On an edit a blank secret keeps the stored one."""
    old = existing or {}
    name = str(data.get("name") if "name" in data else old.get("name") or "").strip()
    if not name or len(name) > MAX_NAME_CHARS or any(c in name for c in '"\\\n'):
        raise TargetError(f"Give the device a name of 1 to {MAX_NAME_CHARS} characters, "
                          "with no quotes or backslashes.")
    kind = str(data.get("kind") or old.get("kind") or "").strip().lower()
    if kind not in WATCH_KINDS:
        raise TargetError(f"The kind is one of {', '.join(WATCH_KINDS)}.")
    raw_address = data.get("address") if "address" in data else old.get("address")
    opts_in = data.get("options") if isinstance(data.get("options"), dict) else old.get("options") or {}
    username = str(data.get("username") if "username" in data else old.get("username") or "").strip()
    secret = "" if data.get("secret") is None else str(data.get("secret"))
    secret2 = "" if data.get("secret2") is None else str(data.get("secret2"))
    same_kind = existing is not None and old.get("kind") == kind
    keeps = same_kind and not secret
    keeps2 = same_kind and not secret2
    has = bool(secret) or (keeps and old.get("has_secret"))
    has2 = bool(secret2) or (keeps2 and old.get("has_secret2"))
    options: Dict[str, Any] = {}

    if kind == "http":
        address = _url(raw_address)
    elif kind == "scrape":
        address, opts_in = _endpoint(raw_address, opts_in)
    else:
        address = _host_port(raw_address, need_port=(kind == "tcp"))

    if kind == "snmp":
        version = str(opts_in.get("version") or "2c")
        if version not in SNMP_VERSIONS:
            raise TargetError("The SNMP version is 1, 2c or 3.")
        modules = opts_in.get("modules") or list(SNMP_DEFAULT_MODULES)
        if isinstance(modules, str):
            modules = [m.strip() for m in modules.split(",") if m.strip()]
        unknown = [m for m in modules if m not in SNMP_MODULES]
        if unknown or not modules:
            raise TargetError(f"Not a module snmp_exporter ships: {', '.join(unknown) or 'none given'}.")
        options = {"version": version, "modules": list(dict.fromkeys(modules))}
        if version == "3":
            level = str(opts_in.get("security_level") or "authPriv")
            if level not in SNMP_LEVELS:
                raise TargetError("The SNMPv3 security level is noAuthNoPriv, authNoPriv or authPriv.")
            if not username:
                raise TargetError("SNMPv3 needs a user name.")
            options["security_level"] = level
            if level != "noAuthNoPriv":
                proto = str(opts_in.get("auth_protocol") or "SHA")
                if proto not in SNMP_AUTH:
                    raise TargetError(f"The auth protocol is one of {', '.join(SNMP_AUTH)}.")
                if not has:
                    raise TargetError("Give the SNMPv3 auth password.")
                options["auth_protocol"] = proto
            if level == "authPriv":
                proto = str(opts_in.get("priv_protocol") or "AES")
                if proto not in SNMP_PRIV:
                    raise TargetError(f"The privacy protocol is one of {', '.join(SNMP_PRIV)}.")
                if not has2:
                    raise TargetError("Give the SNMPv3 privacy password.")
                options["priv_protocol"] = proto
        else:
            username = ""
            if not has:
                raise TargetError("Give the SNMP community (read-only).")
    elif kind in ("ipmi", "redfish"):
        if not username or not has:
            raise TargetError("Give the BMC's user name and password; a read-only (user-level) "
                              "account is enough.")
        if kind == "ipmi":
            priv = str(opts_in.get("privilege") or "user")
            if priv not in IPMI_PRIVILEGES:
                raise TargetError("The IPMI privilege is user, operator or admin.")
            options = {"privilege": priv}
    elif kind == "proxmox":
        if not _PVE_USER.match(username):
            raise TargetError("The Proxmox user is written user@realm, like prometheus@pve.")
        token_name = str(opts_in.get("token_name") or "").strip()
        if not _TOKEN_NAME.match(token_name):
            raise TargetError("Give the API token's id, the part after the ! (like monitoring).")
        if not has:
            raise TargetError("Give the API token's secret.")
        options = {"token_name": token_name, "verify_tls": bool(opts_in.get("verify_tls", True))}
    elif kind == "scrape":
        username = ""
        options = opts_in
    else:
        username = ""

    enabled = data.get("enabled", old.get("enabled", True))
    takes_secret = kind in ("snmp", "ipmi", "redfish", "proxmox")
    takes_secret2 = kind == "snmp" and options.get("security_level") == "authPriv"
    return {"name": name, "kind": kind, "address": address, "options": options,
            "username": username or None,
            "secret": (secret or None) if takes_secret else None, "keeps": keeps and takes_secret,
            "secret2": (secret2 or None) if takes_secret2 else None, "keeps2": keeps2 and takes_secret2,
            "enabled": bool(enabled)}


def save_target(data: Dict[str, Any], target_id: Optional[str] = None) -> Dict[str, Any]:
    from core.database import TelemetryTarget
    db = _session()
    try:
        row = None
        if target_id:
            row = db.query(TelemetryTarget).filter(TelemetryTarget.id == target_id).first()
            if row is None:
                raise TargetError("That device is not here any more.")
        elif db.query(TelemetryTarget).count() >= MAX_TARGETS:
            raise TargetError(f"{MAX_TARGETS} devices is the most Pantheon polls.")
        clean = validate(data, existing=_row_dict(row) if row is not None else None)
        clash = db.query(TelemetryTarget).filter(TelemetryTarget.name == clean["name"]).first()
        if clash is not None and (row is None or clash.id != row.id):
            raise TargetError(f"A device is already called “{clean['name']}”.")
        if row is None:
            row = TelemetryTarget(id=uuid.uuid4().hex)
            db.add(row)
        row.name, row.kind, row.address = clean["name"], clean["kind"], clean["address"]
        row.options = json.dumps(clean["options"], sort_keys=True)
        row.username = clean["username"]
        if not clean["keeps"]:
            row.secret = clean["secret"]
        if not clean["keeps2"]:
            row.secret2 = clean["secret2"]
        row.enabled = clean["enabled"]
        db.commit()
        db.refresh(row)
        return _row_dict(row)
    finally:
        db.close()


def delete_target(target_id: str) -> bool:
    from core.database import TelemetryTarget
    db = _session()
    try:
        row = db.query(TelemetryTarget).filter(TelemetryTarget.id == target_id).first()
        if row is None:
            return False
        db.delete(row)
        db.commit()
        return True
    finally:
        db.close()


# ── what the collectors and the store read ───────────────────────────────────

def render(targets: List[Dict[str, Any]]) -> Dict[str, Any]:
    """{file name: content} for every file under the targets directory. Every
    file is written every time, empty lists and maps included, so a collector
    always finds its file and a deleted device is gone from it."""
    sd: Dict[str, List[Dict[str, Any]]] = {f: [] for _, _, f in COLLECTORS.values()}
    sd.update({f: [] for f in SCRAPE_FILES})
    auths: Dict[str, Any] = {}
    ipmi: Dict[str, Any] = {}
    redfish: Dict[str, Any] = {}
    pve: Dict[str, Any] = {}
    for t in targets:
        key = f"pantheon_{t['id']}"
        labels = {"pantheon_name": t["name"], "pantheon_kind": t["kind"]}
        o = t.get("options") or {}
        if t["kind"] == "snmp":
            auth: Dict[str, Any] = {"version": 1 if o.get("version") == "1"
                                    else 3 if o.get("version") == "3" else 2}
            if o.get("version") == "3":
                auth.update({"username": t.get("username") or "",
                             "security_level": o.get("security_level", "authPriv")})
                if o.get("security_level") != "noAuthNoPriv":
                    auth.update({"password": t.get("secret") or "",
                                 "auth_protocol": o.get("auth_protocol", "SHA")})
                if o.get("security_level") == "authPriv":
                    auth.update({"priv_password": t.get("secret2") or "",
                                 "priv_protocol": o.get("priv_protocol", "AES")})
            else:
                auth["community"] = t.get("secret") or ""
            auths[key] = auth
            labels.update({"__param_auth": key, "__param_module": ",".join(o.get("modules") or SNMP_DEFAULT_MODULES)})
            sd["snmp.json"].append({"targets": [t["address"]], "labels": labels})
        elif t["kind"] in _BLACKBOX_MODULE:
            labels["__param_module"] = _BLACKBOX_MODULE[t["kind"]]
            sd["blackbox.json"].append({"targets": [t["address"]], "labels": labels})
        elif t["kind"] == "ipmi":
            ipmi[key] = {"user": t.get("username") or "", "pass": t.get("secret") or "",
                         "driver": "LAN_2_0", "privilege": o.get("privilege", "user"), "timeout": 10000,
                         "collectors": ["bmc", "ipmi", "chassis", "dcmi", "sel"]}
            labels["__param_module"] = key
            sd["ipmi.json"].append({"targets": [t["address"]], "labels": labels})
        elif t["kind"] == "redfish":
            redfish[t["address"]] = {"username": t.get("username") or "", "password": t.get("secret") or ""}
            sd["redfish.json"].append({"targets": [t["address"]], "labels": labels})
        elif t["kind"] == "proxmox":
            pve[key] = {"user": t.get("username") or "", "token_name": o.get("token_name") or "",
                        "token_value": t.get("secret") or "", "verify_ssl": bool(o.get("verify_tls", True))}
            labels["__param_module"] = key
            sd["proxmox.json"].append({"targets": [t["address"]], "labels": labels})
        elif t["kind"] == "scrape":
            labels.update({"__scheme__": o.get("scheme") or "http",
                           "__metrics_path__": o.get("path") or "/metrics"})
            labels.update({f"__param_{k}": v for k, v in (o.get("params") or {}).items()})
            verify = o.get("verify_tls", True) or o.get("scheme") != "https"
            sd[SCRAPE_FILES[0] if verify else SCRAPE_FILES[1]].append(
                {"targets": [t["address"]], "labels": labels})
    files: Dict[str, Any] = dict(sd)
    files["snmp-auths.yml"] = {"auths": auths}
    files["ipmi.yml"] = {"modules": ipmi or {"default": {"driver": "LAN_2_0", "privilege": "user"}}}
    files["idrac.yml"] = {"address": "0.0.0.0", "port": 9348, "timeout": 10,
                          "hosts": redfish, "metrics": {"all": {"enabled": True}}}
    # An empty pve.yml stops the exporter; an unused module keeps it up.
    files["pve.yml"] = pve or {"unused": {"user": "none@pve", "token_name": "none", "token_value": "none"}}
    return files


def write_files(directory: Optional[Path] = None) -> Tuple[bool, str]:
    """Write every file atomically. (written, sentence when not)."""
    where = Path(directory) if directory else targets_dir()
    try:
        files = render(_with_secrets())
    except Exception:  # noqa: BLE001 — no table yet: nothing to poll
        logger.debug("telemetry targets unreadable", exc_info=True)
        files = render([])
    try:
        where.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            tmp = where / f".{name}.tmp"
            # JSON is YAML; every collector's loader reads it.
            tmp.write_text(json.dumps(content, indent=1, sort_keys=True), encoding="utf-8")
            # The collectors run as other users in their own containers.
            os.chmod(tmp, 0o644)
            os.replace(tmp, where / name)
    except OSError as exc:
        logger.warning("telemetry: cannot write %s: %s", where, exc)
        return False, (f"Pantheon could not write {where} ({exc.__class__.__name__}). It must be "
                       "writable by Pantheon and is mounted read-only into the collectors.")
    return True, ""


async def reload_collectors() -> Dict[str, str]:
    """Ask the collectors that read credentials to reread them. {name:
    "reloaded" | "not running"}; a collector that is not up reads its file
    when it starts."""
    import httpx
    from src import paced_http

    async def one(name: str, path: str) -> Tuple[str, str]:
        url = f"http://{collector(name)}{path}"
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                r = await paced_http.request("POST", url, client=client)
            return name, "reloaded" if r.status_code < 300 else f"answered {r.status_code}"
        except Exception:  # noqa: BLE001 — a stopped collector is a normal case
            return name, "not running"

    results = await asyncio.gather(*[one(n, p) for n, p in _RELOAD.items()])
    return dict(results)


async def apply() -> Dict[str, Any]:
    """Write the files, then reload. What the admin is told."""
    ok, problem = await asyncio.to_thread(write_files)
    if not ok:
        return {"written": False, "problem": problem}
    return {"written": True, "collectors": await reload_collectors()}


async def status() -> Dict[str, Dict[str, Any]]:
    """{device name: {"health", "last_error", "last_scrape"}} from the store's
    own view of its scrape targets; empty when the store does not answer."""
    from src import telemetry_sources as T
    try:
        data = await T.ask(dict(T.bundled_source(), secret=""), "targets", {"state": "active"})
    except T.TelemetryError:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for t in (data or {}).get("activeTargets") or []:
        name = (t.get("labels") or {}).get("instance")
        if name and (t.get("labels") or {}).get("pantheon_kind"):
            out[name] = {"health": t.get("health") or "unknown", "last_error": t.get("lastError") or "",
                         "last_scrape": t.get("lastScrape") or ""}
    return out
