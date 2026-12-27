# HIPAA-ready controls in Pantheon

Pantheon has controls that help an operator meet the technical safeguards of
the HIPAA Security Rule (45 CFR 164.312) for chats that hold protected health
information. **Pantheon is not "HIPAA compliant" on its own, and nothing in
this document says it is.** Compliance depends on the operator: business
associate agreements with every cloud model provider used, TLS in front of
the server, host and backup security, written policies, workforce training
and a risk analysis. Product copy says "HIPAA-ready controls" and nothing
stronger.

The controls below apply to a chat that carries a sensitivity label such as
**Health**. Every label offers the same controls, and an admin sets each one
per label under **Settings → Sensitivity labels**.

## 164.312(a) Access control

- **Unique accounts.** Every person signs in with their own account; chats,
  tags and labels belong to one owner, and no other user can open them.
- **Encryption at rest.** A labeled chat's messages, tags and tag history are
  stored as AES-256-GCM ciphertext. Each chat has its own data key, wrapped by
  a key per owner and label, wrapped in turn by the label's key-encryption key
  (KEK). A chat with several labels needs every one of its keys to open.
- **Where the KEK lives** is set per label. *Simple* derives it from the
  server's app key, which sits beside the data (the panel says so). *Strict*
  reads it from a file or environment variable outside the data volume. A
  strict label stays off until an admin has downloaded its **recovery copy**
  and typed its fingerprint back, because a lost strict key with no copy means
  that label's chats can never be opened again.
- **Key health.** At startup and every hour Pantheon checks each strict key.
  If one goes missing, or is not the key the data was sealed with, its label
  is **locked**: chats still list, sends and reads are refused with the
  reason, retention purges wait, and the label audit records `key_missing`.
  Everything resumes, with a `key_restored` row, when the key is back.
- **Kept apart.** A labeled chat is never written into shared memory, skills,
  the search index or the meaning-search index, and tools that read other
  chats skip it.
- **Raising and lowering.** The chat's owner, or the model, may add a label at
  any time. Adding one re-encrypts the chat with a new key, removes its search
  and meaning-search entries, and moves the shared memories it produced into a
  sealed quarantine only its owner can read or delete. Only the owner can take
  a label off, in their own browser, after typing the label's name; an API
  token, an agent or the model cannot. A model's attempt to remove a label is
  refused and audited.
- **Model locality.** Each label sets which models may see the chat: any
  model with notice, only cloud providers with a BAA on file, or local models
  only. A refused model is refused before anything leaves the server.
- **Separate storage.** Any label can be set to air-gapped. A chat with an
  air-gapped label keeps its messages in a database of its own, one per set of
  labels (`data/labels/`, or a path or Postgres schema the admin names), never
  in the main database. Adding such a label moves the chat there and removes
  every copy from the main database. An air-gapped chat cannot be exported or
  shared, and its model gets no tool that reaches outside the server. Its
  label-private memory, off unless every label on the chat switches it on,
  recalls only from chats whose labels are the same or fewer (no read up), and
  what it learns is kept under the chat's full set (no write down). Each
  compartment is backed up nightly, apart from the main backup, with its
  wrapped keys; the panel's **Restore check** restores the newest backup into
  a scratch folder, opens a sample of messages with the backup's own keys and
  verifies the audit chain. Not yet covered: files and images uploaded to
  such a chat still sit in the main upload folder, and the chat's name stays
  in the main database's chat list.

## 164.312(b) Audit controls

- Every create, open, send, export, label raise or lowering, quarantine
  deletion, cloud send, refused send, retention purge, key rotation, key loss
  or return, recovery-copy download and admin wipe touching a labeled chat is
  one row of the **label audit**: who or what did it, the chat's labels and
  never the message text.
- Rows are kept for the longest audit retention of their labels (six years by
  default, matching the documentation-retention period of 164.316(b)(2)).
- Admins can filter the audit and download it as CSV from the panel.
- Beyond labeled chats, sign-ins, every change an admin makes (settings
  named key by key), and groups and shares are recorded too, admin changes
  and shares for six years. Sign-ins follow the usage window, 90 days unless
  you set it: set *Sign-ins and access changes* in Settings, System to 2190
  or 0 for six years or for ever.
- All of it can be sent to a SIEM as it happens ([audit-trail.md](audit-trail.md)).
- Reads of chats, documents and memories without a label are not recorded.

## 164.312(c) Integrity

- AES-GCM authenticates every sealed message with the chat id, message id and
  label set bound in, so a changed, swapped or moved message fails to open
  rather than reading wrong.
- The label audit and the three other audit trails are hash-chained: each row
  carries the hash of the one before it, and the chain check says where an
  edit or deletion broke the chain. A copy sent to a SIEM is what shows a
  chain that somebody with the whole database made again.

## 164.312(d) Person or entity authentication

- Pantheon's own accounts and API tokens authenticate every request.
- Two-factor secrets and backup codes are sealed with the data key, a session
  is kept only as the digest of its token, and a two-factor code signs in once.
- An API token has an end date, 90 days unless its maker says otherwise, and
  an admin can cap how long a new one may last (Settings > System). Tokens made
  before end dates existed keep none until someone gives them one.
- Taking a label off needs an interactive browser session and a typed
  confirmation; API tokens are refused.
- Multi-factor sign-in and single sign-on are the operator's choice. Pantheon
  has the switches for both, and both start off: Admin > Users > Registration
  can require a second factor for everyone, and Admin > Users > Single sign-on
  connects an OIDC or SAML identity provider. Sign-on does not skip an
  account's second factor unless the admin says the provider checks one.

## 164.312(a)(2)(iii) Automatic logoff

- A browser nobody has clicked, typed or scrolled in goes back to the sign-in
  page, for every chat and not only labeled ones. The limit is a day until an
  admin sets it, in Admin > Users > Registration, from 15 minutes up. For PHI
  on shared screens, set 15 minutes.
- The server ends the session, so closing the page or stopping its scripts
  does not keep it. Work already running, such as an agent's task, carries on.
- A session lasts seven days at most, however busy it is.

## 164.312(e) Transmission security

- Pantheon does not terminate TLS itself; put it behind a TLS reverse proxy.
  Set the proxy for post-quantum key exchange too (see below).
- Before the first message of a labeled chat goes to a cloud model provider,
  its owner sees a notice naming the provider and whether a BAA is on file,
  and their answer is kept per chat and provider and audited. Every reply in a
  labeled chat shows whether it was answered locally or by which cloud
  provider.

Speech uses the originating chat's read access, labels and locality policy. A queued
sentence keeps that origin even if another chat is opened. A provider that cannot
satisfy the policy is refused; choose a local voice in Settings → Conversation.
Browser speech for a restricted chat requires a device-local voice. Labeled speech
is not read from or written to the disk speech cache, and speech responses are
served with `Cache-Control: no-store`. Unread stream tickets expire after one minute.
Direct speech API callers should provide `session_id`; requests without provenance
stay local. Settings previews are explicit requests by a signed-in person.

## Post-quantum readiness

The worry is someone recording traffic or copying the data folder today and
decrypting it once a quantum computer can. Key exchange and short symmetric
keys are what that breaks, so those are what moved:

- **Backups** are sealed with AES-256-GCM under a key scrypt derives from a
  passphrase. Tarballs made before that are not, so make a new one and destroy
  them.
- **Saved secrets** (provider keys, mail and git passwords, tokens, vault
  items, webhook secrets, two-factor secrets) are sealed with AES-256-GCM. Values saved before are
  AES-128 (Fernet) and still open; **Admin → Keys → Rotate keys** seals them
  again, and the Keys card counts any left.
- **Labeled chats** were already AES-256-GCM with 256-bit keys, all wrapped by
  symmetric keys. A strict label's key under 32 bytes is flagged short.
- **Pantheon's own connections** (cloud models, mail, CalDAV, sign-on,
  webhooks, telemetry, a remote workstation) offer the hybrid group
  X25519MLKEM768 (ML-KEM-768 with X25519) whenever Python's OpenSSL is 3.5 or
  later, which the Docker image is. A server that does not support it gets
  X25519. Admin → Keys says which applies to your install; a native install on
  an older OpenSSL (Ubuntu 24.04's system Python, for one) is classical only.
- **A remote workstation** needs OpenSSL 3.5 on its own machine too; the
  installer says whether it has it, and the link is TLS 1.3 only.
- **Your reverse proxy** decides what browsers get. Caddy 2.10 and later,
  and Traefik built with Go 1.24 or later, offer X25519MLKEM768 by default.
  nginx and HAProxy need to be built on OpenSSL 3.5; leave nginx's
  `ssl_ecdh_curve` at `auto`, or list the group first
  (`ssl_ecdh_curve X25519MLKEM768:X25519:prime256v1;`). Current Chrome, Edge,
  Firefox and Safari offer it.
- **Notifications about a labeled chat**, its snapshot or a labeled Apollo
  goal reach phones and mail as one fixed sentence, and the inbox keeps the
  words. A tool approval waiting in a labeled chat names the tool and nothing
  it would do. Web Push seals its payload with P-256 (the push standard every
  browser implements has no post-quantum option), and mail crosses servers you
  did not choose, so neither carries a labeled chat's words.

Not post-quantum yet, because the standards or the other side are not:
certificates and other signatures (a signature cannot be recorded now and
broken later), the Web Push payloads of unlabeled notifications, and SMTP or
IMAP to a mail server that does not offer ML-KEM.

## Retention and disposal

- Each label may set a purge window (delete after this many days without
  activity) and a minimum hold (never delete before this age). For a chat with
  several labels the shortest window and the longest hold apply, and the hold
  always wins; a conflict is flagged in the panel and the audit.
- A purge deletes the chat and destroys its data key, so every copy of it,
  backups included, stops opening. The panel shows a dry run before anything
  is deleted, and each purge is audited by label set with a count.

## Not covered by these controls

- Business associate agreements, TLS, host hardening, backups, policies and
  training, which are the operator's.
- **Confidential** and **Trade Secret** are company confidentiality labels,
  not HIPAA controls. Both ship air-gapped: their chats live in a separate
  database of their own (see Separate storage above).
