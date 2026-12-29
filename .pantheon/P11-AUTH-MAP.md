# P11-AUTH-MAP — where authorization is decided, and by what

`P11-02b` and `P11-02d` ask for two tables and explicitly ask for nothing else:
*"produce the mapping before changing any of them"*, *"nothing here should be changed
before that exists."* This file is those two tables. No route's gating changed to
produce it.

**This file is checked.** `python3 .pantheon/check-auth-map.py` re-derives every
population below out of the source and fails when the two disagree — a site here that
is not in the tree, a site in the tree that is not here, a route whose gate is not what
this file claims, a tier total that does not add up. CI runs it. That is the whole
reason the file is worth writing: both rows above it carry corrections to counts that
drifted, and `Law 9` is that a row cannot be ticked on a claim nobody can re-check.

**There are no line numbers in these tables, deliberately.** A site is keyed by its
file and its enclosing function, which is unique for all 107 (the checker fails if that
stops being true) and survives an edit above it. A committed line number is the one
field that goes stale on every unrelated change, and a map that fails CI for a reason
that is not about auth is a map somebody deletes. `check-auth-map.py --list` prints the
live lines.

### What the two rows claimed, and what is actually there

| claim | row said | measured 2026-09-18 | why |
|---|---|---|---|
| `require_admin` sites | 103 (83 direct + 20 `Depends`) | **107** (87 direct + 20 `Depends`) | 82 direct calls answer to the name `require_admin`; `routes/webhook/webhook_routes.py` imports it as `_require_admin` and holds five more. Under the row's own literal scope the number is **102**, not 103 — the 83 was one too many before the alias is even considered. |
| files making no auth call | 15 | **6** | Nine of the fifteen do. The row already carried that correction and it is confirmed here. |
| routes in those files | 78 | **88** | `auth` is 35, not 29; `chat` is 12, not 8. Both files grew. |
| chat's admin check | `chat_routes.py:338/367` | `:481` and `:510` | 338 and 367 are `_candidate_index` and `_message_plain_text`. The function is right (`owner_is_admin_or_single_user`); the line numbers were carried, not counted — `Law 6`, in a correction whose subject was a carried number. |

### The finding that outranks both counts

`require_admin` was **not** the admin surface when this map was first drawn. It was
the biggest of **four** implementations of "is this person an admin", and a refactor
that mapped only the 107 below would have walked past the other three. `B543`
(2026-10-26) folded two of them into it; the table keeps what each was:

| where | how | sites |
|---|---|---|
| `core/middleware.require_admin` | the real one: honours the internal-tool token (and asks about the person it names, `B1175`), refuses a request sentinel such as a bearer token's `api` (`B543`), raises 403 — it honoured `auth_disabled()` too until there was none (`D-2026-10-07-02` §2) | every site in § A |
| `routes/auth_routes.py` | was `_get_current_user(request)` + `auth_manager.is_admin(user)`, written out inline at 22 places. Since `B543` its 21 gates are `require_admin`; what is left is the scrub decision in `GET /api/auth/settings`, an exempt read that answers everybody and blanks secrets for a non-admin — not a gate | 1 of rule C's |
| `routes/shell_routes.py:_require_admin` | was its own reimplementation, which also refused the literal user `api`. Gone since `B543`: its five routes ask `require_admin`, which now says that refusal itself | 0 |
| `owner_is_admin` (`owner_is_admin_or_single_user` until `B1271`) | a policy helper that answers the same question a different way, for callers with no request (policy, tools) and for chat's workspace binding | 8 of rule C's, across 6 files |

Only the first consulted `auth_disabled()`. Measured by calling both with
`AUTH_ENABLED=false` and no session: `core.middleware.require_admin` returned, and
`routes/shell_routes.py:_require_admin` raised `403 Admin only`. `B543` was that, and
`B1181` its cost; both ended with auth-off itself (`D-2026-10-07-02` §2), and the two
are one since `B543` — `require_admin` refuses a request with nobody on it, and refuses
when the app holds no auth manager.

Rule C of the checker counts the second and fourth rows directly — every `is_admin(...)`
and `owner_is_admin(...)` call outside `require_admin` itself — and ratchets
them. The count, and the share of it that is one file, are derived:

derived-others: 21 across 15 files, 1 in routes/auth_routes.py

It may fall as they move onto `P11-02`'s role model. It may not rise.

## A · every `require_admin` site (`P11-02b`)

Scope, stated because `Law 5` says a number without one is not a number: **every call to
`core.middleware.require_admin`, and every `Depends(require_admin)`, in tracked non-test
Python outside `.pantheon/`, resolved through `from … import require_admin as X`,
excluding the definition itself.** Derived by AST, not by grep. A grep for
`require_admin(` gets it wrong in both directions at once: it misses the five aliased
calls in `routes/webhook/webhook_routes.py`, and of the eleven `_require_admin(` lines
it does hit, six are `routes/shell_routes.py`'s own unrelated reimplementation.

The four tiers are `P11-02b`'s own question. A site is exactly one of them:

- **`superuser`** — genuinely owner-only. A credential, an execution surface, or the
  whole instance's data.
- **`operator`** — runs the instance. Needs all of it; needs none of the tier above.
- **`power-user`** — a capable user doing their own work, gated as if it were instance
  control.
- **`only-because-nothing-finer-existed`** — `require_admin` is standing in for an
  ownership check or a privilege key that does not exist. The fix is a data model, not
  an auth change.

derived: direct 143 · Depends 14 · total 157

### tier summary

| tier | sites |
|---|---|
| `superuser` | 136 |
| `operator` | 0 |
| `power-user` | 0 |
| `only-because-nothing-finer-existed` | 21 |

### `superuser` — **136 superuser sites.** A credential, an execution surface, or the whole instance's data. These stay `is_admin` under any role model — `P11-02` says so in its own words: *"keep `is_admin` as the superuser role rather than replacing it"*.

| file | function | route | protects |
|---|---|---|---|
| `companion/routes.py` | `pair_page` | `GET /api/companion/pair` | the pairing form. A GET never mints; the comment says why — a `SameSite=Lax` cookie rides a top-level GET, so minting here would be CSRF-able |
| `companion/routes.py` | `pair_create` | `POST /api/companion/pair` | mints a chat-scoped API token for a LAN device. Issuing a credential in someone else's name |
| `routes/admin_wipe/admin_wipe_routes.py` | `wipe` | `DELETE /api/admin/wipe/{kind}` | destroys a whole category of stored data for every user at once |
| `routes/api_token_routes.py` | `delete_token` | `DELETE /api/tokens/{token_id}` | revokes anyone's credential |
| `routes/api_token_routes.py` | `list_tokens` | `GET /api/tokens` | the bearer-token inventory — prefixes, owners and scopes for every token on the instance |
| `routes/api_token_routes.py` | `token_profiles` | `GET /api/tokens/profiles` | the scope profiles a new token can be minted against |
| `routes/api_token_routes.py` | `update_token` | `PATCH /api/tokens/{token_id}` | re-scopes an existing credential |
| `routes/api_token_routes.py` | `create_token` | `POST /api/tokens` | mints a bearer credential. `FORBIDDEN.md` Part 2 lists `require_admin` under privilege escalation, and this is the route that escalates |
| `routes/apollo_routes.py` | `review_agents` | `GET /api/apollo/agents/review` | every drafted agent waiting on a decision, with the person whose goal found the gap, and every platform agent's versions |
| `routes/apollo_routes.py` | `approve_agent` | `POST /api/apollo/agents/review/{pid}/approve` | publishes a drafted agent to the platform layer, where every account on the instance can hire it and run its runbook |
| `routes/apollo_routes.py` | `edit_agent` | `POST /api/apollo/agents/review/{pid}/edit` | rewrites a drafted agent's file, its tools and effects included, before it is proven again |
| `routes/apollo_routes.py` | `reject_agent` | `POST /api/apollo/agents/review/{pid}/reject` | closes another person's proposal |
| `routes/apollo_routes.py` | `update_platform_agent` | `POST /api/apollo/agents/platform/{agent_id}/update` | stages a new version of an agent every account can hire |
| `routes/apollo_routes.py` | `rollback_platform_agent` | `POST /api/apollo/agents/platform/{agent_id}/rollback` | changes which version of a platform agent every account's hires run |
| `routes/backup_routes.py` | `export_data` | `GET /api/export` | one archive containing every user's memories, presets and skills |
| `routes/backup_routes.py` | `import_data` | `POST /api/import` | replaces them from an uploaded archive |
| `routes/cookbook_routes.py` | `get_cookbook_ssh_key` | `GET /api/cookbook/ssh-key` | reads the instance's SSH public key |
| `routes/cookbook_routes.py` | `kill_pid` | `POST /api/cookbook/kill-pid` | kills a process by pid on the serving host |
| `routes/cookbook_routes.py` | `server_setup` | `POST /api/cookbook/setup` | runs the remote-host setup — package installs over SSH |
| `routes/cookbook_routes.py` | `generate_cookbook_ssh_key` | `POST /api/cookbook/ssh-key` | generates the instance's SSH keypair |
| `routes/cookbook_routes.py` | `test_cookbook_ssh` | `POST /api/cookbook/test-ssh` | opens an SSH connection from the box to a named host |
| `routes/device_flow.py` | `device_cancel` | `POST /device/cancel` | abandons a pending flow |
| `routes/device_flow.py` | `device_poll` | `POST /device/poll` | polls it, and on success writes the endpoint and its credential |
| `routes/device_flow.py` | `device_start` | `POST /device/start` | begins an OAuth device login that ends in a provider credential stored on the instance. One site, two mounts: `/api/copilot` and `/api/chatgpt-subscription` |
| `routes/mcp/mcp_routes.py` | `delete_server` | `DELETE /api/mcp/servers/{server_id}` | removes one |
| `routes/mcp/mcp_routes.py` | `oauth_authorize` | `GET /api/mcp/oauth/authorize/{server_id}` | starts an OAuth flow against a third-party authorization server |
| `routes/mcp/mcp_routes.py` | `oauth_callback` | `GET /api/mcp/oauth/callback` | receives the code. `FORBIDDEN.md` Part 1 pins the redirect URI because external registrations are keyed on it |
| `routes/mcp/mcp_routes.py` | `list_servers` | `GET /api/mcp/servers` | the MCP server inventory, including each server's command line |
| `routes/mcp/mcp_routes.py` | `list_server_tools` | `GET /api/mcp/servers/{server_id}/tools` | one server's tools |
| `routes/mcp/mcp_routes.py` | `list_tools` | `GET /api/mcp/tools` | every MCP tool the agent can reach |
| `routes/mcp/mcp_routes.py` | `toggle_server` | `PATCH /api/mcp/servers/{server_id}` | enables or disables one |
| `routes/mcp/mcp_routes.py` | `update_disabled_tools` | `PATCH /api/mcp/servers/{server_id}/tools` | changes which of them the agent may call |
| `routes/mcp/mcp_routes.py` | `oauth_exchange` | `POST /api/mcp/oauth/exchange/{server_id}` | exchanges it for a stored token |
| `routes/mcp/mcp_routes.py` | `add_server` | `POST /api/mcp/servers` | adds one. An MCP server is a command this box will execute; `FORBIDDEN.md` Part 2 calls the validation around it the RCE control |
| `routes/mcp/mcp_routes.py` | `reconnect_server` | `POST /api/mcp/servers/{server_id}/reconnect` | re-launches one |
| `routes/mcp/mcp_routes.py` | `update_server` | `PUT /api/mcp/servers/{server_id}` | edits one in place — including the command line it executes, so this is `add_server`'s surface on an existing row. `P8-35` |
| `routes/mcp/mcp_routes.py` | `call_server_tool` | `POST /api/mcp/servers/{server_id}/call` | invokes one tool on one server. The reach is whatever the operator connected, which is the same argument `MCP_NAMESPACE_BLOCK_REASON` makes for refusing the namespace to non-admins. `P8-36` |
| `routes/mcp/mcp_routes.py` | `check_registration` | `POST /api/mcp/check` | says whether this machine has a stdio command's launcher and whether the agent path would register it, before a server is added. Reads the host's `PATH` and runs `_validate_mcp_command`; stores and starts nothing. `P8-45` |
| `routes/mcp/mcp_routes.py` | `builds_sent` | `GET /api/mcp/builds-sent` | the MCP servers people built in their workstations and sent for registration — whose, what they offer, and the admin route's fields pinned to their code. A person's only, not the agent's loopback (`B1130`) |
| `routes/mcp/mcp_routes.py` | `build_sent` | `GET /api/mcp/builds-sent/{sent_id}` | one of them as an admin reviews it: every code file as it was sent, and a fingerprint read in its author's workstation account — other people's code, read before it is registered to run for everyone (`B1130`) |
| `routes/mcp/mcp_routes.py` | `build_sent_remove` | `DELETE /api/mcp/builds-sent/{sent_id}` | takes one off that list; its sender may too, so the gate decides which, it does not refuse (`B1130`) |
| `routes/skills_routes.py` | `import_skill_from_url` | `POST /api/skills/import-from-url` | fetches a skill bundle over the network and installs it. A supply-chain decision; `FORBIDDEN.md` keeps the host allowlist and the IP-pinned transport under it |
| `routes/skills_routes.py` | `import_skill_file` | `POST /api/skills/import-file` | installs a skill from a downloaded skill file — files written under `skills/`, the same supply-chain decision as the URL import without the network. `B1469` |
| `routes/skills_routes.py` | `update_package` | `POST /api/skills/packages/{package_id}/update` | fetches an installed skill package from GitHub again and rewrites its skills — `import_skill_from_url`'s surface on a package already here. `P8-49` |
| `routes/skills_routes.py` | `github_token_state` | `GET /api/skills/github-token` | whether the skill importer holds a GitHub token and where it came from (settings or `PANTHEON_GITHUB_TOKEN`) — never the token. The read half of the panel that sets it through `POST /api/auth/settings`. `B927` |
| `routes/vault/vault_routes.py` | `get_config` | `GET /api/vault/config` | the credential vault's configuration |
| `routes/vault/vault_routes.py` | `save_config` | `POST /api/vault/config` | rewrites it |
| `routes/vault/vault_routes.py` | `lock` | `POST /api/vault/lock` | locks them |
| `routes/vault/vault_routes.py` | `login` | `POST /api/vault/login` | authenticates to the vault |
| `routes/vault/vault_routes.py` | `logout` | `POST /api/vault/logout` | ends the vault session |
| `routes/vault/vault_routes.py` | `unlock` | `POST /api/vault/unlock` | unlocks stored secrets for use |
| `routes/auth_routes.py` | `list_roles` | `GET /api/auth/roles` | the role catalogue, which is the map of who may do what. `P11-02` |
| `routes/auth_routes.py` | `upsert_role` | `PUT /api/auth/roles/{name}` | defines what a role grants — an escalation surface: a role is a privilege grant to everyone holding it. `P11-02` |
| `routes/auth_routes.py` | `remove_role` | `DELETE /api/auth/roles/{name}` | removes a role and revokes it from every user holding it. `P11-02` |
| `routes/auth_routes.py` | `set_user_role` | `PUT /api/auth/users/{username}/role` | grants somebody else a role. `P11-02` |
| `routes/auth_routes.py` | `list_users` | `GET /api/auth/users` | every account, whether it is an admin, its role and its resolved privileges — the map of who may do what on this instance. `B543` |
| `routes/auth_routes.py` | `list_auto_approve` | `GET /api/auth/auto-approve` | every person's open Auto-approve acceptances — which chats and hires run steps unasked, and whose. `B1705` |
| `routes/auth_routes.py` | `withdraw_auto_approve` | `POST /api/auth/auto-approve/withdraw` | turns another person's chat back to Manual approve or makes their hire ask again. `B1705` |
| `routes/auth_routes.py` | `admin_create_user` | `POST /api/auth/users` | creates an account, an admin account included. `B543` |
| `routes/auth_routes.py` | `update_user_privileges` | `PUT /api/auth/users/{username}/privileges` | grants or takes away somebody else's privileges — `can_use_bash` among them. `B543` |
| `routes/auth_routes.py` | `rename_user` | `PUT /api/auth/users/{username}/rename` | renames an account and moves everything it owns. `B543` |
| `routes/auth_routes.py` | `set_user_admin` | `PUT /api/auth/users/{username}/admin` | promotes or demotes an administrator — the superuser role itself. `B543` |
| `routes/auth_routes.py` | `toggle_signup` | `POST /api/auth/signup-toggle` | opens or closes registration to anyone who can reach the port (deprecated toggle form). `B543` |
| `routes/auth_routes.py` | `set_signup_enabled` | `PUT /api/auth/open-signup` | opens or closes registration, the one switch `D-2026-10-07-02` §2 leaves. `B543` |
| `routes/auth_routes.py` | `admin_delete_user` | `DELETE /api/auth/users` | deletes an account, revokes its sessions and tokens and, since `B2450`, erases everything it owned. `B543` |
| `routes/auth_routes.py` | `list_held_names` | `GET /api/auth/held-names` | the names a deleted account's data still sits under, and every deleted account with whether its data is gone. `B2450` |
| `routes/auth_routes.py` | `erase_held_name` | `POST /api/auth/held-names/{username}/erase` | erases what is still filed under a name no account has, and frees the name. Irreversible, and another person's data. `B2450` |
| `routes/auth_routes.py` | `list_retired_copies` | `GET /api/auth/retired` | the copies a migration set aside before changing a store, the accounts file among them. `B2453` |
| `routes/auth_routes.py` | `purge_retired_copy` | `DELETE /api/auth/retired/{name}` | deletes a retired copy for good, which holds password hashes and second-factor secrets as they were. `B2453` |
| `routes/auth_routes.py` | `key_status` | `GET /api/auth/keys` | whether a key rotation was left part way. `B2454` |
| `routes/auth_routes.py` | `rotate_keys` | `POST /api/auth/keys/rotate` | seals every saved secret on the instance again under new keys and retires the old ones. `B2454` |
| `routes/auth_routes.py` | `sign_everyone_out` | `POST /api/auth/sessions/revoke-all` | ends every person's browser session but the caller's. `B2454` |
| `routes/auth_routes.py` | `get_require_2fa` | `GET /api/auth/require-2fa` | whether a second factor is required, and the names of everyone who has none yet. `B2455` |
| `routes/auth_routes.py` | `set_require_2fa` | `PUT /api/auth/require-2fa` | requires a second factor for everyone, or stops requiring it; turning it on ends every session without one. `B2455` |
| `routes/auth_routes.py` | `set_session_idle` | `PUT /api/auth/session-idle` | sets how long anybody's browser may sit untouched before it is signed out, or that none ever is. `B2740` |
| `routes/auth_routes.py` | `get_sso_config` | `GET /api/auth/sso` | the single sign-on set-up: providers, addresses and switches, the client secret only as set or not. `B2456` |
| `routes/auth_routes.py` | `set_sso_config` | `PUT /api/auth/sso` | turns single sign-on on or off and points it at an identity provider, which decides who can sign in. `B2456` |
| `routes/auth_routes.py` | `set_settings` | `POST /api/auth/settings` | writes every app setting, credentials included. Not auth-exempt since `B542`; on this gate since `B543` |
| `routes/auth_routes.py` | `read_profile_policy` | `GET /api/auth/profile-policy` | the install's profile rules: which fields are required, which an identity provider fills and locks, the widest visibility each field may take, and whether the people directory is open. `B2552` |
| `routes/auth_routes.py` | `write_profile_policy` | `PUT /api/auth/profile-policy` | changes those rules for every account at once. `B2552` |
| `routes/auth_routes.py` | `read_avatar` | `GET /api/auth/avatar/{username}` | lets an admin see a picture its person hid from them; anyone else signed in sees it as far as its person chose. The gate decides which, it does not refuse (`B1130`'s shape). `B2552` |
| `routes/people_routes.py` | `list_people` | `GET /api/people` | lets an admin search the directory when it is off and see every field; anyone else gets what each person chose to show. The gate decides which, it does not refuse. `B2552` |
| `routes/webhook/webhook_routes.py` | `_hears_only` | `—` | whether a webhook hears every person's chats or only its maker's. Adding one is the operator's (§ G); reading everybody's chats is not, so an admin's hears them all and anyone else's hears their own. It decides which, it does not refuse. |
| `routes/group_routes.py` | `_as_admin` | `—` | not a route: the helper every `/api/groups` route asks whether the caller may act on a group as an admin — see every group, open one they are not in, run its people. A refusal only means "not as an admin"; a member is still answered as their place in the group allows. `B2553` |
| `routes/host_routes.py` | `_as_admin` | `—` | not a route: the helper every `/api/hosts` route asks whether the caller acts as an admin — see and change every host, give one to a person or a group, reach the machine Pantheon's own network agent runs on. A refusal only means "not as an admin": a person holding `can_use_hosts` still sets up and changes their own. `B2660` |
| `routes/infra_routes.py` | `_as_admin` | `—` | not a route: what the `/api/infrastructure` routes ask to say which hosts a person's own map may point at (`hosts.list_hosts` shows an admin every one). The map itself is the caller's alone, an admin's included. `B2721` |
| `routes/host_routes.py` | `ssh_ca` | `POST /api/hosts/ssh/ca` | makes, imports or rolls over the SSH certificate authority every SSH host trusts — a credential that opens each of them. `B2663` |
| `routes/host_routes.py` | `ssh_options` | `POST /api/hosts/ssh/options` | narrows every SSH certificate: the addresses it may be used from, and ML-KEM-only key exchange. `B2663` |
| `routes/host_routes.py` | `autopilot_all_off` | `POST /api/hosts/autopilot/off` | turns every Autopilot window off at once, across every person's hosts. `B2683` |
| `routes/access_routes.py` | `review` | `GET /api/admin/access` | every live share on the instance, who gave it, to whom and until when, with the sharing audit's chain check. Admin > Access review. `B2554` |
| `routes/access_routes.py` | `audit_csv` | `GET /api/admin/access/audit.csv` | downloads the whole sharing audit, every person and group named in it. `B2554` |
| `routes/access_routes.py` | `set_expiry` | `PUT /api/admin/access/{grant_id}/expiry` | sets or clears the end date of anyone's share, logged with the admin's name. `B2554` |
| `routes/access_routes.py` | `revoke` | `DELETE /api/admin/access/{grant_id}` | ends anyone's share now, logged with the admin's name. `B2554` |
| `routes/audit_routes.py` | `trail` | `GET /api/admin/audit/trail` | every sign-in, admin change, share and use of a labeled chat on the instance, by name. Settings > Audit trail. `B2745` |
| `routes/audit_routes.py` | `trail_csv` | `GET /api/admin/audit/trail.csv` | downloads all of it, and is recorded as a read. `B2745` |
| `routes/audit_routes.py` | `health` | `GET /api/admin/audit/health` | whether each audit trail was changed and how long each is kept. `B2745` |
| `routes/audit_routes.py` | `destinations` | `GET /api/admin/audit/destinations` | every system the audit trail is sent to, its address and what it last answered; of a credential only that one is set. `B2747` |
| `routes/audit_routes.py` | `_the_admin` | — | the gate of the four routes that add, change, test and remove one: `require_admin`, then a signed-in person and not their assistant or a token, since whoever sets this decides who holds the copy the audited person cannot reach. A credential. `B2747` |
| `routes/shell_routes.py` | `shell_exec` | `POST /api/shell/exec` | runs a shell command on the serving host — "RCE-after-signup" if it were anyone's. On this gate since `B543` folded the file's own `_require_admin` into it |
| `routes/shell_routes.py` | `shell_stream` | `POST /api/shell/stream` | the same, streamed. `B543` |
| `routes/shell_routes.py` | `install_system_deps` | `POST /api/cookbook/install-system-deps` | installs OS packages, locally or over SSH, from an allowlist. `B543` |
| `routes/shell_routes.py` | `rebuild_engine` | `POST /api/cookbook/rebuild-engine` | deletes the Forge-managed llama.cpp build, locally or on the selected server. `B543` |
| `routes/workstation_routes.py` | `_looking` | `—` | not a route: `GET /api/workstation/screen`, `GET /api/workstation/control`, the desktop, its activity and its stream ask it when a `person` is named — a pair guest the owner let in watches without it (`B2570`, `src/workstation_pairs.py`), and otherwise an admin may watch another person's workstation screen and who holds it, and only watch (the input and take-over routes take a `person` only for a pair guest the owner handed control, and reset takes none); each admin watch is an access-audit row and a banner on that person's page (`B2570`). Without `person` the caller's own screen, open to anyone the workstation answers. Another person's screen is their data, so this stays the owner's. `B1424`, `B2570` |
| `routes/workstation_routes.py` | `_own_image_admin` | `—` | not a route: `GET /api/workstation/own-images`, `PUT /api/workstation/own-images/upload`, `POST /api/workstation/own-images/link` and `DELETE /api/workstation/own-images/{image}` ask it — the VM workstation's library of operating-system images an admin gives it, and so which system each person's machine boots (the owner, 2026-12-10: *"For admin controls, admin only."*). The three that change it also ask `request_is_a_person`. The owner's decision, like who may use the workstation at all. Images of your own |
| `routes/person_network_routes.py` | `everyones_networks` | `GET /api/networks/people` | every person's own networks — names, hosts, ranges, trust — and of a linked vault login only that one is linked, never which item or anything in it. Other people's data: the owner's omni-sight (`D-2026-10-25-04` §5). `B1475` |
| `routes/person_network_routes.py` | `out_of_band` | `GET /api/networks/out-of-band` | what keeps the out-of-band network closed, and who is on which console now. `B2790` |
| `routes/infra_routes.py` | `_console` | `—` | not a route: `PUT /api/infrastructure/{entry_id}/console`, `DELETE /api/infrastructure/{entry_id}/console` and `POST /api/infrastructure/{entry_id}/console/{act}` go through it — how a device's console is reached, its SSH keys, and a person signed in and typing on it. The way in to everything else, so an admin at a screen and nobody's token. `B2795` |
| `routes/telemetry_routes.py` | `list_telemetry_sources` | `GET /api/telemetry/sources` | every linked Prometheus and Grafana source, its address and sign-in kind; of a secret only that one is set. `B2595` |
| `routes/telemetry_routes.py` | `add_telemetry_source` | `POST /api/telemetry/sources` | links a source with its token or password, which the agent's `telemetry` tool then reads for everyone granted `can_query_telemetry`. A credential. `B2595` |
| `routes/telemetry_routes.py` | `edit_telemetry_source` | `PATCH /api/telemetry/sources/{source_id}` | changes a source's address or credential. `B2595` |
| `routes/telemetry_routes.py` | `remove_telemetry_source` | `DELETE /api/telemetry/sources/{source_id}` | unlinks a source and its credential. `B2595` |
| `routes/telemetry_routes.py` | `test_telemetry_source` | `POST /api/telemetry/sources/{source_id}/test` | asks the source's build info with its stored credential, from this server, at the admin's own address. `B2595` |
| `routes/telemetry_routes.py` | `telemetry_receive_status` | `GET /api/telemetry/receive` | whether the bundled Prometheus answers, what it keeps, and which API tokens have pushed telemetry and when, by name. The whole install's senders. `B2597` |
| `routes/telemetry_routes.py` | `list_watched_devices` | `GET /api/telemetry/watch` | every device the bundled store polls (switches, UPSes, BMCs, Proxmox, websites), its address and whether each answers; of a credential only that one is set. `B2621` |
| `routes/telemetry_routes.py` | `watch_a_device` | `POST /api/telemetry/watch` | adds a device with its SNMP community, SNMPv3 passwords, BMC login or Proxmox token, written for the collectors that poll it from this server. A credential. `B2621` |
| `routes/telemetry_routes.py` | `edit_watched_device` | `PATCH /api/telemetry/watch/{target_id}` | changes a watched device's address or credential, or turns its polling off. `B2621` |
| `routes/telemetry_routes.py` | `stop_watching_a_device` | `DELETE /api/telemetry/watch/{target_id}` | stops polling a device and removes its credential. `B2621` |
| `routes/telemetry_alert_routes.py` | `telemetry_alerts_status` | `GET /api/telemetry/alerts` | every host's firing alerts across every source, the newest changes and the watcher's last round. The whole install's infrastructure. `B2598` |
| `routes/label_routes.py` | `admin_catalog` | `GET /api/admin/labels` | the sensitivity-label catalog with every control and where each label's key lives. `B2415` |
| `routes/label_routes.py` | `admin_add` | `POST /api/admin/labels` | adds a sensitivity label, which decides how every user's chats under it are stored. `B2415` |
| `routes/label_routes.py` | `admin_change` | `PUT /api/admin/labels/{key}` | changes any control of a label: cloud policy, storage, key mode and its external key, retention. `B2415` |
| `routes/label_routes.py` | `admin_rotate` | `POST /api/admin/labels/rotate-key` | rotates the key-encryption key every simple-mode label key is wrapped under. `B2415` |
| `routes/label_routes.py` | `admin_audit` | `GET /api/admin/labels/audit` | the label audit — every user's labeled-chat openings, deletions and admin acts — and its CSV export. `B2415` |
| `routes/label_routes.py` | `admin_recovery_copy` | `GET /api/admin/labels/{key}/recovery-copy` | a strict label's external key itself, as its recovery copy: whoever holds it opens every user's chats under that label. Audited. `B2424` |
| `routes/label_routes.py` | `admin_recovery_confirm` | `POST /api/admin/labels/{key}/recovery-confirm` | pins a strict key's fingerprint, which is what lets the label switch on for every user. `B2424` |
| `routes/label_routes.py` | `admin_key_health` | `POST /api/admin/labels/key-health` | locks or unlocks a label for every user whose chats it holds, by whether its strict key is present. `B2425` |
| `routes/label_routes.py` | `admin_retention_preview` | `GET /api/admin/labels/retention` | which of every user's labeled chats the next purge deletes (ids and counts, no text). `B2423` |
| `routes/label_routes.py` | `admin_retention_run` | `POST /api/admin/labels/retention/run` | deletes every user's labeled chats past their purge window, shredding their keys. `B2423` |
| `routes/label_routes.py` | `admin_compartment_backup` | `POST /api/admin/labels/compartments/{label_set}/backup` | copies every user's chats in an air-gapped compartment, with their wrapped keys, into the label backup folder. Audited. `B2427` |
| `routes/label_routes.py` | `admin_compartment_restore_check` | `POST /api/admin/labels/compartments/{label_set}/restore-check` | restores a compartment's newest backup into a scratch folder and opens a sample of every user's messages in it with the backup's keys. Audited. `B2427` |
| `routes/model_routes.py` | `set_model_endpoint_baa` | `PUT /api/model-endpoints/{ep_id}/baa` | whether this deployment has a BAA with the endpoint's provider, which decides where every user's labeled chats may send. Its own route so the operator's toggle stays the operator's (§ G). `B2417` |
| `routes/tts_routes.py` | `elevenlabs_state` | `GET /api/tts/elevenlabs` | whether an ElevenLabs API key is saved for the server's voice, and from where (never the key). The card beside the writes below. `B2636` |
| `routes/tts_routes.py` | `save_elevenlabs_key` | `POST /api/tts/elevenlabs/key` | saves the ElevenLabs API key every voice on the instance spends from: a credential, and the account's money. `B2636` |
| `routes/tts_routes.py` | `clear_elevenlabs_key` | `DELETE /api/tts/elevenlabs/key` | removes that key, so the server's own voice speaks for everyone. `B2636` |
| `routes/tts_routes.py` | `elevenlabs_voices` | `GET /api/tts/elevenlabs/voices` | lists the key's account's voices, its owner's clones among them, asked of ElevenLabs with that key. `B2636` |
| `routes/tts_routes.py` | `elevenlabs_models` | `GET /api/tts/elevenlabs/models` | lists the models the key's account may speak with, asked of ElevenLabs with that key. `B2636` |

### `operator` — **0 operator sites.** Running the box: endpoints, models, probes, logs, webhooks, storage. A person who keeps the instance up needs all of it and needs none of the tier above. **Retired from `require_admin` by `B683`**: every site that stood here asks `require_operator` now, which also lets through a person an admin granted `can_run_instance` — per person in Settings → Users, or through a role. They are § G's table, where the checker holds them to the tree the way it holds this one.

### `power-user` — **0 power-user sites.** Reads a capable user needs in order to work, gated as if they were instance control. **Retired by `B683`.** `GET /api/model-endpoints` and `GET /api/model-endpoints/{ep_id}/models` answer anyone signed in now: whoever runs the instance (`runs_instance` asks `require_operator`) sees every endpoint and field as before, and anyone else sees their own and the shared endpoints, each with only the models `allowed_models` lets them use — the rule `/api/models` and a chat send already apply. `…/dependents`, the third, was the delete confirmation's read and is in § G.

### `only-because-nothing-finer-existed` — **21 only-because-nothing-finer-existed sites.** The gate is on the shape of the store, not on the act. Contacts and presets are one shared file with no owner column, and the receipts are per-run data with no owner scope — so "admin" is standing in for an ownership check nobody has written. These are the rows `P11-02` should retire, and retiring them is a data-model change, not an auth change.

| file | function | route | protects |
|---|---|---|---|
| `routes/contacts/contacts_routes.py` | `clear_contacts` | `DELETE /api/contacts/clear` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `delete_contact` | `DELETE /api/contacts/{uid}` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `get_config` | `GET /api/contacts/config` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `export_contacts` | `GET /api/contacts/export` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `list_contacts` | `GET /api/contacts/list` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `search_contacts` | `GET /api/contacts/search` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `add_contact` | `POST /api/contacts/add` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `import_vcf` | `POST /api/contacts/import` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `update_config` | `PUT /api/contacts/config` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/contacts/contacts_routes.py` | `edit_contact` | `PUT /api/contacts/{uid}` | one shared address book with no owner column. Every route in this file is a router-level `Depends(require_admin)`; the gate is on the store's shape, not on the act |
| `routes/diagnostics_routes.py` | `diff_two_receipts` | `GET /api/diagnostics/diff/{before_id}/{after_id}` | diffs two runs — ownership |
| `routes/diagnostics_routes.py` | `get_receipt` | `GET /api/diagnostics/receipt/{run_id}` | one run's receipt. A receipt belongs to whoever made the run; admin is standing in for an owner column |
| `routes/diagnostics_routes.py` | `export_receipt` | `GET /api/diagnostics/receipt/{run_id}/export` | exports one — ownership |
| `routes/diagnostics_routes.py` | `get_rerun_plan` | `GET /api/diagnostics/rerun/{run_id}` | what re-running that run would do — same ownership question |
| `routes/diagnostics_routes.py` | `list_recent_runs` | `GET /api/diagnostics/runs` | the newest runs with a receipt — when, which chat, which model — to make eval cases from. Every user's runs, with no owner scope: the receipts' ownership question again. `B490` |
| `routes/diagnostics_routes.py` | `get_usage` | `GET /api/diagnostics/usage` | token and cost usage. Per-run data with no owner scope, so a second user can neither see their own nor be kept from everyone else's |
| `routes/diagnostics_routes.py` | `do_rerun` | `POST /api/diagnostics/rerun/{run_id}` | re-runs it. Ownership again, and this one acts |
| `routes/preset_routes.py` | `delete_user_template` | `DELETE /api/presets/templates/{template_id}` | same file, same reason |
| `routes/preset_routes.py` | `update_custom_preset` | `POST /api/presets/custom` | saves a persona into the single shared presets file. A second user cannot have one of their own, so admin is the only available answer |
| `routes/preset_routes.py` | `save_group_presets` | `POST /api/presets/groups` | same file, same reason |
| `routes/preset_routes.py` | `save_user_template` | `POST /api/presets/templates` | same file, same reason |

## G · every `require_operator` site (`B683`)

The `operator` tier of § A, on its own gate. `core.middleware.require_operator` asks
`require_admin` first — unchanged, so an admin's way in never depends on the privilege
store (`B531`) — and then lets through one more caller: a person whose privileges resolve
`can_run_instance` to `True`, through `src.auth_helpers.resolve_privilege`, the one rule
(user → role → registry; the registry declares it `False`). Pantheon's own loopback
naming nobody passes, as at `require_admin`; a loopback naming a person is that person
(`B1175`); a bearer token is the `api` sentinel and is refused (`B70`). None of § A's
`superuser` sites reads the key, so a role that grants it — the `operator` role
`P11-02` described and could not ship — reaches every row below and none of those.

Scope (`Law 5`): every call to `core.middleware.require_operator` and every
`Depends(require_operator)`, in tracked non-test Python outside `.pantheon/`, resolved
through `from … import require_operator as X`, excluding `core/middleware.py` itself
(where the gates compose each other). Derived by AST, like § A. `runs_instance` — the
same question asked to decide what a route *shows*, never whether it answers — is not a
site: the endpoint list and its models (the retired `power-user` tier) ask it.

derived-operator: direct 67 · Depends 7 · total 74

| file | function | route | protects |
|---|---|---|---|
| `routes/auth_routes.py` | `check_networks` | `POST /api/auth/networks/check` | validates a proposed `networks` value and says what it claims; saves nothing. `B543` |
| `routes/auth_routes.py` | `host_guard_rules` | `GET /api/auth/networks/guard` | the agent's permanent guard list, read-only. `B543` |
| `routes/auth_routes.py` | `name_network_device` | `POST /api/auth/networks/devices/name` | names a device by its MAC. `B543` |
| `routes/auth_routes.py` | `network_agent_health` | `GET /api/auth/networks/agent` | whether the network agent is there and is the agent. `B543` |
| `routes/auth_routes.py` | `network_devices` | `GET /api/auth/networks/devices` | the LAN device inventory, refreshed from the agent. `B543` |
| `routes/auth_routes.py` | `set_features` | `POST /api/auth/features` | the instance's UI feature toggles. Not auth-exempt since `B542`; on this gate since `B543` |
| `routes/auth_routes.py` | `settings_flag_sources` | `GET /api/auth/settings/flag-sources` | which layer — setting, environment, default — answers each tri-state flag. `B543` |
| `routes/auth_routes.py` | `settings_ranges` | `GET /api/auth/settings/ranges` | the range each whole-number setting is held to, for the Settings fields that write them. `B1539` |
| `routes/auth_routes.py` | `settings_limit_sources` | `GET /api/auth/settings/limit-sources` | every instance-wide limit with its effective value and the layer — setting, environment, default — that decided it, for the Limits card. `B2514` |
| `routes/codex_routes.py` | `_require_cookbook_scope` | `—` | not a route: the helper nine Codex cookbook routes call. It demands the scope from a bearer token and admin from a cookie session, and its docstring is the clearest statement in the tree of why cookbook is gated — host topology, task logs, tmux commands, model-serving controls |
| `routes/cookbook_routes.py` | `cookbook_tasks_status` | `GET /api/cookbook/tasks/status` | progress of in-flight downloads and serves |
| `routes/cookbook_routes.py` | `get_cookbook_state` | `GET /api/cookbook/state` | the serve-state file: which models are up, on which hosts |
| `routes/cookbook_routes.py` | `get_hf_token` | `GET /api/cookbook/hf-token` | whether a Hugging Face token is stored, and how it reads masked — never the token. `B1258` |
| `routes/cookbook_routes.py` | `get_servers` | `GET /api/cookbook/servers` | the machines the Forge serves on — addresses, SSH ports, Python environments, model folders — the default one, and the list's revision. Host topology, like the state it is part of. `B1258` |
| `routes/cookbook_routes.py` | `list_gpus` | `GET /api/cookbook/gpus` | host GPU inventory. `GET /api/hwfit/system` answers the same question, and since `B541` behind the same gate |
| `routes/cookbook_routes.py` | `model_cached` | `GET /api/model/cached` | what is already on disk |
| `routes/cookbook_routes.py` | `model_download` | `POST /api/model/download` | pulls model weights onto the host's disk |
| `routes/cookbook_routes.py` | `model_serve` | `POST /api/model/serve` | starts a model server in tmux |
| `routes/cookbook_routes.py` | `save_cookbook_state` | `POST /api/cookbook/state` | rewrites it. `FORBIDDEN.md` blocks the agent's generic `app_api` from this pair after it wiped the file once |
| `routes/cookbook_routes.py` | `set_hf_token` | `PUT /api/cookbook/hf-token` | stores the Hugging Face token, encrypted, or removes it; its only writer since the whole-state save stopped carrying it. `B1258` |
| `routes/cookbook_routes.py` | `set_servers` | `PUT /api/cookbook/servers` | the servers' only writer since the whole-state save stopped carrying them: which boxes this instance opens SSH to (each address through `validate_remote_host`, each port through `validate_ssh_port`), refused when made from an older list than the one on disk. `B1258` |
| `routes/diagnostics_routes.py` | `get_database_stats` | `GET /api/db/stats` | row counts |
| `routes/diagnostics_routes.py` | `get_diagnostic_bundle` | `GET /api/diagnostics/bundle` | the redacted support bundle |
| `routes/diagnostics_routes.py` | `get_diagnostics_logs` | `GET /api/diagnostics/logs` | server logs, which carry every user's activity |
| `routes/diagnostics_routes.py` | `get_rag_stats` | `GET /api/rag/stats` | collection sizes |
| `routes/diagnostics_routes.py` | `get_self_check` | `GET /api/diagnostics/self-check` | the boot self-check |
| `routes/diagnostics_routes.py` | `get_service_health` | `GET /api/diagnostics/services` | which subsystems answered |
| `routes/diagnostics_routes.py` | `list_auth_events` | `GET /api/diagnostics/auth-events` | the auth audit log — every account's sign-ins, refusals, role and privilege changes, filtered by either party. Read by the person keeping the instance up after something goes wrong, like the logs above it. `B684` |
| `routes/diagnostics_routes.py` | `list_evals` | `GET /api/diagnostics/evals` | the eval suites this build ships |
| `routes/diagnostics_routes.py` | `prometheus_metrics` | `GET /metrics` | the Prometheus scrape endpoint. `Law 16` clause 4 makes this the operator's to point where they like, which is exactly the operator tier |
| `routes/diagnostics_routes.py` | `run_eval` | `POST /api/diagnostics/evals/{name}/run` | runs one; it costs the instance's model budget |
| `routes/embedding_routes.py` | `setup_embedding_routes` | `—` | not a route: a router-level `dependencies=[Depends(require_admin)]` covering every route under `/api/embeddings`. One site, whole-surface reach — the shape `P11-02`'s refactor should prefer |
| `routes/font_routes.py` | `delete_custom_font` | `DELETE /api/fonts/custom/{filename}` | removes an uploaded font from every browser on the instance — the same act as adding one, undone. `B937`; the route keeps the upload's stored-name pattern and containment check on top of this gate |
| `routes/font_routes.py` | `upload_custom_font` | `POST /api/fonts/custom` | adds a font every browser on the instance loads. Fonts are instance-wide theme assets, so adding one is running the box, not using it. `P2-24`; the route keeps its own allowlist and content check on top of this gate |
| `routes/hwfit_routes.py` | `setup_hwfit_routes` | `—` | not a route: a router-level `dependencies=[Depends(require_admin)]` covering all five `/api/hwfit` routes — hardware detection on the serving host, or over SSH on a host the caller names. Host topology, like `list_gpus` above, and the choice of which box this instance opens SSH to. `B541`: until 2026-10-02 the middleware was the whole gate, and `/profiles` with no host was a directory-existence probe on the serving host for any signed-in account |
| `routes/model_routes.py` | `create_model_endpoint` | `POST /api/model-endpoints` | creates one, storing a provider API key |
| `routes/model_routes.py` | `delete_model_endpoint` | `DELETE /api/model-endpoints/{ep_id}` | deletes it |
| `routes/model_routes.py` | `discover_local` | `GET /api/discover` | LAN/local discovery, which makes outbound connections |
| `routes/model_routes.py` | `get_endpoint_dependents` | `GET /api/model-endpoints/{ep_id}/dependents` | what would break if an endpoint went away — the instance's settings that name it. The map tiered it `power-user` until `B683`; its one caller is the confirmation before `DELETE /api/model-endpoints/{ep_id}` (`admin.js`), which is the operator's act, so it is the operator's read |
| `routes/model_routes.py` | `ping_endpoints` | `GET /api/ping` | reachability of every configured endpoint |
| `routes/model_routes.py` | `probe_endpoint_models` | `GET /api/model-endpoints/{ep_id}/probe` | asks one endpoint what it serves |
| `routes/model_routes.py` | `probe_local_endpoints` | `GET /api/model-endpoints/probe-local` | scans loopback ports for local model servers |
| `routes/model_routes.py` | `probe_models` | `GET /api/probe` | probes them all |
| `routes/model_routes.py` | `probe_selected` | `POST /api/probe-selected` | probes a chosen subset |
| `routes/model_routes.py` | `test_model_endpoint` | `POST /api/model-endpoints/test` | tests a candidate endpoint, spending a call |
| `routes/model_routes.py` | `toggle_model_endpoint` | `PATCH /api/model-endpoints/{ep_id}` | enables or disables an endpoint for everyone |
| `routes/model_routes.py` | `update_hidden_models` | `PATCH /api/model-endpoints/{ep_id}/models` | changes what every user sees in the picker |
| `routes/model_routes.py` | `update_tools` | `POST /api/tools` | the instance-wide tool enablement map |
| `routes/personal_routes.py` | `api_personal_list` | `GET /api/personal` | lists the indexed personal documents — each file's name, size and path, and the directories the indexer is pointed at. The corpus the four writes below already reach. Tiered `only-because-nothing-finer-existed` on `require_admin` until `B1568`: an operator was given every write on the Knowledge index card and not the list, so the card was hidden from them. The index still has no owner column; that is the data-model question, and the operator tier does not change it |
| `routes/personal_routes.py` | `add_directory_to_rag` | `POST /api/personal/add_directory` | points the indexer at a host directory — filesystem reach, not document management |
| `routes/personal_routes.py` | `api_personal_reload` | `POST /api/personal/reload` | re-indexes the whole corpus |
| `routes/personal_routes.py` | `delete_file_from_rag` | `DELETE /api/personal/file` | drops one file from the index |
| `routes/personal_routes.py` | `remove_directory_from_rag` | `DELETE /api/personal/remove_directory` | un-points it |
| `routes/search/search_routes.py` | `list_searxng_engines` | `GET /api/search/engines` | which outside engines SearXNG is set to ask, and what each said last. `B3080` |
| `routes/shell_routes.py` | `list_packages` | `GET /api/cookbook/packages` | which optional serving packages are installed, locally or on the selected server. `B543` |
| `routes/shell_routes.py` | `tmux_attach` | `GET /api/shell/tmux-attach` | the command that opens one of the instance's tmux sessions in a terminal (or, `action=list`, lists them — `B913`): whether the server runs in a container, the uid its sessions belong to, the login name on a native install. It runs nothing — `B909`; the Forge's tasks are operator work and this is how they are reached. Every route in this file is on this gate since `B543` |
| `routes/skills_routes.py` | `get_builtin_skill` | `GET /api/skills/builtin/{name}` | the whole instruction block, override included — the same text the model is given. The read half of the pair below, gated at the same height for the same reason |
| `routes/skills_routes.py` | `list_builtin_skills` | `GET /api/skills/builtin` | the inventory of every built-in tool the agent has, with the first 240 characters of the instruction block each one is given. Gated by `P2-21` on 2026-09-18; until then it made no auth call at all, beside the PUT and DELETE below it |
| `routes/skills_routes.py` | `reset_builtin_override` | `DELETE /api/skills/builtin/{name}` | puts it back |
| `routes/skills_routes.py` | `set_builtin_override` | `PUT /api/skills/builtin/{name}` | rewrites a built-in skill's text for every user's agent |
| `routes/tts_routes.py` | `clear_tts_cache` | `POST /api/tts/clear-cache` | discards every cached speech clip on the instance — one directory, keyed by text, provider, model, voice and speed and never by person, so there is no owner scope to give it. The same act as the upload cleanup above, at the same height. `B540`: it made no privilege check until 2026-10-02, when a signed-in non-admin was measured emptying it |
| `routes/upload_routes.py` | `manual_cleanup` | `POST /api/upload/cleanup` | deletes expired uploads across all owners |
| `routes/upload_routes.py` | `upload_stats` | `GET /api/upload/stats` | aggregate upload storage |
| `routes/webhook/webhook_routes.py` | `create_webhook` | `POST /api/webhooks` | adds an outbound destination the instance will POST to |
| `routes/webhook/webhook_routes.py` | `delete_webhook` | `DELETE /api/webhooks/{webhook_id}` | removes one |
| `routes/webhook/webhook_routes.py` | `list_webhooks` | `GET /api/webhooks` | the outbound webhook inventory. All five reach `require_admin` under the alias `_require_admin`, which is why a grep for `require_admin(` finds none of them |
| `routes/webhook/webhook_routes.py` | `test_webhook` | `POST /api/webhooks/{webhook_id}/test` | fires a test delivery |
| `routes/webhook/webhook_routes.py` | `toggle_webhook` | `PATCH /api/webhooks/{webhook_id}` | enables or disables one |
| `routes/workstation_routes.py` | `_caller_runs_instance` | `—` | not a route: `GET /api/workstation/status` asks it whether to add the admin's view (`_caller_is_admin` until `B683`) — the address in effect and where it and the token came from, never the token. A 403 here means "no admin view", not a refusal; the status route itself is open to anyone signed in. Asked of `require_admin` rather than `is_admin` so rule C does not rise. `P20-02` |
| `routes/workstation_routes.py` | `workstation_backend` | `POST /api/workstation/backend` | the backend switch: saves the choice and starts that backend's services and stops the other's, where Pantheon has the host's Docker. Running the box. `B1478` |
| `routes/workstation_routes.py` | `workstation_check` | `POST /api/workstation/check` | *Check now*: asks the workstation whether it answers, even while it is switched off, and pushes the admin's `sudo` setting to the daemon when it differs. Running the box. `P20-02` |
| `routes/workstation_routes.py` | `workstation_machine_act` | `POST /api/workstation/machines/{service}/{action}` | start, stop or restart one of the workstation's services, through the host's Docker where the operator gave Pantheon it; only those services, only those three acts. Running the box. `B1478` |
| `routes/workstation_routes.py` | `workstation_machine_logs` | `GET /api/workstation/machines/{service}/logs` | the last lines one workstation service wrote. Logs. `B1478` |
| `routes/workstation_routes.py` | `workstation_machines` | `GET /api/workstation/machines` | the workstation's own containers in Pantheon's compose project — each one's state — or the sentence naming the host-Docker opt-in. Running the box. `B1478` |

## B · what gates the fifteen quiet route files (`P11-02d`)

One row per route, **142 routes across the fifteen files** (re-derived 2026-10-01 with
`B937`'s delete: the checker counted 97 before it, so the 96 written here on 2026-09-30
with `P2-24`'s two was already one behind; it said 88 before that). Five of the fifteen make no
auth call of their own — `routes/font_routes.py` was the sixth until `P2-24` — and the other ten do.

The `gate` column is derived, never asserted, and reads as a chain:

- **`middleware`** — `AuthMiddleware` in `app.py` and nothing else. A session or a
  bearer token is required; **any** signed-in user gets through.
- **`exempt`** — the route's method on its path is in `AUTH_EXEMPT_EXACT` (or the
  path matches a pattern or the `/static` prefix), so no authentication is required at
  all. Since `B542` `_is_auth_exempt` takes **the method and the path**: an entry names
  the methods it exempts, and a write on a path listed for its read meets the middleware.
- **`+ name`** — the handler reaches that auth function, directly or through a helper
  in the same module, or the router carries it as a `Depends`. Reachability, because
  the call is usually one helper away: `assistant_routes.py` calls `get_current_user`
  from a one-line `_owner()` and a per-handler grep reports all six of its routes as
  ungated.

The `intended` column is a verdict and must begin `yes` or `no`. A `no` must name a
`Bxxx`; the checker fails on one that does not, so a hole cannot sit in this table
unfiled. **There are no `no`s.** The last two were `B542`'s, closed 2026-10-26; `B540` and `B541` were the other five until 2026-10-02.

#### `routes/assistant_routes.py`

Every handler reaches `get_current_user` through a one-line `_owner()` helper. A per-handler grep sees none of them, which is how six gated routes were counted as unknowns.

routes: 6

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/assistant/session` | `get_assistant_session` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `GET /api/assistant/settings` | `get_assistant_settings` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `PATCH /api/assistant/settings` | `update_assistant_settings` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `POST /api/assistant/run/{task_id}` | `run_check_in_now` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `GET /api/assistant/run-status/{task_id}` | `run_status` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `GET /api/assistant/available-timezones` | `list_timezones` | `middleware` | yes — a static list of zone names; there is nothing here to scope. |

#### `routes/auth_routes.py`

The largest file in the fifteen and the one that matters most. Until `B543` (2026-10-26) every admin route here but the four role routes was gated **by hand** — `_get_current_user` + `auth_manager.is_admin`, written out — so a `require_admin` audit saw nothing in the whole user-administration surface. All of them are `require_admin` now, which is why § A gained 21 rows from this file and rule C's ratchet fell by 21. The one `+ is_admin` left is `GET /api/auth/settings`: an exempt read whose handler hands an admin the full set and everyone else a scrubbed copy, which is a decision about what to show, not a gate.

The four role routes (`P11-02`) were the first here on `require_admin`, and they are the reason § A's superuser tier moved from 37 to 41 and this file's count from 35 to 39.

routes: 72

| route | handler | gate | intended |
|---|---|---|---|
| `POST /api/auth/setup` | `first_run_setup` | `exempt` | yes — first-run account creation; it must work before anyone can log in. Rate-limited 3/300. |
| `POST /api/auth/signup` | `signup` | `exempt` | yes — signup, and it refuses when open signup is off. Rate-limited 3/300. |
| `POST /api/auth/login` | `login` | `exempt` | yes — the login route. Rate-limited 15/60; `FORBIDDEN.md` Part 2 keeps that limiter. |
| `POST /api/auth/logout` | `logout` | `exempt` | yes — clearing your own cookie cannot require the cookie to be valid. |
| `GET /api/auth/status` | `auth_status` | `exempt` | yes — the login page asks whether setup is needed. |
| `GET /api/auth/policy` | `auth_policy` | `middleware` | yes — password policy, behind the session. Not exempt, and does not need to be. |
| `POST /api/auth/change-password` | `change_password` | `middleware + _get_current_user` | yes — self-service; it changes only the caller's own password. |
| `POST /api/auth/2fa/setup` | `totp_setup` | `middleware + _get_current_user` | yes — self-service TOTP enrolment for the caller. |
| `POST /api/auth/2fa/confirm` | `totp_confirm` | `middleware + _get_current_user` | yes — self-service. |
| `POST /api/auth/2fa/disable` | `totp_disable` | `middleware + _get_current_user` | yes — self-service. |
| `GET /api/auth/2fa/status` | `totp_status` | `middleware + _get_current_user` | yes — self-service. |
| `GET /api/auth/users` | `list_users` | `middleware + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/auto-approve` | `list_auto_approve` | `middleware + require_admin` | yes — every open Auto-approve acceptance across every person's chats and hires: who lifted which gate where. Another person's data, and an admin's question (`B1705`). |
| `POST /api/auth/auto-approve/withdraw` | `withdraw_auto_approve` | `middleware + get_current_user + require_admin` | yes — turns another person's chat back to Manual approve or makes their hire ask again. Only ever turns a gate back on, but it acts on someone else's chat or hire, so admin (`B1705`). |
| `POST /api/auth/users` | `admin_create_user` | `middleware + get_current_user + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `PUT /api/auth/users/{username}/privileges` | `update_user_privileges` | `middleware + get_current_user + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `PUT /api/auth/users/{username}/rename` | `rename_user` | `middleware + get_current_user + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/roles` | `list_roles` | `middleware + require_admin` | yes — the role catalogue plus the two key registries a panel needs to render an editor. `P11-02`. |
| `PUT /api/auth/roles/{name}` | `upsert_role` | `middleware + get_current_user + require_admin` | yes — defining a role is granting a privilege to everyone who holds it. `P11-02`. |
| `DELETE /api/auth/roles/{name}` | `remove_role` | `middleware + get_current_user + require_admin` | yes — deleting a role revokes it from every user holding it, in one write. `P11-02`. |
| `PUT /api/auth/users/{username}/role` | `set_user_role` | `middleware + get_current_user + require_admin` | yes — assigning somebody else's role. `P11-02`. |
| `PUT /api/auth/users/{username}/admin` | `set_user_admin` | `middleware + get_current_user + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `POST /api/auth/signup-toggle` | `toggle_signup` | `middleware + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `PUT /api/auth/open-signup` | `set_signup_enabled` | `middleware + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `DELETE /api/auth/users` | `admin_delete_user` | `middleware + get_current_user + require_admin` | yes — admin is right for this, and since `B543` it is `require_admin` that says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/features` | `get_features` | `exempt` | yes — the feature flags the pre-login page renders from. Read only, no secrets. |
| `POST /api/auth/features` | `set_features` | `middleware + require_operator` | yes — `B542`: the exemption names GET only now, so the write meets the middleware like any route, and the operator gate (`B543`; `require_operator` since `B683`) behind it. It was exempt with only the handler's own check in front of the instance's feature flags. |
| `GET /api/auth/settings` | `get_settings` | `exempt + _get_current_user + is_admin` | yes — exempt on purpose, and it scrubs: an admin gets the full set, everyone else a copy with secrets blanked. The scrub is the control, and it is in the handler where it belongs. |
| `POST /api/auth/networks/check` | `check_networks` | `middleware + require_operator` | yes — the operator's (`B683`: an admin, or a person an admin let run the instance), and since `B543` a shared gate says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/networks/agent` | `network_agent_health` | `middleware + require_operator` | yes — the operator's (`B683`: an admin, or a person an admin let run the instance), and since `B543` a shared gate says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/networks/guard` | `host_guard_rules` | `middleware + require_operator` | yes — the operator's (`B683`: an admin, or a person an admin let run the instance), and since `B543` a shared gate says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/networks/devices` | `network_devices` | `middleware + require_operator` | yes — the operator's (`B683`: an admin, or a person an admin let run the instance), and since `B543` a shared gate says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `POST /api/auth/networks/devices/name` | `name_network_device` | `middleware + require_operator` | yes — the operator's (`B683`: an admin, or a person an admin let run the instance), and since `B543` a shared gate says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/settings/flag-sources` | `settings_flag_sources` | `middleware + require_operator` | yes — the operator's (`B683`: an admin, or a person an admin let run the instance), and since `B543` a shared gate says so: the hand-rolled `_get_current_user` + `is_admin` it used is gone from this file. |
| `GET /api/auth/settings/ranges` | `settings_ranges` | `middleware + require_operator` | yes — `B1539`: the bounds of settings only an admin writes; read by the admin's Settings fields. |
| `GET /api/auth/settings/limit-sources` | `settings_limit_sources` | `middleware + require_operator` | yes — `B2514`: what each limit is now and which layer decided it, which reports the deploy environment as `/settings/flag-sources` does; writing the limits stays `require_admin` (`POST /api/auth/settings`). |
| `POST /api/auth/settings` | `set_settings` | `middleware + require_admin` | yes — `B542`: exempt for GET only now, so the write that sets every app setting, credentials included, needs a session, and `require_admin` (`B543`) behind it. |
| `GET /api/auth/integrations` | `list_integrations_route` | `middleware + require_user` | yes — `B1573`: anyone signed in, because a connection is its owner's (`P27-02`) and a member owns them too; the route answers and changes only the caller's own (another's is 404) and the shared (read-only, 403 naming whose), refuses `shared: true` from anyone the server does not call for, and a member's own is called from their workstation, never by the server (`integrations.calls_from_server`). |
| `GET /api/auth/integrations/presets` | `list_presets` | `exempt` | yes — preset templates with `api_key` stripped in the comprehension; nothing instance-specific. |
| `POST /api/auth/integrations` | `create_integration` | `middleware + require_user` | yes — `B1573`: anyone signed in, because a connection is its owner's (`P27-02`) and a member owns them too; the route answers and changes only the caller's own (another's is 404) and the shared (read-only, 403 naming whose), refuses `shared: true` from anyone the server does not call for, and a member's own is called from their workstation, never by the server (`integrations.calls_from_server`). |
| `PUT /api/auth/integrations/{integration_id}` | `update_integration_route` | `middleware + get_current_user + require_user` | yes — `B1573`: anyone signed in, because a connection is its owner's (`P27-02`) and a member owns them too; the route answers and changes only the caller's own (another's is 404) and the shared (read-only, 403 naming whose), refuses `shared: true` from anyone the server does not call for, and a member's own is called from their workstation, never by the server (`integrations.calls_from_server`). |
| `DELETE /api/auth/integrations/{integration_id}` | `delete_integration_route` | `middleware + get_current_user + require_user` | yes — `B1573`: anyone signed in, because a connection is its owner's (`P27-02`) and a member owns them too; the route answers and changes only the caller's own (another's is 404) and the shared (read-only, 403 naming whose), refuses `shared: true` from anyone the server does not call for, and a member's own is called from their workstation, never by the server (`integrations.calls_from_server`). |
| `POST /api/auth/integrations/{integration_id}/test` | `test_integration_route` | `middleware + require_user` | yes — `B1573`: the caller's own or a shared one (`P27-02`). A member's own is asked from their workstation, as their agent calls it; one the server calls is tested by the server only for a caller it makes such requests for (`integrations.server_calls_for`, the tool policy's answer for `api_call`), anyone else 403 in a sentence. |
| `GET /api/auth/profile` | `read_own_profile` | `middleware + require_user` | yes — 2026-10-31: the caller's own profile and nobody else's; the handler takes the account from the session and has no username parameter. |
| `PUT /api/auth/profile` | `update_own_profile` | `middleware + require_user` | yes — 2026-10-31: the caller's own profile and nobody else's; the handler takes the account from the session and has no username parameter. Each field is checked (`clean_profile`) before it is kept. |
| `POST /api/auth/profile/avatar` | `upload_own_avatar` | `middleware + require_user` | yes — 2026-10-31: the caller's own profile and nobody else's; the handler takes the account from the session and has no username parameter. At most 2 MB, PNG/JPEG/GIF/WebP by their magic bytes, kept under a random name beside `auth.json`. |
| `DELETE /api/auth/profile/avatar` | `remove_own_avatar` | `middleware + require_user` | yes — 2026-10-31: the caller's own profile and nobody else's; the handler takes the account from the session and has no username parameter. |
| `GET /api/auth/avatar/{username}` | `read_avatar` | `middleware + require_admin + require_user` | yes — 2026-10-31: anyone signed in may see a picture its person shows them, which is what a picture is for; since `B2552` its person may narrow that, and `require_admin` only lets an admin see past the narrowing, it refuses nobody. With no session the gate refuses. The stored name must be a bare file name or it is 404. |
| `GET /api/auth/profile-policy` | `read_profile_policy` | `middleware + require_admin` | yes — `B2552`: the install's profile rules are the admin's to read. |
| `PUT /api/auth/profile-policy` | `write_profile_policy` | `middleware + require_admin` | yes — `B2552`: and the admin's to change. |
| `GET /api/auth/me/export` | `export_my_data` | `middleware + get_current_user` | yes — `B2450`: the caller's own data and nobody else's, one zip; the handler takes the account from the session, has no username parameter, and refuses an API token or the assistant's loopback (`request_is_a_person`). GDPR 15 and 20. |
| `POST /api/auth/me/delete` | `delete_my_account` | `middleware + get_current_user` | yes — `B2450`: closes the caller's own account and erases everything of theirs. Asks the password again, refuses an API token or the assistant's loopback, and the last admin can't close theirs. GDPR 17. |
| `GET /api/auth/held-names` | `list_held_names` | `middleware + require_admin` | yes — `B2450`: names held by deleted accounts and the deletion record. Who was here is the instance's business, so admin. |
| `POST /api/auth/held-names/{username}/erase` | `erase_held_name` | `middleware + get_current_user + require_admin` | yes — `B2450`: erases another person's leftover data and frees the name. Admin, and refused while an account has the name. |
| `GET /api/auth/retired` | `list_retired_copies` | `middleware + require_admin` | yes — `B2453`: what a migration retired, by name, reason, file names and size; never the contents. Admin. |
| `DELETE /api/auth/retired/{name}` | `purge_retired_copy` | `middleware + get_current_user + require_admin` | yes — `B2453`: the one way a retired copy is ever deleted. Admin, a person rather than a token or the assistant, and the name must match a retired folder. |
| `GET /api/auth/keys` | `key_status` | `middleware + require_admin` | yes — `B2454`: two booleans, whether either key's rotation is open. Admin. |
| `POST /api/auth/keys/rotate` | `rotate_keys` | `middleware + get_current_user + require_admin` | yes — `B2454`: every secret on the instance, so admin, a person, and the admin's password asked again. |
| `POST /api/auth/sessions/revoke-all` | `sign_everyone_out` | `middleware + get_current_user + require_admin` | yes — `B2454`: signs every other person out. Admin and a person; it keeps the caller's own session. |
| `GET /api/auth/require-2fa` | `get_require_2fa` | `middleware + require_admin` | yes — `B2455`: the switch and who has no second factor. Admin. |
| `PUT /api/auth/require-2fa` | `set_require_2fa` | `middleware + get_current_user + require_admin` | yes — `B2455`: admin and a person, password asked again, and the admin's own second factor first so it can't lock them out. |
| `PUT /api/auth/session-idle` | `set_session_idle` | `middleware + get_current_user + require_admin` | yes — `B2740`: admin and a person, password asked again. Read from `GET /api/auth/policy`, which every signed-in person may. |
| `POST /api/auth/activity` | `person_is_here` | `middleware` | yes — `B2740`: acts on the caller's own cookie session and no other; a token has none, so it is told 401. |
| `GET /api/auth/sso/oidc/start` | `sso_oidc_start` | `exempt + _get_current_user` | yes — `B2456`: a sign-in door, so nobody has a session yet. 404 until an admin turns single sign-on on; rate limited like the password sign-in, and with `link=1` it needs the caller's own session and links only that account. |
| `GET /api/auth/sso/oidc/callback` | `sso_oidc_callback` | `exempt` | yes — `B2456`: a sign-in door, so nobody has a session yet. 404 until an admin turns single sign-on on; the answer must carry a state this browser started (the binding cookie), used once, and an ID token signed by the provider's published key for this client and nonce. |
| `GET /api/auth/sso/saml/start` | `sso_saml_start` | `exempt + _get_current_user` | yes — `B2456`: a sign-in door, so nobody has a session yet. 404 until an admin turns single sign-on on; sends the browser to the identity provider; with `link=1` it needs the caller's own session. |
| `POST /api/auth/sso/saml/acs` | `sso_saml_acs` | `exempt` | yes — `B2456`: a sign-in door, so nobody has a session yet. 404 until an admin turns single sign-on on; only a response signed with the provider's certificate, answering a request this browser started, issued to this address and audience and still in date, signs anyone in. |
| `GET /api/auth/sso/saml/metadata` | `sso_saml_metadata` | `exempt` | yes — `B2456`: public by nature, the addresses and entity ID an identity provider is given. 404 while SAML is off. |
| `GET /api/auth/sso` | `get_sso_config` | `middleware + require_admin` | yes — `B2456`: the set-up, client secret shown only as set. Admin. |
| `PUT /api/auth/sso` | `set_sso_config` | `middleware + get_current_user + require_admin` | yes — `B2456`: who can sign in, so admin, a person, and the admin's password asked again. |
| `GET /api/auth/sso/links` | `my_sso_links` | `middleware + _get_current_user` | yes — `B2456`: which sign-ins are linked to the caller's own account; no username parameter. |
| `DELETE /api/auth/sso/links/{kind}` | `unlink_my_sso` | `middleware + _get_current_user` | yes — `B2456`: unlinks a sign-in from the caller's own account and nobody else's. |

#### `routes/chat_routes.py`

The router carries `dependencies=[Depends(require_chat_api_token_scope)]`, so every route below gets it whether or not the handler mentions auth, and every session route reaches `_verify_session_owner` (imported from `routes/session_routes.py`). `P11-02d` named `chat_routes.py:338/367` as the admin check; those two lines are `_candidate_index` and `_message_plain_text`. The real admin check is `owner_is_admin` at 481 and 510, reached only from `chat_stream`, and it gates workspace binding rather than the route.

routes: 17

| route | handler | gate | intended |
|---|---|---|---|
| `POST /api/chat/next-step` | `next_step_suggestion` | `middleware + _verify_session_owner + require_chat_api_token_scope` | yes (`B1739`) — `_verify_session_owner` refuses another user's session, and refuses "not yours" and "no such session" identically. It asks the session's own model (the endpoint the caller's chat already uses) for one sentence and returns only that sentence; nothing is stored. |
| `GET /api/chat/reasoning-effort` | `reasoning_effort_levels` | `middleware + effective_user + owner_filter + require_chat_api_token_scope` | yes — the chat scope, as `agent-limits`, because it answers for the caller's own next send: whether the selected model takes a reasoning effort and how each level reaches it. `effective_user` then `owner_filter` scope the endpoint lookup to the caller's endpoints; the answer is string matching on the model name and URL, names no endpoint, host or key, and sends no request (`src/reasoning_effort.py`). |
| `GET /api/chat/model-room` | `model_room` | `middleware + effective_user + owner_filter + require_chat_api_token_scope` | yes — the chat scope, as `reasoning-effort`, because it answers for the caller's own next send: whether the selected local model has to unload another from its model server first (`B2510`, `src/model_swap.plan`). `effective_user` then `owner_filter` scope the lookup to the caller's registered endpoints, and only a registered endpoint is read (a URL nobody registered gets an empty answer and no request); the read is the server's own model list, and the answer names models and the server's kind, never its address or key. It unloads nothing. |
| `GET /api/chat/agent-limits` | `agent_limits` | `middleware + effective_user + owner_filter + require_chat_api_token_scope` | yes (`P7-10`) — the chat scope, as `chat_stream`, because it answers for the caller's own next agent run: the two loop caps and whether the selected endpoint is local. `effective_user` then `owner_filter` scope the endpoint lookup to the caller's endpoints, and the answer names no endpoint, host or key. |
| `POST /api/chat` | `chat_endpoint` | `middleware + _verify_session_owner + effective_user + owner_filter + require_api_token_scope + require_chat_api_token_scope` | yes — token scope, then `effective_user`, then `owner_filter` on every row it reads. |
| `POST /api/chat_stream` | `chat_stream` | `middleware + _verify_session_owner + effective_user + get_current_user + owner_filter + owner_is_admin + require_api_token_scope + require_chat_api_token_scope` | yes — the same, plus `owner_is_admin` before any workspace is bound. |
| `GET /api/chat/resume/{session_id}` | `chat_resume` | `middleware + _verify_session_owner + require_chat_api_token_scope` | yes — `_verify_session_owner` refuses another user's session, and refuses "not yours" and "no such session" identically. |
| `POST /api/chat/stop/{session_id}` | `chat_stop` | `middleware + _verify_session_owner + require_chat_api_token_scope` | yes — `_verify_session_owner` refuses another user's session, and refuses "not yours" and "no such session" identically. |
| `POST /api/chat/steer/{session_id}` | `chat_steer` | `middleware + _verify_session_owner + effective_user + require_chat_api_token_scope` | yes — `_verify_session_owner` refuses another user's session, and refuses "not yours" and "no such session" identically. `effective_user` names whose Apollo a word meant for Apollo goes to (`B3010`). |
| `GET /api/chat/stream_status/{session_id}` | `chat_stream_status` | `middleware + _verify_session_owner + require_chat_api_token_scope` | yes — `_verify_session_owner` refuses another user's session, and refuses "not yours" and "no such session" identically. |
| `GET /api/search` | `search_messages` | `middleware + effective_user + require_chat_api_token_scope` | yes — `effective_user`, and the query is filtered to that owner's messages. |
| `POST /api/rewrite` | `rewrite_message` | `middleware + _verify_session_owner + require_chat_api_token_scope` | yes — `_verify_session_owner` refuses another user's session, and refuses "not yours" and "no such session" identically. |
| `GET /api/tool-allow-rules` | `list_tool_allow_rules` | `middleware + require_chat_api_token_scope + require_user + storage_owner_for_request` | yes — `require_user` 403s a bearer token outright, then `storage_owner_for_request` scopes the rows. |
| `POST /api/tool-allow-rules` | `create_tool_allow_rule` | `middleware + require_chat_api_token_scope + require_user + storage_owner_for_request` | yes — same pair, and these rules decide what the agent may run without asking. |
| `DELETE /api/tool-allow-rules/{rule_id}` | `delete_tool_allow_rule` | `middleware + require_chat_api_token_scope + require_user + storage_owner_for_request` | yes — same pair. |
| `GET /api/tool-approval-grants/{session_id}` | `list_tool_approval_grants` | `middleware + _verify_session_owner + require_chat_api_token_scope + require_user` | yes (`P7-09`) — `require_user` 403s a bearer token, then `_verify_session_owner` refuses another owner's chat and refuses "not yours" and "no such session" identically, so the listing cannot be used to probe which chats exist. |
| `DELETE /api/tool-approval-grants/{session_id}` | `revoke_tool_approval_grants` | `middleware + _verify_session_owner + require_chat_api_token_scope + require_user` | yes (`P7-09`) — the same pair. Revoking is a tightening, but listing is not, and both doors are the same door. |

#### `routes/cleanup/cleanup_routes.py`

routes: 2

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/cleanup/preview` | `cleanup_preview` | `middleware + get_current_user` | yes — `get_cleanup_preview(owner=user)`; a caller sees only their own sessions. |
| `POST /api/cleanup` | `cleanup_endpoint` | `middleware + get_current_user` | yes — `cleanup_sessions(owner=user)`; it archives and deletes only the caller's own. |

#### `routes/compare/compare_routes.py`

routes: 3

| route | handler | gate | intended |
|---|---|---|---|
| `POST /api/compare/record` | `record_comparison` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `GET /api/compare/history` | `list_comparisons` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `DELETE /api/compare/{comp_id}` | `delete_comparison` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |

#### `routes/editor_draft_routes.py`

routes: 5

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/editor-drafts` | `list_drafts` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `GET /api/editor-drafts/{draft_id}` | `get_draft` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `POST /api/editor-drafts` | `create_draft` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `PUT /api/editor-drafts/{draft_id}` | `update_draft` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `DELETE /api/editor-drafts/{draft_id}` | `delete_draft` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |

#### `routes/emoji_routes.py`

routes: 1

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/emoji/{code}.svg` | `emoji_svg` | `middleware` | yes — vendored OpenMoji bytes that ship with the product, re-sanitised on the way out. Login-gated by the middleware and nothing finer is owed. |

#### `routes/font_routes.py`

routes: 4

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/fonts/custom` | `list_custom_fonts` | `middleware` | yes — the font names under `static/fonts/custom` (which `AUTH_EXEMPT_PREFIXES` already serves to the same audience) and under `DATA_DIR/fonts`, plus the upload's allowlist. Login is the right bar. |
| `POST /api/fonts/custom` | `upload_custom_font` | `middleware + get_current_user + require_operator` | yes — `P2-24`. The operator's (`B683`), because a font is loaded by every browser on the instance; `get_current_user` resolves the `P12-01` byte cap for the person uploading. |
| `GET /api/fonts/custom/{filename}` | `get_custom_font` | `middleware` | yes — `P2-24`. An uploaded font, served to anyone signed in because every signed-in theme may use it; a fixed name pattern, a fixed `font/*` type, `nosniff` and `attachment`. |
| `DELETE /api/fonts/custom/{filename}` | `delete_custom_font` | `middleware + require_operator` | yes — `B937`. The operator's, as for adding one: a font is every browser's. Only a name the upload could have stored, only inside `DATA_DIR/fonts`; a hand-dropped font is the operator's file and is not removable here. |

#### `routes/hwfit_routes.py`

Four take `host` and `ssh_port` and run hardware detection over SSH against them — or, with no host, on the serving host itself; the fifth (`P23-07`) only reports the catalogue refresh. `GET /api/cookbook/gpus` answers the same question behind `require_admin`, and `routes/codex_routes.py`'s `_require_cookbook_scope` writes down why. Since `B541` the router carries the same gate, so a fifth route here is gated on the commit that adds it; § E holds every route in the tree that reaches a caller-named host to that.

routes: 5

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/hwfit/system` | `get_system` | `middleware + require_operator` | yes — `B541`. `?host=user@server` makes the instance open SSH to a host the caller names; the operator's (`B683`), as `GET /api/cookbook/gpus` is for the same question. The SSRF validators still run behind the gate. |
| `GET /api/hwfit/models` | `get_models` | `middleware + require_operator` | yes — `B541`. Same `host`/`ssh_port` pair, same detection path; `refresh_catalog=1` also starts a HuggingFace catalogue refresh on the instance's paced outbound budget — since `P23-07` in a thread, one at a time and at most once per five minutes. |
| `GET /api/hwfit/profiles` | `get_serve_profiles` | `middleware + require_operator` | yes — `B541`. Same, and `model_path` runs `test -d` / `find` on the target, the serving host when no host is named. |
| `GET /api/hwfit/image-models` | `get_image_models` | `middleware + require_operator` | yes — `B541`. Same. |
| `GET /api/hwfit/catalog-refresh` | `get_catalog_refresh` | `middleware + require_operator` | yes — `P23-07`. Where the background catalogue refresh `refresh_catalog=1` starts is (`idle`/`running`/`done`/`failed`, with counts); the Forge follows it to redraw. Reads no host and starts nothing. |

#### `routes/prefs_routes.py`

routes: 3

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/prefs` | `get_all_prefs` | `middleware + get_current_user` | yes — keyed by caller inside one shared prefs file; `check-config-writes.py` already classes that file `guarded`. |
| `GET /api/prefs/{key}` | `get_pref` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `PUT /api/prefs/{key}` | `set_pref` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |

#### `routes/search/search_routes.py`

`services/search/core.py:60` calls `GET /api/search/config` *"the unauthenticated `GET /api/search/config` route"*. It is not unauthenticated — the path is in neither `AUTH_EXEMPT_EXACT` nor the `/static` prefix, so AuthMiddleware requires a session. The scrubbing that comment justifies is right and worth keeping; the sentence about who can reach it is wrong.

routes: 5

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/search/config` | `get_search_settings` | `middleware` | yes — login-gated, and `get_search_config` strips every string-valued credential before returning. The docstring calling this route unauthenticated is wrong; the scrub it justifies is not. |
| `POST /api/search` | `do_web_search` | `middleware` | yes — any signed-in user may search. It spends the operator's provider quota with no per-user ceiling, which is `P12-05`'s job and not a hole: the limiter this needs does not exist yet for anyone. |
| `GET /api/search/providers` | `list_search_providers` | `middleware` | yes — provider ids and an `available` boolean; key *presence*, never a key. |
| `GET /api/search/engines` | `list_searxng_engines` | `middleware + require_operator` | yes — `B3080`: which outside engines this instance is set to ask and what each said last, for the Settings fields that write them. Runs no search. |
| `POST /api/search/query` | `search_with_provider` | `middleware` | yes — as `POST /api/search`, with the provider named. Same `P12-05` note. |

#### `routes/signature_routes.py`

routes: 3

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/signatures` | `list_signatures` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |
| `POST /api/signatures` | `create_signature` | `middleware + get_current_user` | yes — owner-scoped, and the PNG magic and size caps `FORBIDDEN.md` Part 2 lists are enforced in the handler. |
| `DELETE /api/signatures/{sig_id}` | `delete_signature` | `middleware + get_current_user` | yes — owner-scoped; the handler resolves the caller and filters on it. |

#### `routes/stt_routes.py`

routes: 2

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/stt/stats` | `get_stt_stats` | `middleware` | yes — counters for a local service; no per-user data in them. |
| `POST /api/stt/transcribe` | `transcribe_audio` | `middleware + get_current_user` | yes — a signed-in user transcribing their own audio, capped by `stt_max_audio_bytes`; `B932`: `get_current_user` resolves that cap for the person uploading (`P12-01`'s role layer), not for nobody. |

#### `routes/tts_routes.py`

routes: 12

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/tts/policy` | `speech_policy` | `middleware + get_current_user` | yes — resolves read access to the named source chat through `chat_access`, then returns only whether its current label or local-only space requires device-local speech. Locked chats refuse; absent provenance stays local. The response is not cached. `B3301`. |
| `GET /api/tts/stats` | `get_tts_stats` | `middleware + get_current_user` | yes — counters for a local service, and which voice the caller will hear. `B1728`: `get_current_user` finds the caller's own Conversation voice (`personal_voice.choice_for`), never anyone else's, and `?warm=1` loads only that voice. `?for=server` is the server's voice, which Settings → Voice shows: a provider, a model and a voice, nothing kept per person. |
| `GET /api/tts/voices` | `get_tts_voices` | `middleware` | yes — `B1730`. The voices on this server a person may choose for their own, whether each speaks here now and why not, and the server's voice. Names and labels only: it reads no person's choice, and Chatterbox's list is the sidecar's voices folder, which the operator fills. |
| `POST /api/tts/synthesize` | `synthesize_speech` | `middleware + get_current_user` | yes — a signed-in user synthesising their own text, in the voice they chose for themselves (`B1728`): `get_current_user` finds whose choice to read. A "Hear it" preview names its own voice in the body and keeps nothing. |
| `POST /api/tts/clear-cache` | `clear_tts_cache` | `middleware + require_operator` | yes — `B540`. An instance-wide mutation, so the operator's (`B683`), at the height of the same act on uploads (`POST /api/upload/cleanup`). There is no owner to scope it to — nothing records whose clip is whose — and the product's one caller runs it after an admin-only voice change. |
| `POST /api/tts/stream` | `open_speech_stream` | `middleware + get_current_user` | yes — `B2638`. A signed-in user starting their own text, in their own voice, as `POST /api/tts/synthesize`; the ticket it answers is theirs (`get_current_user`), a random 24-character name, and lasts a minute unread. |
| `GET /api/tts/stream/{ticket}` | `read_speech_stream` | `middleware + get_current_user` | yes — `B2638`. Plays a ticket once, to the person who opened it and nobody else (`speech_stream.take` compares `get_current_user`); a ticket read or expired is a 404. |
| `GET /api/tts/elevenlabs` | `elevenlabs_state` | `middleware + require_admin` | yes — `B2636`. Settings → Voice is an admin's; says only whether a key is saved. |
| `POST /api/tts/elevenlabs/key` | `save_elevenlabs_key` | `middleware + require_admin` | yes — `B2636`. The key every voice on the instance spends from, sealed with the install's key, never read back. |
| `DELETE /api/tts/elevenlabs/key` | `clear_elevenlabs_key` | `middleware + require_admin` | yes — `B2636`. |
| `GET /api/tts/elevenlabs/voices` | `elevenlabs_voices` | `middleware + require_admin` | yes — `B2636`. The account's voices, its owner's clones among them, for the admin choosing the server's voice. |
| `GET /api/tts/elevenlabs/models` | `elevenlabs_models` | `middleware + require_admin` | yes — `B2636`. |

#### `routes/workspace_routes.py`

The only file of the fifteen that makes a real privilege decision of its own: both routes refuse a caller `owner_is_admin` says no to, which is an admin check spelled a fourth way (`B543`).

routes: 2

| route | handler | gate | intended |
|---|---|---|---|
| `GET /api/workspace/browse` | `browse` | `middleware + get_current_user + owner_is_admin` | yes — refused unless `owner_is_admin`; browsing the host filesystem is correctly the strictest gate in these fifteen files. |
| `GET /api/workspace/vet` | `vet` | `middleware + get_current_user + owner_is_admin` | yes — same gate, same reason. |

## C · what this map is for

`P11-02` keeps `is_admin` as the superuser role *"because 103 call sites depend on it
and rewriting them all at once is how this goes wrong."* That reasoning holds at 107,
and the tables above say which of the 107 the rewrite can actually leave alone.

**Re-measured 2026-09-18 after `P11-02` landed: 111, not 107**, and the four new ones are
`P11-02`'s own role-management routes. They are gated with `require_admin` rather than
this file's hand-rolled pattern, so the population that this map covers grew by exactly
the number of admin decisions added — which is the behaviour the map was built to give.
The paragraph above is about the 107 that predate roles; the counts below are live.

- **136 superuser sites do not move.** They are already right. (`B1573` took five off the tier: the
  API-integration routes answer each person's own, so they ask `require_user`, § B.)
- **An `operator` overlay on `DEFAULT_PRIVILEGES` was the phase's return, and since
  `B683` it is there:** 0 operator sites are left on `require_admin`, and none of the
  136 superuser sites moved. The only way to let someone keep the instance up was to make
  them the owner; now `can_run_instance` is declared, and every site of the tier asks
  `require_operator` (§ G). (Both counts in the one spelling `check-auth-map.py` checks
  wherever it appears: this sentence said *"48 gates … the 37"* through every gate
  added after it was written, and it is the sentence this section concludes from —
  `B1143`.)
- **0 power-user sites: they were one privilege key.** `allowed_models` already existed
  in `DEFAULT_PRIVILEGES` and the endpoint list did not consult it; since `B683` it does,
  for everyone signed in.
- **21 only-because-nothing-finer-existed sites are not an auth job at all.** Contacts
  and presets need an owner column (and the personal index, whose list moved to § G
  with its writes in `B1568` — the operator tier, not an ownership answer); the diagnostics receipts need an
  owner scope. Changing the gate before the store has an owner would swap one wrong
  answer for another.

And before any of it: **the other admin gates in § A's preamble.** `P11-02c`
already exists for the `_ADMIN_TOOLS` name collision *"one grep away from a serious
mistake during an RBAC refactor"*. These were the same hazard in a different spelling;
`B543` folded the user-administration surface and the shell's copy into `require_admin`,
and what rule C still counts is `owner_is_admin` and the `is_admin`
calls outside a request.

## E · a host the caller names is the operator's to reach (`B541`)

Every route in the tree — not only § B's fifteen files — whose handler reaches
`validate_remote_host`, `validate_ssh_port` or `run_ssh_command` must also reach
`require_admin` or, since `B683`, `require_operator` — the operator's gate, which is
`require_admin` with one more door for a person an admin let run the instance. The two validators are the `FORBIDDEN.md` Part 2 SSRF control on a
caller-chosen target, so reaching one marks a route that will open a connection to a
box its caller picked; the third opens the SSH session itself. Reach is the same
closure § B uses: the module's own call graph, plus every `Depends(f)` on the router
or the route's decorator. The Codex cookbook routes count as gated because
`_require_cookbook_scope` reaches `require_operator` for a cookie session; an API token
there is held to its `cookbook:*` scope instead, which is that helper's documented
design.

`B541` is why this exists: four `/api/hwfit/*` routes opened SSH to a host any
signed-in account named, while `GET /api/cookbook/gpus` — one directory away, the same
question — was admin-only. Nobody had compared the two files. There is no ceiling,
because the number allowed through ungated is zero:

derived-ssh-targets: 16 routes in 3 files, 16 behind require_admin or require_operator

*15 → 16 on 2026-10-27 (`B1580`) without a route changing: the call graph now
follows a function handed to `asyncio.to_thread` (and `run_in_threadpool`,
`run_in_executor`), which runs it and raises what it raises — so a gate handed
off is still a gate, and a route that reaches an SSH target that way is seen.
The one it found, `GET /api/cookbook/tasks/status`, was already gated.*

## F · the `/static` mount hands out no page (`B370`)

`/static` is in `AUTH_EXEMPT_PREFIXES` and has to be: the login page loads its stylesheet,
modules, fonts, icon and manifest from it before anyone is signed in (`B262`). Anything
else under it is served to a caller with no session too. So every tracked file under
`static/` the mount would answer as a page — `text/html` or `application/xhtml+xml`, by
the `mimetypes` table `StaticFiles` itself uses — must be a key of
`ROUTE_OWNED_STATIC_PAGES` in `app.py`. The mount answers those with a 302 to the route,
and the route stands behind the middleware unless `AUTH_EXEMPT_EXACT` names it, so the
pages a stranger is handed are exactly the ones that list names. That is the exemption
`B370` asked to have written down, and `app.py` writes it beside the prefix.

`B370` is why this exists: three developer sandboxes (`wave-variants.html`,
`whirlpool-variants.html`, `modal-control-variants.html`) answered 200 with no cookie
while every page with a route answered `302 → /login`. They now have routes under
`/sandbox/`, for anyone signed in.

derived-static-documents: 6 under static/, 6 with a route, handed to a caller with no session: /login

## What this file does not cover

- `require_privilege` (**17** call sites, same scope) and `owner_filter` (**32**).
  Different questions — "may this kind of person" and "whose row is this" — and `P11`'s
  preamble already counts both, at 16 and 32. The 32 reproduces; the 16 is one short.
- The other route files. § B is the fifteen `P11-02d` names and no more; the tree has
  far more routes than 88.
- Anything about whether a gate *works*. This is a map of where the decisions are taken,
  not an audit of each decision's logic.
