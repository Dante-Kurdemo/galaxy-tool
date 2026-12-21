# Security policy

## Supported versions

| Version | Supported |
| --- | --- |
| 3.1.x | Yes |
| 3.0.x and older | No |

## Reporting a vulnerability

Please use GitHub private vulnerability reporting: open the repository Security
tab and choose **Report a vulnerability**. Do not open a public issue for a
security problem.

Include supported version (`galaxy-tool --version`), distribution and Python
version, a short description, reproduction steps, and the expected impact.
Attach sanitized logs, configuration excerpts or screenshots when useful.
Never include tokens, cookies, session values, private inventory, real host
names, internal addresses, or unredacted terminal captures. Replace secrets with
placeholders before sending anything.

## Security model and trust boundaries

- Galaxy Tool has no telemetry and makes no network requests unless a Proxmox
  profile, health probes or the optional panel are configured.
- Site profiles choose trusted endpoints, CA files, probe URLs, panel routes and
  environment variable names. Treat configuration and its directory as trusted
  local state.
- Proxmox API access uses HTTPS with normal certificate verification and an
  optional custom CA. Redirects are not followed, environment proxies are
  disabled and credentials are never forwarded to another request. The API
  token belongs to the configured URL; use a dedicated read-only token for each
  profile or server and do not reuse one token across different URLs.
- Health probes are unauthenticated HTTP(S) GET requests. Plain HTTP does not
  authenticate a response and can be modified in transit; prefer HTTPS outside
  a trusted network. `check = "http"` reports only HTTP status success.
- The optional panel uses loopback HTTP by default and sends a session cookie
  there when configured. Loopback assumes trust in the local receiver. On a
  shared host, use an authenticated loopback transport or restrict access to the
  loopback port. Only `GALAXY_*` environment names are accepted for panel and
  token secrets.
- When a Proxmox token or panel session is present in the environment, an
  explicit `--tmux` request is refused and automatic panel startup skips tmux
  to run directly; use `--direct`. Tmux children and helper processes receive
  an allowlisted environment with terminal, profile and SSH-agent settings
  rather than arbitrary secrets. Token and panel session environment names
  must be distinct.
- The optional bridge sends only a bounded, sanitized, numeric guest inventory.
  Its receiver limits input, rejects symlinks and non-regular files, checks the
  runtime directory owner and writes atomically. The default model uses one
  dedicated account for receiver and display (directory `0700`, file `0600`).
  For different accounts, set `--group GROUP` explicitly so the directory is
  `0750` and the file is `0640`. Restrict SSH receiver access to the required
  command and keep `/opt/galaxy-tool/current` and `/opt/galaxy-inventory/current`
  owned by trusted administrators. Python receivers run with `-B -P` to avoid
  bytecode writes and current-directory imports.
- Terminal output passes through a final filter for C0/C1 control characters,
  DEL and bidirectional overrides. Inventory identifiers also use an allowlist,
  which is heuristic and does not guarantee removal of secrets. Never place
  credentials in guest, process, probe or project names.
- The installer expects a trusted source tree, prefix and bin directory. Do not
  run a privileged update from a directory writable by other accounts.
