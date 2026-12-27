# The audit trail

What Pantheon records about who did what, how you can tell nobody changed the
record, and how to send it to a SIEM. Everything here is in **Settings, Audit
trail**, for admins.

## What is recorded

| Trail | What is in it | Kept |
|---|---|---|
| Sign-ins and accounts | Every sign-in and failed sign-in, accounts made, renamed and deleted, roles, privileges, two-factor and single sign-on changes, key rotations | As long as usage records, 90 days unless you set it (Settings, System; `0` keeps them for ever) |
| Admin changes | Every request that changes something and stood behind an admin gate, whether it was let through or refused; every settings save, naming each setting that changed; every admin tool an assistant ran | 6 years |
| Groups and shares | Groups, members, shares given, changed and ended, and what was done on a registered host | 6 years |
| Labeled chats | Every open, send, export, label change and purge of a chat with a sensitivity label | The label's own retention, 6 years by default |

Admin changes are recorded where the request is checked, not route by route: a
route is covered because it asks for an admin. A row says who, what, whether it
worked, whether it came from a browser, an API token or the person's assistant,
and the address it came from.

**What is never in it:** what anybody wrote, the body of a request, a password,
a token or a key. A settings row shows the old and new value only when the
setting is a switch, a number or a choice from a short list. A web address, a
prompt or a key is named and not shown.

**What is not recorded:** reading a chat, a document or a memory that has no
sensitivity label. If who opened what matters for a chat, put a label on it.

## How you know it was not changed

Each row holds the hash of the row before it and its own (SHA-256). Editing a
row, or taking one out of the middle, breaks the chain at that point, and the
page says where.

Three things change rows honestly, and the check knows them:

- **Rows from before this version** in the sign-in trail have no hash. They stay
  as they are, and the page says how many it cannot vouch for.
- **An erased account.** Deleting a person takes their name, address and details
  out of their sign-in rows. What stays is that a sign-in happened, when, and
  whether it worked. A later row in the same chain names each row this was done
  to; a row blanked any other way is a break.
- **Retention** removes the oldest rows only.

**What a chain cannot do.** Somebody who can write the whole database can work
out every hash again after changing a row. Nobody inside one machine can prove
otherwise. A copy they cannot reach does, which is what the next part is for.

## Sending it to a SIEM

Nothing is sent until you add a destination, and no address is filled in.

1. Settings, Audit trail, **Send it to a SIEM or log server**.
2. Pick the kind, type the address, and the token if it needs one.
3. **Send a test event.** It shows what the far end answered, word for word.
4. **Start sending.**

| Kind | For | How Pantheon knows it arrived |
|---|---|---|
| Syslog, RFC 5424 over TLS, TCP or UDP, as JSON or CEF | Wazuh, Graylog, QRadar, ArcSight, rsyslog, syslog-ng, Security Onion, Microsoft Sentinel's forwarder | TLS and TCP: the server reads to the end and closes its side. UDP: it does not, and rows can be lost |
| Splunk HTTP Event Collector | Splunk | The collector's answer, and the indexer's if acknowledgment is on for the token |
| Elasticsearch or OpenSearch | Elastic Security, Kibana, OpenSearch Dashboards | Each row's own answer. Sent twice, a row is kept once |
| OpenTelemetry logs over HTTP | Any collector, Grafana Loki, the Datadog agent | The collector's answer |
| HTTPS POST of JSON lines | Anything else | Any 2xx answer |

Rows go out within a few seconds, in order. When the far end is down they wait
in Pantheon's database and it is tried again, after 5 seconds and then less
often, up to every 5 minutes. A restart picks up where it stopped. Retention
does not remove a row that a destination has not taken yet. If a destination
has refused for 15 minutes, the health page (Settings, System) says so.

A row can arrive twice, after a cut connection for example. `row_hash` is the
same both times.

**Encryption.** Use TLS or `https://`. The certificate is always checked. If the
server's is signed by your own authority, paste that authority's certificate
into the form. Where both ends have OpenSSL 3.5 or later, the key exchange is
post-quantum (X25519MLKEM768). Certificates for signing in to the log server
(mutual TLS) are not supported yet.

**Who can change it.** An admin, signed in themselves. Not their assistant and
not an API token, so a page the assistant read cannot turn the forwarding off.
Adding, changing and removing a destination are rows in the trail.

**Copies you sent are yours to erase.** Deleting a person here does not reach
into a SIEM.

### What a record looks like

```json
{"product": "Pantheon", "version": "0.2.0", "id": 4182, "kind": "auth",
 "time": "2026-12-25T07:30:31.482433Z", "action": "login", "outcome": "error",
 "actor": "ada", "subject": null, "ip": "10.0.0.9",
 "owner": "ada", "session_id": null,
 "payload": {"action": "login", "outcome": "error",
             "detail": {"ip": "10.0.0.9", "reason": "invalid_credentials"},
             "prev_hash": "af62dc69…"},
 "prev_hash": "af62dc69…", "row_hash": "d41dd3e1…"}
```

`kind` is `auth`, `admin_audit`, `access_audit` or `label_audit`; `outcome` is
`ok`, `error` or `refused`. A test event has kind `test`.

### Wazuh

Wazuh's own listener reads lines and takes no TLS. On the manager, in
`/var/ossec/etc/ossec.conf`:

```xml
<remote>
  <connection>syslog</connection>
  <port>514</port>
  <protocol>tcp</protocol>
  <allowed-ips>192.168.1.0/24</allowed-ips>
</remote>
```

`/var/ossec/etc/decoders/pantheon.xml`:

```xml
<decoder name="pantheon">
  <prematch> Pantheon - \w+ - </prematch>
  <plugin_decoder offset="after_prematch">JSON_Decoder</plugin_decoder>
</decoder>
```

`/var/ossec/etc/rules/pantheon.xml`:

```xml
<group name="pantheon,">
  <rule id="100700" level="3">
    <decoded_as>pantheon</decoded_as>
    <description>Pantheon: $(action) by $(actor)</description>
  </rule>
  <rule id="100701" level="5">
    <if_sid>100700</if_sid>
    <action>login</action>
    <field name="outcome">^error$</field>
    <description>Pantheon: failed sign-in as $(actor) from $(ip)</description>
  </rule>
  <rule id="100702" level="10" frequency="8" timeframe="120">
    <if_matched_sid>100701</if_matched_sid>
    <same_field>ip</same_field>
    <description>Pantheon: many failed sign-ins from $(ip)</description>
  </rule>
  <rule id="100703" level="7">
    <if_sid>100700</if_sid>
    <field name="outcome">^refused$</field>
    <description>Pantheon: $(actor) was refused $(action)</description>
  </rule>
</group>
```

Restart the manager. In Pantheon: **Syslog**, over **TCP**, as **JSON**,
messages told apart by **A new line**, address `wazuh.lan:514`.

That hop is not encrypted. If it leaves a network you trust, send to rsyslog or
syslog-ng over TLS on the Wazuh machine and have it write the file Wazuh reads.

### rsyslog over TLS

With `rsyslog-openssl` installed:

```
global(DefaultNetstreamDriverCAFile="/etc/rsyslog.d/tls/ca.pem"
       DefaultNetstreamDriverCertFile="/etc/rsyslog.d/tls/cert.pem"
       DefaultNetstreamDriverKeyFile="/etc/rsyslog.d/tls/key.pem"
       maxMessageSize="64k")
module(load="imtcp" StreamDriver.Name="ossl" StreamDriver.Mode="1" StreamDriver.Authmode="anon")
input(type="imtcp" port="6514" ruleset="pantheon")
template(name="json" type="string" string="%msg%\n")
ruleset(name="pantheon") { action(type="omfile" file="/var/log/pantheon-audit.jsonl" template="json") }
```

In Pantheon: **Syslog**, over **TLS**, told apart by **Their length**, address
`logs.lan:6514`, and paste `ca.pem`.

### Splunk

Settings, Data inputs, HTTP Event Collector, New Token. Any source type works;
Pantheon sends `pantheon:audit`. In Pantheon: **Splunk HTTP Event Collector**,
address `https://splunk.lan:8088`, and the token. Give an index only if the
token may write to it. Then, for example:

```
sourcetype="pantheon:audit" action=login outcome=error | stats count by ip, actor
```

### Elasticsearch and OpenSearch

Make an API key that may `create_doc` and `auto_configure` on `pantheon-audit*`
and paste its encoded form. Rows are written to `pantheon-audit` with
`@timestamp`, `event.action`, `event.outcome`, `user.name` and `source.address`
filled in, and everything else under `pantheon.`.

### Checking the copy

With the records exported from the SIEM as JSON lines (a syslog file works as
it is):

```bash
python scripts/verify_audit_copy.py copy.jsonl
docker compose exec -T pantheon python scripts/verify_audit_copy.py - --against-this-install < copy.jsonl
```

The first checks every hash in the copy. The second also compares it with this
Pantheon's database and names every row that is not here as it was sent.
