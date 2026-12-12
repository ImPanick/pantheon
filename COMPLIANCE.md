# Compliance

Pantheon is a private, self-hosted platform. It runs on hardware you own, it's built so local models can run flat out, and cloud model providers are optional. That shapes everything on this page: your data stays on your machines unless you point a chat at a cloud model, and every framework below ends up being about the organization running Pantheon, not about the code alone.

So this page doesn't say Pantheon is certified, compliant or attested to anything. Software can't be. HIPAA has no certification at all. A SOC 2 Type 2 report is an auditor's opinion on an organization's controls over a period of months. ISO 27001 certifies a management system, not a product. What software can do is give the people running it the controls those audits look for, and say plainly where it doesn't.

That's what this page is: every privacy and security control in Pantheon, where it lives in the code, which criteria it maps to, and what's still missing. The badges in the README say **controls mapped** and link here. A framework's badge moves to **aligned** once the gaps listed under it are closed, and not before.

Checked against `dev` at `bf0fb30` on 2026-12-09. The HIPAA detail for labeled chats lives in [docs/hipaa-ready.md](docs/hipaa-ready.md) and isn't repeated here.

## Which frameworks apply to what

| Framework | Who it applies to | What this page can say |
|---|---|---|
| SOC 2 Type 2 (2017 Trust Services Criteria) | The organization running Pantheon. An auditor tests its controls over 3 to 12 months. | Controls mapped. Gaps open. |
| HIPAA Security Rule (45 CFR 164) | Covered entities and business associates. | Technical safeguards mapped for labeled chats. Gaps open. |
| GDPR | Controllers and processors of personal data of people in the EU. | Controls mapped. Data subject rights have gaps. |
| CCPA / CPRA | Businesses over California's thresholds. | Same software features as GDPR's rights, and the same gaps. |
| ISO/IEC 27001:2022 | An organization's information security management system. | Annex A technical controls mapped. |
| ISO/IEC 27701 | An organization's privacy extension to 27001. | Covered by the GDPR and 27001 columns. No separate claim. |
| NIST SP 800-171 r2 and CMMC Level 2 | Contractors handling Controlled Unclassified Information. Pantheon would be an in-scope asset in their environment. | Requirement families mapped. Gaps open, some of them blocking (3.5.3, 3.13.11). |
| NIST CSF 2.0 | Any organization, voluntary. | Reached through the 27001 and 800-171 mappings. No separate claim. |
| NIST SP 800-53 r5 | Federal systems. | Not mapped directly. 800-171 is derived from it. |
| FedRAMP | Cloud services sold to federal agencies. | Doesn't apply. Self-hosted software isn't a cloud service offering. It would only matter if someone sold Pantheon as a hosted service. |
| FIPS 140-3 | Cryptographic modules. | Not claimed. See gap G17. |
| NIST AI RMF 1.0 | Any organization using AI, voluntary. | Mapped at the function level. |
| ISO/IEC 42001 | An organization's AI management system. | Nothing for software to certify. The AI controls below are evidence an operator can use. |
| CIS Docker Benchmark | The host and its containers. | Partly met by the shipped images. Run `docker-bench-security` on your own host for the real answer. |
| OWASP ASVS 5.0 | The application itself. | Not assessed yet. It's the one standard here that grades the software directly, so it's the best next step. |
| OpenSSF Best Practices and Scorecard | The open source project. | Not applied yet. Both give an earned, verifiable badge. |

## What Pantheon gives you

Each control has an ID so the framework sections and the gap list can point at it. "Partial" means the control helps but doesn't meet the criterion alone.

| ID | Control | Where it lives | SOC 2 | HIPAA | GDPR | ISO 27001 Annex A | NIST 800-171 r2 |
|---|---|---|---|---|---|---|---|
| C1 | There is always authentication. No switch turns it off, and the old bypass variables are ignored. | `app.py` (`AuthMiddleware`), `core/middleware.py`, `tests/test_there_is_always_authentication.py` | CC6.1 | 164.312(d) | 32(1)(b) | 8.5 | 3.5.2 |
| C2 | One account per person, bcrypt password hashes, reserved names that can't be registered. | `core/auth.py` | CC6.1 | 164.312(a)(2)(i), 164.308(a)(5)(ii)(D) | 32 | 5.17, 8.5 | 3.5.1, 3.5.10 |
| C3 | TOTP second factor with eight single-use backup codes, checked before a session is issued. Optional per person. | `core/auth.py` (`totp_*`), `routes/auth_routes.py` | CC6.1 | 164.312(d) | 32 | 8.5 | 3.5.3 (partial) |
| C4 | Rate limits on sign-in, sign-up and first-run setup, changeable without a restart. | `routes/auth_routes.py`, `src/rate_limiter.py` | CC6.1 | 164.308(a)(5)(ii)(C) (partial) | 32 | 8.5 | 3.1.8 (partial) |
| C5 | Roles and per-person privileges. Shell, files, mail, MCP, tokens, vault and settings are admin-only by default. The last admin can't be removed. A tool switched off for a person is hidden and its routes refused. Making a group of people is admin-only unless a role or a person is given *Create groups* (`B2553`); inside a group, owners, managers and members each do only what their role allows, and a group is not there for anyone outside it but admins. A board, design or note is shared as viewer, commenter, editor or manager, to a person or a group, and someone it isn't shared with gets "not found" (`B2554`). | `core/auth.py` (`DEFAULT_PRIVILEGES`), `src/roles.py`, `src/groups.py`, `src/access.py`, `src/tool_security.py`, `src/tool_execution.py`, `src/tool_privileges.py`, `THREAT_MODEL.md` | CC6.2, CC6.3 | 164.312(a)(1), 164.308(a)(4) | 25, 32 | 5.15, 5.18, 8.2 | 3.1.1, 3.1.2, 3.1.5, 3.1.7 |
| C6 | Session cookie is HttpOnly, SameSite=Lax and Secure behind TLS. Deleting a person revokes their sessions and API tokens, and a session whose account is gone stops working on its next request. | `core/auth.py`, `routes/auth_routes.py` | CC6.2 | 164.312(a)(1) | 32 | 5.18, 8.5 | 3.1.1 |
| C7 | API tokens are bcrypt-hashed, scoped (17 scopes in `ALLOWED_SCOPES`, read and write split), revocable, and record when they were last used. | `routes/api_token_routes.py`, `core/api_tokens.py` | CC6.1, CC6.3 | 164.312(d) | 32 | 5.17, 8.5 | 3.1.2, 3.5.10 |
| C8 | Every row of personal data carries its owner and every query filters on it. A row that can be shared carries its owner's permanent account id as well as the name, and the checks read the id first, so a renamed person keeps their work and a new account with an old name opens none of it (`B2551`). Shares of boards, designs and notes are filed by account id alone (`B2554`). Desktop and Android VMs can be one per person, and Android runs only on the per-person VM backend. | `core/database.py`, `core/session_manager.py`, `src/owner_ids.py`, `src/access.py`, `src/workstation_access.py`, `docs/deployment.md`, `THREAT_MODEL.md` | CC6.1 | 164.312(a)(1) | 25, 32(1)(b) | 8.3, 8.22 | 3.1.1, 3.13.4 |
| C9 | Provider keys and mail passwords are encrypted at rest with a key in `data/.app_key`, mode 0600. | `src/secret_storage.py`, `src/api_key_manager.py` | CC6.1, C1.1 | 164.312(a)(2)(iv) | 32(1)(a) | 8.24 | 3.13.16 (partial) |
| C10 | A vault per person with its own key. Revealing or exporting asks for the password again, only a person (never a token or an agent) can do it, and the export is sealed with scrypt and AES-256-GCM. | `src/vault.py`, `src/vault_transfer.py`, `routes/vault_mine_routes.py` | CC6.1, C1.1 | 164.312(a)(2)(iv), 164.312(d) | 32(1)(a) | 5.17, 8.24 | 3.13.16 |
| C11 | Sensitivity labels: Health, Legal, Financial, Confidential and Trade Secret. The strictest label wins. A labeled chat is sealed with AES-256-GCM under its own key, with a simple or strict key per label. A strict key that goes missing locks the label instead of losing data. A label is never written into shared memory, skills or search. Only the owner can take a label off, in their own browser. | `src/label_policy.py`, `src/label_crypto.py`, `src/label_key_health.py`, `src/chat_labels.py`, `docs/hipaa-ready.md` | CC6.1, CC6.7, C1.1 | 164.312(a)(2)(iv), 164.312(c)(1), 164.312(c)(2) | 9, 25, 32(1)(a) | 5.12, 5.13, 8.12, 8.24 | 3.1.3, 3.13.16 |
| C12 | Air-gapped labels keep their chats in a database of their own, per label set. Label memory never reads up or writes down. | `core/label_stores.py`, `src/label_memory.py` | CC6.1, C1.1 | 164.312(a)(1) | 25, 32 | 8.3, 8.12 | 3.1.3 |
| C13 | Model locality per label: local only, cloud providers with a BAA on file, or any provider with notice. A refused model is stopped before anything leaves the server. The first send to each cloud provider shows a notice and the answer is recorded. | `src/route_locality.py`, `src/chat_disclosures.py` | CC6.7, C1.1, P6.1 | 164.308(b) (supports), 164.312(e)(1) | 28, 44 to 49 (supports) | 5.14, 5.34 | 3.1.3 |
| C14 | Label audit: one row per create, open, send, export, label change, purge, key event and admin wipe, never the message text. Hash-chained with a chain check, kept six years by default, downloadable as CSV. | `src/events.py` (`record_label_audit`, `verify_label_audit`), `src/label_policy.py`, `routes/label_routes.py` | CC4.1, CC7.2 | 164.312(b), 164.312(c)(1), 164.316(b)(2) | 5(2), 30 (supports) | 5.33, 8.15 | 3.3.1, 3.3.2, 3.3.8 |
| C15 | Auth events: sign-ins, failures, sign-ups, profile changes (which fields, and any change to who can see them, never the values), changes to the profile rules, user, role, privilege and admin changes, deletions. Kept for a window the operator sets. | `src/events.py` (`record_auth_event`), `routes/auth_routes.py`, `routes/diagnostics_routes.py` | CC6.2, CC7.2 | 164.308(a)(1)(ii)(D), 164.308(a)(5)(ii)(C), 164.312(b) | 5(2) | 8.15, 8.16 | 3.3.1, 3.3.2 |
| C16 | Retention for labeled chats: a purge window and a minimum hold, the hold always wins, a dry run before anything goes. A purge destroys the chat's key, so backups of it stop opening too. | `src/label_retention.py` | C1.2, P4.2, P4.3 | 164.316(b)(2) | 5(1)(e), 17 (partial) | 8.10 | 3.8.3 (partial) |
| C17 | Nobody mode keeps nothing: no transcript, no memory, no gallery, no speech cache, no log line, and the agent can't reach any tool that writes. | `src/nobody_mode.py`, `tests/test_nobody_mode_keeps_nothing.py` | P3.1 | | 5(1)(c), 25(2) | 5.34, 8.10 | |
| C18 | Exports a person can run: any chat in full (Markdown, text, JSON or HTML, reasoning and tool calls included), documents as a zip, contacts, calendars and their vault. | `routes/session_routes.py`, `routes/document/document_routes.py`, `routes/contacts/contacts_routes.py`, `routes/calendar_routes.py`, `routes/vault_mine_routes.py` | P5.1 (partial) | | 15, 20 (partial) | 5.34 | |
| C19 | Outbound requests go through one SSRF guard: one DNS resolution per hop, pinned, with body budgets. Mail connections can't be aimed at the box or the LAN by someone without the privilege. | `src/outbound_fetch.py`, `src/url_security.py`, `src/mail_reach.py` | CC6.6 | | 32(1)(b) | 8.20, 8.23 | 3.13.1, 3.13.6 |
| C20 | Security headers: HSTS behind TLS, a Content-Security-Policy per page type, frame-ancestors, nosniff, no-referrer. | `core/middleware.py` | CC6.6, CC6.7 | 164.312(e)(1) (partial) | 32 | 8.26 | 3.13.8 (partial) |
| C21 | Secrets stay out of logs, metrics and the settings non-admins can read. | `core/log_safety.py`, `src/settings_scrub.py`, `src/events.py` | CC6.1, C1.1 | 164.312(a)(1) | 32 | 8.11, 8.12, 8.15 | |
| C22 | Nothing phones home. Telemetry stays on the machine unless the operator points an exporter somewhere. | `src/otlp_export.py`, `src/metrics_export.py`, Law 16 in `.pantheon/AGENTS.md` | C1.1, P6.1 | | 5(1)(c), 25 | 5.34 | 3.1.3 |
| C23 | Security CI: gitleaks, actionlint and zizmor, dependency review, pip-audit with a written register of accepted risks, hadolint and Trivy, CodeQL. | `.github/workflows/`, `docs/security-ci.md` | CC7.1, CC8.1 | | 25, 32(1)(d) | 8.8, 8.25, 8.28, 8.29 | 3.11.2, 3.14.1 |
| C24 | A vulnerability reporting policy and a threat model that lists its own open gaps. | `SECURITY.md`, `THREAT_MODEL.md` | CC2.3, CC3.2 | 164.308(a)(1)(ii)(A) (supports) | 32(1)(d), 35 (supports) | 8.8 | 3.11.1 (supports) |
| C25 | The app container drops root through gosu, and the compose services drop capabilities and get no Docker socket unless they need it. | `Dockerfile`, `docker-compose.yml` | CC6.8 | | 32 | 8.9 | 3.4.6, 3.4.7 |
| C26 | Backup, verify and restore from the command line. Label compartments are backed up nightly on their own, with a restore check that opens a sample with the backup's own keys. | `scripts/pantheon-backup`, `docs/backup-restore.md`, `core/label_stores.py` | A1.2, A1.3 | 164.308(a)(7)(ii)(A), (B), (D), 164.310(d)(2)(iv) | 32(1)(c) | 8.13 | 3.8.9 (partial) |
| C27 | Prompt-injection hardening and human oversight: untrusted content is wrapped before a model sees it, risky steps stop for approval, and each chat is Manual approve or Auto. | `src/prompt_security.py`, `src/tool_approvals.py`, `src/approval_mode.py`, `src/tool_capabilities.py` | CC7.2 (partial) | | 22 (supports), 25 | 8.28 | |
| C28 | Every account has a permanent id that is never reused, and sessions are bound to it. Removing a person, by an admin or by themselves, erases everything filed under them; a name with anything left is held until an admin erases the rest. A rename, an erasure and an export follow a person onto other people's boards and designs: an erasure ends every share given to them or by them, the export lists them in `grants.json` (`B2554`), and what they wrote there stays under "Former member" (`B2550`). Their group memberships end, a group they alone ran passes to its longest-standing member, and the export lists every group they were in (`B2553`). Their inbox and how they chose to hear from it go with them, and the export lists both in `notifications.json` (`B2555`). The cards they watched go with them; what a group's budget spent for them stays, as a ledger does, under "Former member", and the export lists both in `board_watching.json` and `group_spend.json` (`B2556`). Each person can download one zip of everything of theirs. Files an upgrade replaces are kept as retired copies under `data/retired/`, purged only by an admin. | `core/auth.py`, `src/account_data.py`, `src/retired_stores.py`, `routes/auth_routes.py`, `tests/test_deleted_account_data_is_never_inherited.py`, `tests/test_a_person_is_followed_onto_other_peoples_boards_and_designs.py`, `tests/test_people_work_together_in_groups.py`, `tests/test_people_hear_when_named_or_shared.py`, `tests/test_boards_are_shared_with_groups_and_watched.py` | CC6.2, P4.3, P5.1, C1.2 | 164.308(a)(3)(ii)(C) | 15, 17, 20 | 5.18, 8.10 | 3.1.1 |
| C29 | Key rotation, by an admin from Admin > Keys with their password asked again. The data key in `data/.app_key` and the webhook key are replaced, every stored secret and simple-key label key is re-sealed under the new one and checked, and the old key is kept as a retired copy, never deleted by code. A stopped rotation picks up where it left off. Session and API tokens are random and signed by no key, so "Sign everyone out" is how they are replaced. | `src/key_rotation.py`, `src/secret_storage.py`, `src/label_crypto.py`, `src/api_key_manager.py`, `routes/auth_routes.py`, `tests/test_an_admin_can_rotate_the_keys.py` | CC6.1 | 164.312(a)(2)(iv) | 32(1)(a) | 8.24 | 3.13.10 |
| C30 | An admin can require a second factor for everyone (Admin > Users > Registration), off by default. With it on, a password alone opens no session: someone without an authenticator sets one up at the sign-in page and gets their backup codes there, nobody can turn their own off, and turning it on ends the sessions of everyone without one. The admin needs their own second factor first and their password again. | `core/auth.py` (`require_2fa`), `routes/auth_routes.py` (`login`, `set_require_2fa`), `static/login.html`, `tests/test_two_factor_can_be_required.py` | CC6.1 | 164.312(d) | 32(1)(b) | 5.17, 8.5 | 3.5.3 |
| C31 | Single sign-on over OIDC (code flow with PKCE) or SAML 2.0, off by default and set up in Admin > Users > Single sign-on with the admin's password. A sign-in counts only when the provider's signature checks out, it answers a request this browser started, once and in time, and the identity is linked to an account by its own person; a matching name or email never signs anyone in. Making accounts from sign-on is a separate switch, off by default. While 2FA is required, or for an account that has it, sign-on is refused unless the admin says the provider checks a second factor. The client secret is sealed with the data key. | `src/sso.py`, `routes/auth_routes.py` (`/api/auth/sso/*`), `static/js/admin.js`, `static/login.html`, `tests/test_single_sign_on_is_ready_to_connect.py` | CC6.1, CC6.2 | 164.312(d) | 32(1)(b) | 5.16, 5.17, 8.5 | 3.5.1, 3.5.2, 3.5.3 |
| C32 | Shares and the access review (`B2554`). Boards, designs and notes are shared through one table of grants: to a person or a group, by account id, with a role and an optional end date. One resolver answers who can open what: the owner, then the highest live grant to the person or to a group they are in, else "not found". A grant past its end date or revoked opens nothing. A board is shared only with a group its owner is in, and reaches that group's members as they are now; a commenter comments and changes nothing, and a card goes only to someone the board is shared with (`B2556`). Admin > Access review lists every live share, sets or clears an end date and revokes one, each logged with the admin's name; the sharing audit downloads as CSV with its chain check. Older board members and design and note shares moved over at the first start, with the old rows kept as a retired copy and `python -m src.access --restore` to put them back. | `src/access.py`, `routes/access_routes.py`, `static/js/accessReview.js`, `src/boards/service.py`, `src/design_access.py`, `src/note_access.py`, `tests/test_a_stranger_gets_not_found.py`, `tests/test_boards_are_shared_with_groups_and_watched.py` | CC6.1, CC6.2, CC6.3 | 164.308(a)(4)(ii)(B), (C), 164.312(a)(1) | 25, 32(1)(b) | 5.15, 5.18, 8.3 | 3.1.1, 3.1.2, 3.1.5 |
| C33 | Sharing audit (`B2553`, `B2554`, `B2556`). Every group made, renamed, archived or restored, and every person added, removed, leaving or given a new role, every share given, changed, given an end date or revoked, and every change to a group's monthly budget for paid models (`B2556`), is an append-only row naming who did it and to whom by name and permanent id. Rows are hash-chained so a changed or missing row shows where, kept six years like the label audit, out of the general retention window, and kept through an account's erasure. | `src/events.py` (`record_access_audit`, `verify_access_audit`), `src/groups.py`, `src/access.py`, `src/group_budget.py`, `routes/access_routes.py`, `tests/test_people_work_together_in_groups.py`, `tests/test_a_stranger_gets_not_found.py`, `tests/test_boards_are_shared_with_groups_and_watched.py` | CC6.2, CC6.3, CC7.2 | 164.312(b), 164.308(a)(3)(ii)(B), 164.308(a)(4)(ii)(C) | 5(2), 30 (supports) | 5.18, 8.15 | 3.1.7, 3.3.1, 3.3.2, 3.3.8 |

## What's missing

These are what stand between "mapped" and "aligned". Each one says whether the software has to change or whether it's the operator's job either way.

| ID | Gap | Who fixes it | Frameworks it blocks |
|---|---|---|---|
| G1 | **Closed by C28 (`B2450`).** Deleting a person removes their account and tokens but leaves every chat, memory, document and file they owned. Because data is keyed by username, a new account made later with the same name inherits all of it. Filed as `B2450`. | Software | GDPR 17, 32. SOC 2 CC6.2, C1.2, P4.3. ISO 5.18, 8.10. 800-171 3.1.1. |
| G2 | **Closed by C28 (`B2450`).** No per-person erasure. A person can't delete everything of theirs, and the admin wipes clear one kind of data for everybody at once. | Software | GDPR 17. CCPA right to delete. SOC 2 P4.3, C1.2. |
| G3 | **Closed by C28 (`B2450`).** No single export of everything a person has. `/api/export` is admin-only and leaves out chats and documents, so a person has to export chat by chat. | Software | GDPR 15, 20. CCPA right to know. SOC 2 P5.1. |
| G4 | The main backup is a plain gzip tarball, and it carries `data/.app_key` beside the database, so whoever has the backup can open every encrypted secret and every simple-key label. Strict labels and compartments aren't affected. Filed as `B2451`. | Software, and where backups are kept is the operator's | HIPAA 164.310(d)(2)(iv), 164.312(a)(2)(iv). SOC 2 A1.2, CC6.1. ISO 8.13, 8.24. 800-171 3.8.9. |
| G5 | Chats, memories and documents without a label are stored in plain text in the database. Disk encryption on the host covers this for most audits. | Operator (disk encryption), or software if it should encrypt everything | GDPR 32(1)(a). HIPAA 164.312(a)(2)(iv) if PHI lands in an unlabeled chat. 800-171 3.13.16. |
| G6 | **Closed by C30 (`B2455`) and C31 (`B2456`).** Required 2FA and single sign-on are both wired and both off until an admin turns them on. Being ready only needs the capability: an admin switch that makes a second factor required for everyone, and an OIDC or SAML connection an operator can point at their own identity provider. Turning them on is the operator's call. | Software (the switch and the connector), operator (turning them on) | 800-171 3.5.3, which CMMC Level 2 requires. SOC 2 CC6.1. HIPAA 164.312(d). |
| G7 | TOTP secrets and backup codes are stored in plain text in `data/auth.json`, browser session tokens in plain text in `data/sessions.json` (API tokens are hashed), and a TOTP code can be used twice within its window. Filed as `B2452`. | Software | 800-171 3.5.10. SOC 2 CC6.1. ISO 5.17. |
| G8 | No idle timeout or automatic logoff. A browser session lasts 7 days whether it's used or not. | Software | HIPAA 164.312(a)(2)(iii). 800-171 3.1.10, 3.1.11. SOC 2 CC6.1. |
| G9 | Sign-in limits are per IP address. There's no lockout per account. | Software | 800-171 3.1.8. |
| G10 | API tokens never expire. | Software | SOC 2 CC6.2. ISO 5.18. |
| G11 | Outside labeled chats the audit trail is thin. Auth events are pruned at 90 days by default and aren't hash-chained. Admin wipes and settings changes aren't audited. Reads of unlabeled data aren't audited. Audit rows can't be forwarded to a SIEM, since the exporters carry metrics only. | Software | SOC 2 CC7.2. HIPAA 164.312(b). ISO 8.15. 800-171 3.3.1, 3.3.8. |
| G12 | No retention setting for unlabeled chats, memories or documents. Only labeled chats and event rows have one. | Software (the setting), operator (the policy) | GDPR 5(1)(e). SOC 2 P4.2, C1.2. |
| G13 | Cookie sessions rely on SameSite=Lax. There's no CSRF token or Origin check on state-changing requests. | Software | OWASP ASVS. SOC 2 CC6.6. |
| G14 | With the workstation off, the agent's `bash` tool runs as the app's own user with no sandbox. Already listed as known gap 1 in `THREAT_MODEL.md`. | Software, or the operator keeps the workstation on | SOC 2 CC6.8. NIST AI RMF MANAGE. |
| G15 | In an air-gapped chat, uploaded files still sit in the main upload folder and the chat's name stays in the main chat list. Already listed in `docs/hipaa-ready.md`. | Software | HIPAA 164.312(a)(1). GDPR 25. |
| G16 | Releases ship no SBOM, signed images or build provenance. | Software | SOC 2 CC8.1. ISO 5.21. SLSA, NIST SSDF. |
| G17 | Cryptography runs on the standard `cryptography` package, not a FIPS 140-3 validated module, and bcrypt and scrypt aren't FIPS-approved. | Software, a large change | 800-171 3.13.11. FedRAMP. |
| G18 | No security alerting (repeated failed sign-ins, a strict key going missing) and no incident or breach runbook. | Operator mostly. Software can raise the alerts. | HIPAA 164.308(a)(6), 164.400 to 414. GDPR 33, 34. SOC 2 CC7.3, CC7.4. |
| G19 | **Closed by `B2456`.** `docs/hipaa-ready.md` now names the switch for required 2FA and the single sign-on connector, both off by default, so the operator has something to choose. | Docs | Accuracy of the HIPAA claim. |
| G21 | People can now see something of each other: the directory and the profile cards. The software keeps it minimal (`B2552`): no special-category field, every field but the display name shown only as far as its person chooses and no wider than an admin allows, a directory that returns only what the asker may see and that an admin can narrow to people who share a group, or turn off, and names from single sign-on locked to the provider. What it can't do is tell people what is shown and why: that is a privacy notice for the directory, the operator's to write. | Operator (the notice). The software side is in `src/profiles.py`, `routes/people_routes.py` and `tests/test_people_are_found_by_what_they_choose_to_show.py`. | GDPR 13, 14, 5(1)(c), 25(2). SOC 2 P1.1, P3.1. |

## What the operator still owns

Every framework above needs these no matter what the software does.

- A risk assessment and written policies. SOC 2 CC3, HIPAA 164.308(a)(1), ISO 27001 clauses 4 to 10, GDPR 24.
- A BAA or a data processing agreement with every cloud model provider a chat can reach. With local models only, there's nobody to sign with. HIPAA 164.308(b), GDPR 28.
- TLS in front of the server, disk encryption on the host, host hardening and patching. Pantheon doesn't terminate TLS itself.
- Where backups go and who can read them. Offsite copies, restore tests on a schedule.
- Access reviews: who has an account, who's an admin, who still needs it, and who still needs each share. Admin > Access review (C32) lists the shares and keeps the record; doing the review on a schedule is the operator's. SOC 2 CC6.2, ISO 5.18.
- Deciding whether to require 2FA or sign-in through their own identity provider. Both switches are there (C30, C31) and both start off. The frameworks ask that it's possible and that the choice is written down, not that the software forces it.
- Records of processing, DPIAs, transfer safeguards, answering data subject requests. GDPR 30, 35, 44 to 49, 12 to 22.
- Incident response and breach notification. HIPAA 164.308(a)(6) and 164.400 to 414, GDPR 33 and 34.
- Workforce training, vendor management, physical security.
- The audit itself. For SOC 2 that's a licensed CPA firm testing controls over a period. For ISO 27001 it's an accredited certification body. For CMMC Level 2 it's a C3PAO.

## Framework notes

### SOC 2 Type 2

The Security criteria (CC6, CC7, CC8) are covered by C1 to C10, C14, C15, C19 to C25 and C28 to C31. Confidentiality (C1) is strong for labeled chats (C11 to C13, C16) and weak for everything else (G4, G5, G12). Availability (A1) rests on C26, with G4 in the way. Privacy (P series) is where the open work is: G12, now that C28 closed G1 to G3. The badge moves to aligned when G4, G7, G8, G10 and G11 are closed.

### HIPAA Security Rule

For chats with the Health label, the technical safeguards in 164.312 are covered as [docs/hipaa-ready.md](docs/hipaa-ready.md) describes. The addressable automatic logoff (G8) and backup protection (G4) are the gaps that touch PHI directly. If PHI can land in an unlabeled chat, G5 matters too. The badge moves to aligned when G4, G7 and G8 are closed.

### GDPR

Data protection by design (Article 25) is where Pantheon is strongest: local-first models, nothing leaving the machine by default (C13, C22), Nobody mode (C17), labels for special category data under Article 9 (C11). The rights are where it's weakest. Erasure (G1, G2) and a complete export (G3) were the blockers and are closed by C28; G12 is what is left. CCPA and CPRA ride on the same features. The badge moves to aligned when G1 to G3 and G12 are closed.

### ISO/IEC 27001:2022

The Annex A technical controls (section 8) are covered by the table above. The organizational, people and physical controls (sections 5 to 7) are the operator's. ISO/IEC 27701 adds privacy controls that line up with the GDPR column.

### NIST SP 800-171 and CMMC Level 2

Access control, audit, identification and system protection families are mapped above. Two gaps would fail an assessment outright: 3.13.11 FIPS-validated cryptography for CUI (G17), and 3.1.10 and 3.1.11 session lock and termination (G8). 3.5.3 multi-factor for every account was the third; C30 and C31 close it once the operator turns one on. 3.3.8 audit protection is met for labeled chats only (G11). The badge moves to aligned when G7 to G9, G11 and G17 are closed.

### NIST AI RMF and ISO/IEC 42001

- **Govern:** the working agreement and decision log (`.pantheon/AGENTS.md`, `.pantheon/DECISIONS.md`), the threat model, and the per-person tool privileges (C5).
- **Map:** model locality per label and the cloud notice (C13), so the people using a chat know where their words go.
- **Measure:** the retrieval and grounding evals (`.pantheon/retrieval_eval.py`, `scripts/grounding_eval.py`), the security CI (C23).
- **Manage:** human approval of risky steps and the Manual or Auto switch per chat (C27), prompt-injection wrapping, and stop controls on agent runs.

Pantheon doesn't train models, so the parts of both frameworks about training data and model development belong to whoever made the model. ISO/IEC 42001 certifies an organization's AI management system, so there's no software badge for it.

### FIPS 140-3, FedRAMP and CIS

FIPS 140-3 validates a cryptographic module, and Pantheon doesn't ship one. The algorithms it uses for sealing (AES-GCM, HMAC-SHA256, HKDF) are approved ones, but the module isn't validated and the password hashing isn't approved (G17). FedRAMP is for cloud services and doesn't fit software you host yourself. For CIS, the images drop root and capabilities (C25), but the benchmark is about your host as much as the image, so run it there.

## Keeping this page honest

Every control above names the file it lives in. When one of those files changes what it does, this page changes in the same pull request. When a gap closes, its row moves into the controls table with its file, and the framework's badge changes only once every gap listed against it is closed.
