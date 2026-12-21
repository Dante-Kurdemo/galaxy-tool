# Galaxy Tool

**One screen for your Linux host, Proxmox guests and service health.**

Galaxy Tool is a simple, lightweight terminal monitor built with the Python 3.11+ standard library, with zero external Python dependencies.

![Galaxy Tool terminal dashboard with an orbit map, resource graphs and a searchable inventory](assets/galaxy-tool.png)

## Highlights

- **Watch the host.** Track CPU, memory, disk and network activity in live graphs.
- **Find a guest.** Search Proxmox VMs and containers by name, ID, node, pool or tag.
- **Spot a problem.** Press `p` to see failed probes, stale data and the last successful checks.
- **Start small.** Run `./galaxy-tool --linux` for local monitoring and add Proxmox when you need it.

## Requirements

- Linux with Python 3.11 or newer.
- A UTF-8 terminal with UTF-8 locale and at least 38×19 cells (60×40 or larger recommended).
- Optional: OpenSSH client and `tmux` on `PATH` for SSH inventory or tmux sessions; `pvesh` on the PVE source; `pct` on a PVE host for `--sink-ct`.
- The `galaxy-tool` launcher must be executable. Installed launchers are placed in the chosen bin directory, so keep that directory on `PATH`.

## Quick start

```sh
./galaxy-tool                    # local Linux; auto-detects a local Proxmox node
./galaxy-tool --linux            # standalone Linux, no network sources or panel
./galaxy-tool --pve-ssh lab      # existing SSH alias allowed to run pvesh get
./galaxy-tool --tmux             # start or attach a tmux session (default: galaxy)
./galaxy-tool --direct           # draw directly in the current terminal
./galaxy-tool --version
```

`--linux` still reads and validates the selected profile, then disables Proxmox, probes and the panel. `--session NAME` overrides the tmux session name. `--tmux` and `--direct` are mutually exclusive. When credentials are present in the environment, an explicit `--tmux` request is refused and automatic panel startup skips tmux and runs directly; use `--direct`. An existing tmux session may have been created with a different profile or configuration; restart it after configuration changes.

## Controls

| Key / gesture | Action |
| --- | --- |
| 1–4, or tap a panel title | Collapse or reopen Atlas, Linux, Fleet or Signals |
| 0 | Restore the four panels |
| /, Enter, Esc | Start searching, apply, cancel or clear |
| [ and ], or tap the scope selector | Previous or next project, node, tag or pool |
| ↑ ↓, j k | Select a row; Tab switches focus between inventory and probes |
| ← →, touch a marker/building/row | Select a probe or resource |
| Mouse wheel | Move selection inside the pointed table |
| + / − | Animation rate: 2, 4 or 6 frames/s |
| p, or tap “p problems” | Show all observed problems; scroll and return with p or Esc |
| ? / q | Inline help / exit |
| Ctrl-b d | Detach from tmux without stopping the panel |

Large inventories page inside the Fleet panel while other panels stay visible. A dash (`—`) means no measurement. The skyline uses live service RTT when fresh PVE utilization is unavailable (labeled on screen). On narrow terminals guests are grouped into towers; a selected guest represents its own group. Orbital motion is illustrative; marker colors come from status. Network rates use the default-route interface, disk rates the root device when observable, and PSI is the kernel's 10-second pressure average. Process CPU follows the Linux convention of 100% per core, and processes are identified by PID plus start time.

## Display states and freshness

- The header counts healthy probes separately from inventory age. Inventory and probe source labels are shown in panel corners.
- PVE inventory refreshes every ten seconds. After 45 seconds without a fresh successful sample, or after a read error, the last inventory stays searchable but its counters are shown as stale. A successful empty inventory, a pending first read, a read error, an HTTP 401/403 denial and an out-of-order sample have distinct messages.
- Probe health updates every two seconds; failing endpoints back off independently up to 30 seconds. A previously online probe result expires after 8 seconds without a completed refresh and is reported as a stale sample.
- Each collector publishes a heartbeat. A stopped thread or stalled refresh loop is reported separately in Problems.
- The optional panel counts server errors, transport failures, oversized or malformed responses and unexpected JSON on active routes instead of hiding them behind a successful health check. Authorization denials remain visible.
- Optional panel inventory substitution in cache mode requires `allow_panel_inventory = true`. Only a fresh, non-empty panel sample can replace an older cache snapshot while the primary cache is unavailable or behind; an empty panel result never replaces the primary state. The screen shows `panel` as the source and reports primary cache failures separately.

## Configuration

Profiles are TOML. Lookup order is `--config PATH`, then `$XDG_CONFIG_HOME/galaxy-tool/config.toml` (default `~/.config/galaxy-tool/config.toml`), then `/etc/galaxy-tool/config.toml`. If none exists, default settings apply. The optional header label comes from `GALAXY_TITLE`, then `title`; an empty value hides it. Configuration is non-secret, limited to 1 MB and must be UTF-8.

See [examples/project.toml](examples/project.toml) for a commented starter and complete examples [api.toml](examples/api.toml), [ssh.toml](examples/ssh.toml), [cache.toml](examples/cache.toml) and [panel.toml](examples/panel.toml).

### Proxmox inventory modes

- `auto`: uses `GALAXY_PVE_URL` or `proxmox.url` when present, otherwise selects `native` when `/etc/pve` and `pvesh` exist, otherwise `off`. `GALAXY_PVE_URL` is only an auto-mode override; if both it and `proxmox.url` are set with different URLs, startup fails instead of silently changing targets.
- `native`: reads fixed `pvesh get /cluster/resources --output-format json`. Galaxy displays virtual guests and nodes; stopped guests remain discoverable.
- `ssh`: runs the same fixed read through an existing trusted SSH login (`peer = "alias"`). Batch mode and strict host-key verification are mandatory; Galaxy never enrolls keys. The remote account needs only permission to run `pvesh get` for cluster resources.
- `api`: sends HTTPS `GET /api2/json/cluster/resources`. Set `mode = "api"`, `url = "https://proxmox.example:8006"` (root path only, no credentials or query string) and optionally `ca = "/path/to/cluster-ca.pem"`. The CA file must be readable. TLS hostname verification uses the configured URL. Use a read-only audit account.
- `cache`: reads a minimal, timestamped inventory written by the optional bridge. Choose cache mode explicitly; `auto` does not detect the cache file. Path is `proxmox.cache` (default `/run/galaxy-tool/cluster.json`). A sample older than 45 seconds or a read error keeps the last searchable inventory and stops presenting counters as live. The reader rejects symlinks, non-regular files, oversized input, duplicate guest rows and timestamps moving backwards.

#### Proxmox API token

Supply the token only through the process environment, never in the profile, repository or command line history. The variable name is `proxmox.token_env` (default `GALAXY_PVE_TOKEN`), which must start with `GALAXY_`. The value uses the Proxmox format `USER@REALM!TOKENID=SECRET`.

```sh
GALAXY_PVE_TOKEN='USER@REALM!TOKENID=SECRET' ./galaxy-tool --direct
```

The token is sent only to the configured PVE API route, never to probes or redirects, and is not logged. Control characters and non-ASCII values cause it to be ignored. Bind each token to its intended server/profile: do not reuse a token across different configured URLs. Without a valid token, Galaxy sends no `Authorization` header; the endpoint may return HTTP 401/403 or a restricted anonymous inventory, and the screen reports the observed status. Permissions and API responses remain the server's responsibility.

For best isolation, start with `--direct` when using a token. Explicit `--tmux` is refused while credential variables are present; automatic panel startup skips tmux and runs directly. The tmux child and helper processes receive an allowlisted environment with terminal, profile and SSH-agent settings rather than inheriting arbitrary secrets. Token and panel session environment names must be distinct (`token_env` cannot equal `session_env`).

### Health probes

Add `[[service]]` tables for known endpoints:

```toml
[[service]]
name = "renderer"
vmid = 101
url = "https://renderer.example/health"
check = "json"   # {"ok":true} or {"status":"ok"}; "http" checks HTTP 2xx only
```

`vmid` is optional and must be a valid numeric ID. JSON probes recognize `ok` and `status`; `check = "http"` checks HTTP status only. No port scanning is performed. One failing endpoint backs off independently. HTTP probes are unauthenticated plaintext unless their URL uses HTTPS, and a 2xx response does not prove service correctness.

### Optional loopback panel

Enable the local adapter with `enabled = true` in `[panel]`. Galaxy reads public adapter health and UI release, plus optional counters for tasks, selected-service threads, schedule, skills, consensus and models. Authorized, timestamped inventory may supply guest metrics only when `allow_panel_inventory = true` is explicitly enabled in cache mode.

- `base_url` defaults to `http://127.0.0.1:8090` and must use a loopback host (`127.0.0.1`, `localhost` or `::1`). `http://127.0.0.1:8080/VERSION` is read without a cookie for the UI release.
- Private counts use a loopback-only session cookie in `session_env` (default `GALAXY_PANEL_SESSION`; must start with `GALAXY_`). Keep the cookie value in the process environment. Invalid cookie token characters cause the cookie to be omitted.
- `cookie_name`, `subject_field`, `subject_param`, `public_health_path` and `models_route` customize names and paths only.
- The cookie is sent over local HTTP to the loopback adapter. Loopback assumes trust in the local receiver; on a shared host use an authenticated transport or restrict access to the loopback port. Do not put the cookie in the profile.

## Optional bridge

The bridge lets a management machine publish inventory to a display that has no PVE credentials. The display profile must explicitly set `mode = "cache"`.

Run from the checkout on the management machine with existing, verified SSH access to the PVE source and the Galaxy display:

```sh
python3 -B -P -m galaxy.bridge --source PVE_ALIAS --sink DISPLAY_ALIAS --once
python3 -B -P -m galaxy.bridge --source PVE_ALIAS --sink DISPLAY_ALIAS
```

The second command refreshes every 15 seconds until stopped with Ctrl-C. The receiver expects the installed source at `/opt/galaxy-tool/current`. It accepts only a bounded, typed list of identity and numeric resource fields; project auth, raw API responses and commands are never forwarded.

### Receiver permissions

Choose one explicit model:

- **Dedicated account (default):** receiver and display run as the same account. The runtime directory is `0700` and `cluster.json` is `0600`, owned by that account. Create `/run/galaxy-tool` at boot with tmpfiles.d if desired; see [examples/galaxy-tool.tmpfiles.conf](examples/galaxy-tool.tmpfiles.conf). Galaxy verifies ownership and directory type, rejects symlinks, writes a private temporary file, sets permissions before replacement and swaps atomically.
- **Different accounts:** pass `--group GROUP` explicitly (for example, root receiver into a container and a normal TUI account). The runtime directory becomes `0750` and `cluster.json` becomes `0640` with that group. The receiver resolves the group on its own host; the display account must be a member. Use a tmpfiles.d line with `0750 root GROUP` if the directory should exist before first start.

The receiver writes only `/run/galaxy-tool/cluster.json` via atomic replacement, reads stdin with a size limit, rejects stale timestamps beyond 60 seconds in the past or 15 seconds in the future, and runs Python with `-B -P` so it does not create `__pycache__` or import modules from the current working directory. Keep display clocks synchronized (NTP); the display marks samples stale after 45 seconds. The SSH receiver should be restricted to this required command. `/opt/galaxy-tool/current` and `/opt/galaxy-inventory/current` must be trusted and not writable by unprivileged users. Refreshing publish failures print a rate-limited generic message without raw data; `--attach` fails before opening the screen if the first publish fails. `--attach` requires a terminal, refreshes only while attached, and stops the feed on detach.

### PVE container sink

A display inside a local PVE container can receive filtered snapshots with `--sink-ct VMID` on its hypervisor:

```sh
python3 -B -P -m galaxy.bridge --sink-ct 101 --once
python3 -B -P -m galaxy.bridge --sink-ct 101 --group DISPLAY_GROUP --once
```

`--sink-ct` requires `pct` on the PVE host and does not support `--attach`. Omit `--group` only when the display runs as root inside the container; otherwise pass the display account's group. For continuous updates independent of dashboard sessions, install the publisher on the node as root:

```sh
python3 install.py --prefix /opt/galaxy-inventory --bin-dir /opt/galaxy-inventory/bin
cp examples/galaxy-inventory@.service examples/galaxy-inventory@.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now 'galaxy-inventory@VMID.timer'
```

The system service runs as root because `pct exec` requires it. Keep `/opt/galaxy-inventory` root-owned and not writable by others. Adjust `ExecStart` in the unit to add `--group GROUP` when needed. Disable and stop the timer and remove the unit files before deleting the publisher. Verify a fresh snapshot after reboot or update.

## Install, update and remove

```sh
python3 install.py
~/.local/bin/galaxy-tool --version
```

A system installation can use a custom prefix and bin directory:

```sh
python3 install.py --prefix /opt/galaxy-tool --bin-dir /usr/local/bin
```

Keep the chosen bin directory on `PATH`; the launcher link always points through `current/galaxy-tool`, not directly to a release file. The installer stages a complete immutable release, verifies required files, regular file types, executable bit and content ID, and refuses to replace an unrelated executable or symlink pointing elsewhere. Installed files use `0755` for the launcher and `0644` for other files. The printed release ID can be passed directly to `--activate`.

```sh
python3 install.py --prefix /opt/galaxy-tool --bin-dir /usr/local/bin --activate PREVIOUS_RELEASE_ID
```

For user installations omit `--prefix` (and `--bin-dir` unless customized). Relaunch through the public launcher and verify `galaxy-tool --version` after installation, update and rollback. Staged releases stay in `releases/`; keep or remove old release directories according to local retention policy. External configuration is preserved and may need compatibility review when switching versions. A running panel keeps its old code until exited; restart tmux sessions explicitly.

Release directories staged by 3.0.1 use an older manifest without `LICENSE`, `SECURITY.md` or the current required module list, so 3.1.x `--activate` intentionally rejects them instead of bypassing integrity checks. To roll back to 3.0.1, keep a verified copy of that source tree or prefix backup and reinstall or restore it with the matching installer after stopping the panel, then review external configuration. Keep the public launcher and `--bin-dir` consistent during restore.

Installing or updating never changes Proxmox, SSH, tmux global configuration or application services. Before removing the publisher, disable and stop its timer, remove its unit files and then remove the publisher prefix. To uninstall the display, exit the panel, remove the `galaxy-tool` link from the chosen bin directory and remove the installation prefix; remove site configuration and the bridge cache separately.

## Linux measurement scope

Linux metrics update every second, process CPU approximately every two seconds, healthy probes every two seconds and PVE inventory every ten seconds. The animation defaults to four frames/s and writes only changed terminal cells. Truecolor is used when advertised, otherwise the 256-color palette. `NO_COLOR` enables monochrome.

- **CPU and memory scope:** host mode uses `/proc/stat` and `/proc/meminfo`. Container mode detects cgroup v2 through `/proc/self/mountinfo` and `/proc/self/cgroup`, honors effective parent limits along the cgroup path, and reports the scope in data. When container limits or cgroup v2 data are unavailable and lxcfs is not present, measurements are shown as unavailable instead of presenting host counters as container usage. `mem_scope` and `cpu_scope` distinguish host, cgroup, lxcfs and unavailable sources. `/proc/meminfo` values are never mixed silently with `memory.current`.
- **Network:** selects an active default-route interface from IPv4 and IPv6 routing tables, resets rate baselines when the interface source changes and uses `/proc/net/dev` counters.
- **Disk:** reports root-device counters only when the root filesystem device matches cgroup `io.stat` or `/proc/diskstats`; overlay, ZFS or virtual devices that do not match show no fabricated rate and are marked unavailable.
- **Pressure:** PSI is optional; missing files yield no value.

## Security and limitations

See [SECURITY.md](SECURITY.md) for the full trust model and private vulnerability reporting. Galaxy Tool is a read-only monitor, not an access-control system. Site profiles are trusted configuration. Use dedicated read-only credentials, prefer HTTPS for probes, restrict the loopback panel receiver on shared hosts, run with `--direct` when secrets are present and apply the bridge permission model above. Guest names, process names, hostnames, model names and tags pass an allowlist heuristic, but that heuristic does not guarantee secret removal; never place credentials in names.

## Check

```sh
python3 -B -m unittest discover -s tests -v
```
