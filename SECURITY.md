# Security Policy

Pantheon is a self-hosted AI workspace with privileged local capabilities. It always asks for a sign-in — there is no configuration that serves it without one (`D-2026-10-07-02` §2) — and it is still not meant to face the public internet directly.

## AI assistance

Large language models help build this project, including some of the code that implements the
controls described above, and including the reading of diffs and the writing of the commit
messages that describe them — which is the thing they are best at here. An engineer is in the loop
at every stage of the development lifecycle. This is stated in the [README](README.md) and
repeated here because a security policy is the wrong place to leave it implicit.

No control on this page is trusted because of who or what wrote it. Each one is enforced by a
checker that runs in CI or by a test that fails when the control is removed — that is what
`.pantheon/FORBIDDEN.md` Part 2 exists to pin, and mutation testing is how those tests are shown
to hold. Bugs will still get through; the reporting route below is how they reach us.

## Reporting a Vulnerability

**Report privately. Do not open an issue.**

Use **[GitHub private vulnerability reporting](https://github.com/ImPanick/pantheon/security/advisories/new)** — the repository's **Security** tab, then **Report a vulnerability**. That opens a draft advisory only the maintainer can read: it does not notify watchers, it does not appear in the issue list, and it is where a fix and a CVE would be coordinated from if one is warranted.

Private reporting is on for this repository (checked 2026-10-02; [`docs/security-ci.md`](docs/security-ci.md) has the command that checks it). If that page ever 404s, it has been switched off. Then open a public issue containing **only** the sentence *"I have a security report — please enable private vulnerability reporting"*: no component, no version, no reproduction. You will be contacted there.

*Until 2026-09-16 this section said to report "by opening a minimal issue that does not disclose exploit details". That was written when the repository was private and it does not survive going public. This project ships shell execution, file read/write, mail send and read, and MCP process launch — for most bugs in that surface, naming the component **is** the exploit, and a reporter following that instruction would have published it. The advice is withdrawn.*

### What to include

The more of this you have, the faster it moves. Send what you have; do not wait until the list is complete.

- **The version and the revision.** The version is what `GET /api/version` returns on the instance (see *Supported Versions* below); the revision, from the repository root: `git show -s --abbrev=12 --format='%h (%cs)' HEAD`. Send both — between releases, many commits report the same version.
- **Install method** — Docker, manual Python, Windows native, macOS app.
- **The configuration that matters.** At minimum: whether registration is on (Settings → Users → *People can sign themselves up*), how many accounts are admins, whether the instance is reachable beyond localhost, and what sits in front of it. Since 0.2.0 `AUTH_ENABLED` and `LOCALHOST_BYPASS` change nothing — sign-in is always on — so a report whose reproduction needs either to be set is a report about a version before 0.2.0; say which.
- **Reproduction steps**, and what an attacker gets at the end of them.
- **The starting privilege.** Anonymous, an authenticated non-admin, a chat-scoped API token, or an admin session — these are four different findings and [`THREAT_MODEL.md`](THREAT_MODEL.md) treats them differently.
- **Which boundary it crosses**, if you can name one from [`THREAT_MODEL.md`](THREAT_MODEL.md). If it crosses none, say so anyway; the threat model may be the thing that is wrong.

### What happens next

This is one maintainer working in the open. There is no security team, no paid triage rotation and no bug bounty, so the commitment here is deliberately small enough to keep:

| | |
|---|---|
| Acknowledgement | within **5 days** of the advisory being filed |
| First assessment — confirmed, not reproduced, or out of scope, with reasoning | within **14 days** |
| No reply by then | comment on the advisory thread. Do not escalate to a public issue |

Once a report is confirmed: the fix lands on `main`, the advisory is published with the fix rather than before it, and you are credited by the name or handle you ask for — or not credited, if you prefer. If a report is declined, you get the reasoning, and you are free to disclose publicly after that; there is no embargo you did not agree to.

### Out of scope

These are not vulnerabilities in this project, and saying so up front saves you the work:

- **What an authenticated admin can do by design.** Shell, Python execution, file read/write, mail, MCP and model serving are admin capabilities on purpose — [`THREAT_MODEL.md`](THREAT_MODEL.md) states that boundary and does not try to defend it. An admin session running a shell command is the product working.
- **A deployment this file told you not to build.** Registration left on for a network-exposed instance, ChromaDB or Ollama published to the internet — see *Deployment Guidance* below. (A way to reach Pantheon's app or API **without a sign-in** is never this: it is in scope, whatever the configuration.)
- **The Known Gaps already listed in [`THREAT_MODEL.md`](THREAT_MODEL.md).** They are on the record. A *new* way to reach one of them, or a consequence worse than the one written down, is in scope and worth reporting.
- **Third-party dependency advisories**, which belong upstream — with one exception worth sending: if this repository's use of a dependency makes a flaw reachable when it otherwise would not be, that is ours. See *Dependencies* below.

## Supported Versions

**Pantheon's first release is tagged: `v0.2.0`, cut 2026-10-07 on the owner's word (`D-2026-10-07-01`).** It is `0.x`: there are no release branches and no long-term-support line, and a security fix lands on `main` and the next version, never on an older tag. Its notes are [`docs/release-notes/0.2.0.md`](docs/release-notes/0.2.0.md).

| Version | Supported |
|---|---|
| `main` (default branch) | Yes — the only supported version |
| Anything older than current `main` | No |
| `v0.2.0` (tagged 2026-10-07) | Only as `main` was that day — fixes land on `main` |

**Which version am I running?** Ask the instance: `GET /api/version` returns `{"version": "0.3.0", "commit": null}` on a build nobody stamped, and the commit it was built from in `commit` on a build that was — the published image, and any build `pantheon deploy run` makes (`B453`). That is the `APP_VERSION` constant in `src/constants.py`; `GET /api/ready` and the `pantheon_build_info` metric report the same string, and so does `--version` on every `pantheon-*` command. [`CHANGELOG.md`](CHANGELOG.md) § *Versions* has the scheme, and how that string, the changelog's newest version heading and a release tag are kept equal. A version names a release, and between releases many commits on `main` report the same one — so the commit is the finer identifier, and a report should carry both.

If you self-host this, that means: track `main`, pull and redeploy to pick up a security fix, and pin to a commit rather than to a tag if you need a fixed target — the bug report form already asks for `git show -s --abbrev=12 --format='%h (%cs)' HEAD`. A fix does not get backported to the commit you happen to be sitting on; there is nowhere to backport it to. Watch the repository for pushes, or read [`CHANGELOG.md`](CHANGELOG.md): new entries land under `[Unreleased]` and move under a version heading when one is cut.

*Until 2026-10-02 this paragraph called that `git show` output the project's only version identifier, and said the changelog had an `[Unreleased]` section and nothing else. Neither was true: `GET /api/version` already reported `APP_VERSION` and the `pantheon-*` commands printed a version of their own, and since 2026-09-17 (`B450`) both report one string, `0.1.0`, which the changelog carries as a `## [0.1.0]` heading (`B452`). Since 2026-10-02 that string is `0.2.0` (`D-2026-10-02-04` §1); `0.1.0` was never tagged and stays as the changelog's historical heading.*

## Dependencies

Four automated things run without anyone starting them. [`docs/security-ci.md`](docs/security-ci.md) explains each one, what it blocks, and the one-time repository settings that make the blocking real:

- **Dependabot** (`.github/dependabot.yml`) opens grouped weekly pull requests for Python packages, npm packages, the Docker base image, and the pinned Action SHAs in every workflow.
- **Dependency review** compares the dependencies before and after a pull request and blocks the merge if the change introduces a package with a known moderate-or-worse advisory. This is the gate.
- **pip-audit** scans every pinned Python dependency against the advisory database, on pull requests and on pushes to `main`, and **blocks** — a finding with no entry in [`.pantheon/dependency-advisories.toml`](.pantheon/dependency-advisories.toml) fails the job, and so does an entry whose finding is no longer reported. What it reads is `requirements.txt`, `requirements-optional.txt`, `requirements-image.txt`, `requirements-voice.txt` (the image's speech set), `requirements-dev.txt` (the test runner CI installs, never the image) **and** the three Real-ESRGAN wheel pins, which live in a shell variable in `docker/build-realesrgan-wheels.sh` and are read out of it by `.pantheon/audit-dependencies.py` rather than copied into a second list. That last part is deliberate: those three packages go into every image and appear in no requirements file, which is how the `basicsr` advisory below came to be visible only to someone who thought to run `pip-audit` inside a running container by hand.
- **Trivy** scans the built container image — everything installed into it, including anything a `pip install` at runtime dragged in that no requirements file names. Advisory, and findings land in the repository's Security tab.

### Accepted risk: `basicsr` 1.4.2 (CVE-2024-27763)

Stated here rather than left for you to find in a scan.

**What ships.** `docker/build-realesrgan-wheels.sh` builds patched wheels for `basicsr==1.4.2`, `gfpgan==1.3.8` and `facexlib==0.3.0`, and the `Dockerfile` installs them with `--no-deps`. So `basicsr` 1.4.2 is present in the default Docker image whether or not you ever use Real-ESRGAN. It is in no requirements file, which for a while meant no scanner in CI named it except Trivy — advisory, and reporting into a tab. That is fixed: `.pantheon/audit-dependencies.py` reads the pins out of `docker/build-realesrgan-wheels.sh` and audits them alongside the requirements files, so the blocking `pip-audit` job reports this advisory on every run, together with the reasoning below, which it prints from the register rather than making you open a file to find. Trivy reports it against the image as well.

**Why it cannot be fixed by upgrading.** `basicsr` 1.4.2 is the newest release and was published on 2022-08-30; upstream has released nothing since. The advisory (GHSA-86w8-vhw6-q9qq, CVE-2024-27763, PYSEC-2026-1215) records `1.4.2` as last-affected with no fixed version. `realesrgan` 0.3.0 — itself the newest release, from 2022-09-20 — declares `basicsr>=1.4.2`, so there is no version of that constraint that resolves to something unflagged. Removing the pin does not help; it resolves to the same wheel.

**What the bug actually is.** Command injection in `basicsr/utils/dist_util.py`, in the SLURM branch of distributed-training setup: it interpolates `$SLURM_NODELIST` into a `scontrol show hostname` shell command. Reaching it needs two things at once — `SLURM_NODELIST` set in the process environment, *and* a call into the distributed-training entry point, which inference never makes. Pantheon calls Real-ESRGAN for image upscaling only. The CVSS vector is `AV:L/AC:L/PR:L` — local, already-authenticated — and it is consistent with that: anyone who can set environment variables on the Pantheon process already has local code execution and does not need this.

**The decision.** Accepted, not mitigated, because there is nothing to upgrade to and vendoring a fork of a dormant 2022 package to patch a code path we never call would be a larger risk than the one it removes. Revisit if upstream releases again, if Real-ESRGAN gains a maintained replacement, or if anything in this tree ever calls `basicsr`'s distributed entry point — that last one changes the answer.

**And the acceptance expires.** The register entry carries a `review_by` date and `.pantheon/check-pins.py` fails once it is past, so nobody renews this by not looking at it. The same checker fails if `docker/build-realesrgan-wheels.sh` stops pinning `basicsr==1.4.2` — a suppression that has outlived the dependency it excuses is exactly as misleading as one that never had a reason — so a future bump of that pin is noticed by the gate rather than by someone remembering this paragraph exists.

### Accepted risk until 2027-01-19: `orjson` 3.13.0 (four advisories)

**What ships.** `requirements.txt` pins `orjson==3.13.0`. Pantheon never imports it; `chromadb-client` does, on every call to the Chroma server: request bodies go through `orjson.dumps`, responses through `orjson.loads`.

**What the bugs are.** PYSEC-2026-4404 and PYSEC-2026-4406 are heap overflows in `orjson.dumps()` for crafted lists and nested arrays. PYSEC-2026-4403 lets two keys with the same 64-bit hash swap fields in `orjson.loads()`. PYSEC-2026-4405 is a read of freed memory when `orjson.loads()` is given a released `memoryview`, which the Chroma client never passes.

**Why it is not fixed.** 3.13.0 is the newest release and none of the four has a fixed version. Every release back to 3.9 carries two of them, so an older pin is no cleaner.

**How far it reaches.** The `loads` bugs need a crafted response from your own Chroma server. The `dumps` bugs are reachable in principle, because documents, mail and web pages you index go into those request bodies. That is why this acceptance lasts thirty days (`D-2026-12-19-01`), not six months: on 2027-01-19 `.pantheon/check-pins.py` fails until someone checks for a fixed orjson again, and the blocking audit fails as soon as one of these advisories stops being reported.

### Accepted risk until 2027-01-21: `pillow` 13.0.0 (CVE-2026-137940)

**What ships.** `requirements.txt` pins `pillow==13.0.0`, which Pantheon uses to open, convert and resize pictures.

**What the bug is.** CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9): `PIL.ImageMath`'s integer divide and modulo overflow on `INT32_MIN` divided by `-1`, and the process crashes. A crafted TIFF can carry that value.

**Why it is not fixed.** 13.0.0 is the newest release and the advisory has no fixed version. 12.3.0 and 12.2.0 carry it too, with fifty-seven more.

**How far it reaches.** Only an ImageMath expression with a divide or modulo reaches it, and Pantheon never calls `ImageMath`; opening a crafted TIFF does not. The acceptance lasts thirty days (`D-2026-12-22-01`): on 2027-01-21 `.pantheon/check-pins.py` fails until someone checks for a fixed Pillow again, and the blocking audit fails as soon as the advisory stops being reported.

## Images You Can Check

From 0.3.0 (`B2753`), every image a release publishes to `ghcr.io/impanick/pantheon` and its siblings is signed, and carries an SPDX SBOM and SLSA provenance (`mode=max`). The signature is keyless ([Sigstore](https://www.sigstore.dev/)): `docker-publish.yml` signs with the identity GitHub gives that one run, so there is no key to steal, and the signature is entered in Sigstore's public log. An image is ours when both of these hold:

- **Identity:** `https://github.com/ImPanick/pantheon/.github/workflows/docker-publish.yml@refs/tags/vX.Y.Z`, for the release `X.Y.Z`. A build of `main` (`:main`) ends in `@refs/heads/main` instead.
- **Issuer:** `https://token.actions.githubusercontent.com`

[The setup guide](docs/setup.md#check-that-an-image-is-ours) has the one line that checks it. What it does not say: that the code is free of bugs, or anything about an image published before 0.3.0 (0.2.0 is unsigned) or one you built. Somebody who can push a tag to this repository can have an image signed; the identity still names that tag.

**These signatures are ECDSA, not post-quantum.** No registry signing standard takes ML-DSA yet. The exposure is a forgery made after a quantum computer that breaks P-256 exists; nothing signed today can be harvested and read later, because there is nothing secret in it.

## Deployment Guidance

- Sign-in is always on; there is no switch for it. `AUTH_ENABLED` and `LOCALHOST_BYPASS` are ignored since 0.2.0 and named once in the log if set (`D-2026-10-07-02` §2) — remove them from `.env`. What answers before a sign-in is exactly `app.py`'s `AUTH_EXEMPT_EXACT`, `AUTH_EXEMPT_PREFIXES` and `AUTH_EXEMPT_PATTERNS`: the sign-in page `/login` and the `/static` assets it loads; `/api/auth/login`, `logout` and `status`; `/api/auth/setup` (which refuses once any account exists) and `/api/auth/signup` (which refuses while registration is off); the public reads `/api/auth/features`, `/api/auth/settings` (secrets scrubbed) and `/api/auth/integrations/presets` — reads only: an exemption names the methods it covers, and the writes on those paths need an administrator's sign-in (`B542`); `/api/health`, `/api/version`, and `/api/ready`, which tells a caller with no session `ready` and nothing else (`B441`); and `/api/tasks/{id}/webhook/{token}`, whose token is its credential. A bearer API token is a sign-in of its own, a CORS preflight carries no credentials by design, and the agent's own loopback carries a per-process token and is asked about the person it names ([`THREAT_MODEL.md`](THREAT_MODEL.md)).
- The first run asks for the admin account: in the terminal on a native install (`setup.py`), on the sign-in page when no account exists. A Docker container makes `admin` at first boot only when `PANTHEON_ADMIN_PASSWORD` names its password; otherwise it waits for the sign-in page's setup like any install (since 2026-10-31 nothing is printed to a log). Until that account exists, whoever reaches the sign-in page first can claim it, so keep a fresh instance on loopback (`APP_BIND=127.0.0.1`, the default) until it has one.
- Leave `SECURE_COOKIES` unset unless you need to override it: session cookies are marked `Secure` whenever the request arrives over HTTPS. Set `SECURE_COOKIES=true` to force it on (for a proxy Pantheon cannot see the scheme of), or `SECURE_COOKIES=false` to force it off while you still serve plain HTTP alongside HTTPS.
- Use HTTPS when exposing the app beyond localhost.
- Put the authenticated Pantheon web/API entrypoint behind a trusted reverse proxy or private access layer such as Cloudflare Access, Tailscale, or a VPN.
- Keep ChromaDB, SearXNG, ntfy, Ollama, vLLM, llama.cpp, databases, and raw model/provider APIs internal-only.
- Protect `.env`, `data/`, `logs/`, uploads, generated media, backups, auth/session files, database files, API keys, and model/provider tokens.
- Leave registration off unless you intentionally want strangers to make accounts. It is the one sign-in switch an admin has — Settings → Users → *People can sign themselves up* — and it is off on a new install; an admin adds people under *Add User* either way.
- Keep demo/test users non-admin, and remove them entirely on serious deployments.
- Give admin accounts strong passwords and enable 2FA where possible.
- Set how long an untouched browser stays signed in (Settings → Users → Registration → *Sign people out when they step away*). It is a day until you do; use 15 minutes where screens are shared.
- Back up with `scripts/pantheon-backup`, which seals the backup with a passphrase, and keep that passphrase away from the server and from the backups. Destroy old unsealed `tar.gz` backups once you have a sealed one: each holds the key to every secret in it.
- Give API tokens an end date (90 days is the default), and set *Longest a new API token may last* (Settings → System) if nobody should have one without.
- Leave high-risk agent tools restricted to admins: shell, Python, file read/write, email send/read, MCP, app API, task/skill/memory management, settings, tokens, and model serving.
- Send the audit trail to a system of yours that Pantheon's own machine cannot write to (Settings → Audit trail; [`docs/audit-trail.md`](docs/audit-trail.md)). Its hash chain shows an edited row; only a copy elsewhere shows a chain that was made again by someone holding the whole database.
- Rotate API keys, webhook secrets, and Pantheon API tokens if they appear in logs, screenshots, demos, or shared chats.
- Treat shell, model-serving, MCP, email, calendar, and vault features as privileged admin functionality.
- Host access (Settings → Host access): keep the change tier's account unprivileged and list only what fixes may run as root; leave *Plans I approve may run any command as root* off except on machines where you read every plan before you approve it; touch `/etc/pantheon/hold` on a host to stop Pantheon changing it; set the SSH certificates' *source addresses* to where Pantheon reaches hosts from; and keep the runner's port (`PANTHEON_RUNNER_PORT`) reachable only from the hosts that dial it. `/api/hosts/ssh/krl/{token}` answers without a sign-in by design: hosts fetch the revocation list with that token, and it holds only revoked serials.
- Common internal-only ports are Pantheon `7000`, SearXNG `8080`, ntfy `8091`, ChromaDB `8100`, Ollama `11434`, and local model/provider APIs such as `8000-8020`.

## Publishing A Fork

Before pushing a public fork, run these **against a full clone of the repository you are about to
publish** — not against a working copy seeded from a snapshot. A shallow or re-based clone answers
a smaller question than the one you are asking, and it answers it in the same words (`B852`):

```bash
git status --short
git check-ignore -v .env data/auth.json data/app.db logs/compound.log pantheon.db
# Working tree:
git grep -nI -E '(^|[^A-Za-z0-9_-])(sk-[A-Za-z0-9]{20,}|sk-proj-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}|ghp_[A-Za-z0-9]{30,}|gho_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)' -- . ':!static/lib/**' ':!package-lock.json'

# And the whole history, because a public repository exposes every commit
# and a rewrite after the fact does not un-publish one:
git log --all -p --no-color | grep -aoE '(sk-[A-Za-z0-9]{20,}|sk-proj-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)' | sort -u

# Any credential-shaped file ever added:
git log --all --diff-filter=A --name-only --format="" | sort -u \
  | grep -iE '(^|/)(\.env$|\.env\.|auth\.json|sessions\.json|.*\.db$|.*\.sqlite|.*\.pem$|.*\.key$|id_rsa|credentials|secrets?\.(json|ya?ml|txt))'
```

**The left anchor on `sk-` is not decoration.** Without `(^|[^A-Za-z0-9_-])` the pattern
matches the word **`task-`** — every `task-card-delete-busy-label` and
`task-form-output-email-account` in `static/` is a hit, and a real key is
indistinguishable inside a hundred lines of them. A check whose output nobody can
read is a check nobody runs (`P10-11`, `B770`). The trailing `Bearer` alternation
was dropped for the same reason: it matches any long base64-ish string after that
word, including every truncated example in the docs.

Only `.env.example`, docs, source, tests, and static assets should be committed. Never commit live `.env` values, `data/` contents, local databases, uploaded files, generated media, logs, backups, auth/session files, API keys, model/provider tokens, password hashes, or personal documents.
