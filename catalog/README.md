# Deluge catalogue releases

## Unreleased: login, log secrets and installed callback

Not built or published yet. The next release needs its own version in
`appbox.yml`, a `publish.sql` for it and a run of `catalog/release-gate.py`,
which now compares against `2.2.0-lt-2.0.10.0-3`.

- `scripts/deluge-login.py` replaces `deluge-pass.py`. On every start it sets
  the Web UI password and the `DELUGE_USERNAME` entry in the daemon's `auth`
  file from the environment, so both follow the Appbox password. Earlier images
  wrote the `auth` entry only on first install. Deluge's `auth` file is
  colon-separated, so it cannot hold a password with a colon, a line break, or
  whitespace at either end. Earlier images wrote such a password anyway;
  Deluge skipped the malformed line and every daemon login failed with
  "Username does not exist". The helper now removes the entry instead, keeps
  the Web UI login, logs why daemon logins are off and lets startup carry on.
- `start.sh` no longer runs under `set -x` and no longer passes the password
  on a command line, so neither the password nor the callback token reaches
  the container log.
- The installed callback goes to `api.cylo.net` in the background through
  `appbox-installed-callback`. It reads the HTTP status code and retries
  network errors, 408, 429 and 5xx. The old loop grepped the whole response
  for "200", which the API's HSTS header (`max-age=63072000`) always contains,
  so an error reply counted as success.

Local tests: `python3 tests/test-deluge-login.py` and
`bash tests/test-installed-callback.sh`.

## 2.2.0-lt-2.0.10.0-3: keep preferences on update

Built from this repository (image tag `2.2.0-lt-2.0.10.0-3`). When a container
starts on existing data, `start.sh` now keeps `core.conf` and `ltconfig.conf`
and only rewrites `daemon_port` and `listen_ports`, as a restart already did.
Earlier images replaced both files with the templates, so every version update
reset the customer's Deluge and ltConfig preferences (`core.conf.backup` held
the previous `core.conf`; `ltconfig.conf` had no backup). Ports, environment
templates and resource settings are unchanged from `2.2.0-lt-2.0.10.0-2`.

The release gate now edits preferences on data written by the previous image
and checks they survive the update and a restart.

## 2.2.0-lt-2.0.10.0-2: deluge-web open-files limit

Built from this repository (image tag `2.2.0-lt-2.0.10.0-2`). `deluge-web` now
starts with `ulimit -Sn 65535`, as `deluged` already did. Before this release it
inherited a soft limit of 1024 from `su` and failed with `Errno 24` under load.
Ports, environment templates and resource settings are unchanged from
`2.2.0-lt-2.0.10.0-1`.

Build on the dedicated builder from the exact pushed commit, then run
`catalog/release-gate.py <image-ref>` before `docker push`. The gate checks the
registry precondition, package versions, ports, Web UI and both processes'
limits on fresh install, restart and update from the previous image. Then
follow steps 2 to 6 below with this `appbox.yml` and `publish.sql`.

## 2.2.0-lt-2.0.10.0-1: combined torrent ports

Catalogue release `2.2.0-lt-2.0.10.0-1` reuses the published Deluge 2.2.0 image
and records its verified digest. Docker continues to use the existing `2.2.0`
tag. The source of that image is now committed (`scripts/`, `sources/` and the
`Dockerfile`).

### Port mapping

| Index | Existing environment variable | Previous protocol | New protocol |
| --- | --- | --- | --- |
| 0 | `DAEMON_PORT` | TCP | TCP |
| 1 | `FIRST_PORT` | TCP | TCP and UDP |
| 2 | `LAST_PORT` | TCP | TCP and UDP |

The published startup script sets both ends of Deluge's listening range to
`FIRST_PORT`. The third allocation remains for compatibility with the existing
`LAST_PORT` template and older Deluge releases. No environment templates change.

Serverapi requests TCP allocations before combined allocations. Central port
templates sort by row ID. On update, central reconciliation retains the first
TCP allocation, removes the two surplus TCP rows and allocates two combined
ports. Those torrent port numbers may change. The image updates `listen_ports`
on fresh install, recreation with existing data, and restart.

`combined` produces separate TCP and UDP Docker bindings with identical host
and container port numbers. The daemon remains TCP only. Existing app slots,
resource limits, mounts, installation fields and older version port definitions
are preserved.

### Validation and publication

1. Run `python3 catalog/test-published-image.py` on the dedicated builder. This
   tests fresh install, restart and recreation with the same test volume, checks
   daemon/torrent TCP reachability, and requires a DHT ping response through the
   forwarded UDP torrent port. Test containers use a disposable bridge, contain
   no torrents or customer data, and have a stubbed installation callback.
2. Deliver this exact pushed Git commit to a separate checkout on the API host.
3. Run the deployed importer against `catalog/appbox.yml` with `--dry-run
   --import-version --app-id=68 --admin-only`. Inspect the result.
4. Import with the same arguments except `--dry-run`. Do not use `--set-default`:
   the guarded publication below preserves app-level fields exactly.
5. Execute `catalog/publish.sql` against the central database. It requires the
   reviewed baseline and imported candidate, checks resource and port template
   parity, writes customer release notes, and changes the default atomically.
6. Read back both version rows, app-level defaults, resource settings and notes.

The catalogue update does not update customer instances. Customers apply the
new port mappings through the normal Appbox version update action.
