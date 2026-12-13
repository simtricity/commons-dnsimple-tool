# dnsimple-tool

An operations CLI for a [DNSimple](https://dnsimple.com/) account: sync every zone to a
local database, see at a glance which services, apps and mail providers each domain uses,
set up common record sets safely, move domains in from other registrars, and produce an
HTML audit report.

> Unofficial. Not affiliated with or endorsed by DNSimple. © Simtricity Limited, MIT.
>
> Provided as-is under the MIT licence. There is no support, and issues and pull requests
> may go unanswered. See the [changelog](CHANGELOG.md).

**Who it's for:** anyone looking after more than a handful of domains in DNSimple who wants
more than the API client gives them. DNSimple's official libraries
([`dnsimple-python`](https://github.com/dnsimple/dnsimple-python),
[`dnsimple-node`](https://github.com/dnsimple/dnsimple-node)) are excellent API clients;
this is the *operations* layer on top: classification, audits, pre-flight checks,
templated record sets and registrar housekeeping.

## Install

```bash
uv tool install git+https://github.com/simtricity/commons-dnsimple-tool@v0.2.1   # global `dnsimple` command, pinned
# or, from a checkout (editable, picks up code changes):
uv tool install --editable .
```

Requires Python 3.11+ and, for transfer pre-flight checks, the `whois` binary.

## Configuration

Everything the tool keeps lives in one **state directory**, never in the current directory:

| Path | What |
|---|---|
| `~/.simt/dnsimple/` | default state dir; override with `DNSIMPLE_STATE_DIR` |
| `<state>/dnsimple.env` | credentials (mode 0600) |
| `<state>/data/db.json` | local database written by `sync` |
| `<state>/data/last_sync.json` | outcome of the last `sync` attempt (no error text, no token) |
| `<state>/data/report-recommendations.json` | input for `report` (see below) |
| `<state>/reports/` | generated HTML reports |

`<state>/dnsimple.env`:

```
DNSIMPLE_ACCOUNT_ID=12345
DNSIMPLE_ACCESS_TOKEN=<token>
```

**Which token.** A read-only account token, scoped to the one account, is enough for `sync`
and every read command (`domains`, `records`, `health`, `report` and the rest). Create one
under the account's settings in DNSimple. A *user* token reaches every account the user
belongs to, and a read-write token can change records: use those only on a machine where
you run the write commands.

Variables already in the environment win, so `doppler run -- dnsimple …` works unchanged.
If `<state>/dnsimple.env` does not exist, `./.env` in the current directory is read instead.

## Usage

### Sync and browse

```bash
dnsimple whoami                  # verify credentials (exits non-zero on failure)
dnsimple sync                    # incremental sync from the API
dnsimple sync --force            # full sync of all zones
dnsimple domains [--all]         # primary domains [plus subdomains with their own mail]
dnsimple domain example.com      # one domain in detail
dnsimple records example.com     # every record in the zone, with the ID record-update/-delete need
dnsimple services                # ownership verifications across all domains
dnsimple apps                    # traffic routing (CNAME/ALIAS targets) across all domains
dnsimple email [--mx|--smtp]     # inbound (MX) and outbound (SPF/DKIM) providers
```

Records are classified as **services** (ownership verifications: Google, Apple, ACME
challenges…), **apps** (routing to Fly.io, Deno Deploy, GitHub Pages…), **email MX**
(Google Workspace, ImprovMX, Amazon SES…) and **email SMTP** (senders identified via SPF
includes and DKIM).

### Record sets and edits

Every command below that writes shows the change and asks for confirmation, `record-create`
included; `--yes` (or `-y`) skips the prompt.

```bash
dnsimple email-setup example.com --provider google       # Google Workspace MX + SPF
dnsimple email-setup example.org --provider improvmx     # ImprovMX forwarding MX + SPF
dnsimple app-setup example.com --acme-token TOKEN        # Deno Deploy: www + apex redirect + ACME
dnsimple app-setup example.com --apex --acme-token TOKEN # Deno Deploy on the apex (ALIAS)
dnsimple clerk-setup example.com --instance-id ID        # Clerk: 5 CNAMEs
dnsimple redirect-setup example.net --target https://www.example.com
dnsimple record-create example.com TXT "" "verification=VALUE"
dnsimple record-update example.com 12345 --content "new-value"
dnsimple record-delete example.com 12345
```

### Transfers and delegation

```bash
dnsimple contacts                                   # registrant contacts
dnsimple transfer-check example.net                 # TLD, pricing and WHOIS lock pre-flight
dnsimple transfer example.net --auth-code CODE      # initiate an inbound transfer
dnsimple transfer-status --refresh                  # progress of every transfer
dnsimple transfer-cancel example.net
dnsimple nameservers example.net                    # show delegation (read-only)
dnsimple nameservers-set example.net --dnsimple     # change it; confirms unless --yes (or --ns a --ns b)
dnsimple delegation-audit                           # domains not yet delegated to DNSimple
```

### Health and reporting

```bash
dnsimple health example.com   # MX, SPF, DKIM, DMARC, NS, www and apex checks
dnsimple report               # HTML audit report into <state>/reports/
```

`health` knows three mail modes. **receive** (a root MX) checks everything as before.
**send-only** (no root MX, but DKIM or a sender subdomain such as `send.<domain>` with its
own SPF or MX, the Resend pattern) passes MX and, with no root SPF, warns and recommends
`v=spf1 -all` rather than failing. **none** (no mail signals at all) still fails MX and gets
the same SPF recommendation.

`report` needs `<state>/data/report-recommendations.json`: a list of `groups`, each with
`name`, `category`, `primary_domain`, `domains` and `recommendations` (`severity`, `title`,
`description`). Categories are yours to define with an optional top-level list:

```json
{
  "categories": [
    {"key": "production", "title": "Production", "label": "Prod", "color": "blue"},
    {"key": "parked", "title": "Parked domains", "color": "gray"}
  ],
  "groups": [ ... ]
}
```

Without `categories`, one section is made per distinct `category` value. Colours:
`purple`, `blue`, `green`, `amber`, `gray`.

## Machine-readable output

Add `--json` anywhere on the command line. stdout then carries exactly one JSON object;
progress and tables go to stderr.

- Success: `{"ok": true, ...}`. Keys follow DNSimple's snake_case.
- Failure: `{"ok": false, "error": "..."}` with a non-zero exit (usage errors exit 2).
- A write that would ask for confirmation writes nothing under `--json` without `--yes`. It
  exits 3 with `{"ok": false, "confirm_required": true, "error": "confirmation required:
  re-run with --yes to apply", "plan": {...}}`, where `plan` is what would have been sent
  (for `record-create`, `record-update` and `record-delete`). Writes that do run include a
  `changes` list: one entry per record created, updated or deleted, delegation changed or
  transfer started or cancelled.
- Timestamps are UTC, `YYYY-MM-DDTHH:MM:SSZ`.
- Commands that answer from the local database (`domains`, `domain`, `records`, `services`,
  `apps`, `email`, `health`, `report`, and the domain list of `delegation-audit`) make no
  network call and say how fresh the answer is:
  - `"source": "local"`, `synced_at` (the last successful `sync`, refreshed even when
    nothing changed) and `age_hours`;
  - `"stale": true` once the copy is `stale_after_hours` old (default 72, set with
    `DNSIMPLE_STALE_HOURS`), with a warning on stderr;
  - `last_sync_error`, when the last `sync` attempt failed: `{"at", "kind", "status"}`,
    where `kind` is `auth`, `rate_limit`, `http` or `network`. A failed authentication is
    also a warning on stderr. `null` when the last attempt succeeded.

  A local read still answers `"ok": true`; these fields carry the caution.

```bash
dnsimple records example.com --json | jq '.records[] | select(.type=="TXT") | {id, name, content}'
dnsimple health example.com --json | jq '.results[] | select(.status!="pass")'
```

Colour is off when `NO_COLOR` is set or stdout is not a terminal.

## Verifying a change

After a write, check the **delegated** nameservers, not the API: `dig +short NS <domain>`
shows them (DNSimple's are `ns1.dnsimple-edge.com` and siblings; `ns1.dnsimple.com` is not
authoritative for delegated zones). Edge propagation can lag a few minutes behind the API.

## Development

```bash
uv sync
uv run pytest        # offline: boundary, state, record generators, JSON contract, confirmation, freshness
```

## Licence

MIT, © Simtricity Limited. See `LICENSE`.
