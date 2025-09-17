# Netmiko Rapidfire (CLI)

A simple, readable, Typer + Rich CLI toolkit to work with Cisco IOS devices via Netmiko.

It currently includes two tools:
- netmiko-rapidfire: push configuration commands to multiple devices from a hosts file.
- netmiko-discover-subnet: scan a subnet, attempt SSH to each host, and export device hostname + interface to CSV.

Highlights
- Easy-to-read procedural code (no classes)
- Clear, colorful output with progress and a final summary table
- Credentials via environment or CLI, with optional interactive prompts
- Concurrent execution across devices for speed
- UV-friendly project layout (subproject with its own `pyproject.toml`)

## Requirements
- Python 3.11+
- `uv` (https://docs.astral.sh/uv/) for running the tool without creating a virtualenv manually

## Install & Run with uv

From the repository root (workspace root), you can run the CLIs directly without installing globally:

```
# Show help for the configuration pusher
uv run -p apps/netmiko_rapidfire netmiko-rapidfire --help

# Show help for the subnet discovery tool
uv run -p apps/netmiko_rapidfire netmiko-discover-subnet --help

# Run against your files (rapidfire)
uv run -p apps/netmiko_rapidfire netmiko-rapidfire \
  --hosts-file hosts.txt \
  --config-file config.txt \
  --username admin --ask-password --secret s3cr3t --verbose

# Discover devices in a subnet and save to CSV
uv run -p apps/netmiko_rapidfire netmiko-discover-subnet \
  --subnet 10.0.3.0/24 \
  --username admin --ask-password \
  --output-file subnet_inventory.csv
```

Optionally, you can install this CLI as a tool:

```
# Install as a uv tool locally (creates an isolated environment managed by uv)
uv tool install -p apps/netmiko_rapidfire .

# Then run it from anywhere
netmiko-rapidfire --help
```

## Credentials
You can supply credentials via CLI options or environment variables:
- `--username` or `NETMIKO_USERNAME`
- `--password` or `NETMIKO_PASSWORD`
- `--secret` (enable password) or `NETMIKO_SECRET`

You can also request interactive prompts with `--ask-password` and `--ask-secret` if env/CLI values are not provided.

## Input Files
- Hosts file: one hostname or IP per line. Blank lines and lines starting with `#`, `!`, or `;` are ignored.
- Config file: one configuration command per line. Blank lines and comment lines are ignored.

Example `hosts.txt`:
```
# Core switches
10.0.0.10
10.0.0.11

# Edge routers
rtr-01.example.com
rtr-02.example.com
```

Example `config.txt`:
```
! Set a banner
banner motd ^
Authorized access only
^

! Enable LLDP
lldp run

! An interface example
interface GigabitEthernet1
 description Uplink
 ip address 10.0.10.2 255.255.255.0
 no shut
!
```

## Common Options
- `--device-type`: Netmiko device type (default `cisco_ios`)
- `--max-workers`: concurrency (default 10)
- `--timeout`: SSH/connect/command timeout seconds (default 30)
- `--log-dir`: save per-device Netmiko session logs
- `--save/--no-save`: save running-config to startup-config after changes (default no save)
- `--verbose`: print per-device raw command output

## Exit Codes
- `0`: All devices configured successfully
- `1`: One or more devices failed
- `2`: Input error (e.g., missing/empty files)

## Troubleshooting
- Timeouts/slow devices: increase `--timeout` or `--global-delay-factor` (e.g., `2.0`)
- Authentication failures: verify `--username/--password` or environment variables
- Enable mode needed: provide `--secret` or `NETMIKO_SECRET`
- Platform differences: adjust `--device-type` to match your Cisco flavor (`cisco_ios`, `cisco_xe`, etc.)

## License
MIT
