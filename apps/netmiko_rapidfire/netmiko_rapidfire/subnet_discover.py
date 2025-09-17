"""Subnet Discovery CLI (Typer + Rich + Netmiko)

Scan a given IPv4 subnet (CIDR) and attempt SSH login to each host using Netmiko.
For every device that successfully authenticates, gather:
- Hostname (from running-config)
- Interface name that has the IP address we connected to (from 'show ip interface brief')

Save the results to a CSV file.

Example (with uv):
  uv run -p apps/netmiko_rapidfire netmiko-discover-subnet \
    --subnet 10.0.3.0/24 \
    --username admin --ask-password \
    --output-file subnet_inventory.csv

Credentials precedence: CLI > environment > prompt (if --ask-* enabled)
Env vars:
- NETMIKO_USERNAME
- NETMIKO_PASSWORD
- NETMIKO_SECRET

Note: This script avoids classes and favors small, well-commented functions.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from ipaddress import ip_network, IPv4Network
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import csv
import os

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, TimeElapsedColumn
from rich.table import Table
from rich.traceback import install as rich_traceback_install

# Better tracebacks
rich_traceback_install(show_locals=False)

# Typer app and Rich console
app = typer.Typer(no_args_is_help=True, rich_markup_mode="rich")
console = Console()

# Credential env vars (keep consistent with the main CLI)
ENV_USERNAME = "NETMIKO_USERNAME"
ENV_PASSWORD = "NETMIKO_PASSWORD"
ENV_SECRET = "NETMIKO_SECRET"


def resolve_credentials(
    username: Optional[str],
    password: Optional[str],
    secret: Optional[str],
    ask_password: bool,
    ask_secret: bool,
) -> Tuple[str, Optional[str], Optional[str]]:
    """Resolve credentials from CLI/env/prompt.

    Returns (username, password, secret).
    """
    # Username
    if not username:
        username = os.getenv(ENV_USERNAME)
    if not username:
        username = typer.prompt("Username", type=str)

    # Password
    if password is None:
        env_pw = os.getenv(ENV_PASSWORD)
        if env_pw:
            password = env_pw
        elif ask_password:
            password = typer.prompt("Password", hide_input=True)
        else:
            password = None

    # Secret
    if secret is None:
        env_secret = os.getenv(ENV_SECRET)
        if env_secret:
            secret = env_secret
        elif ask_secret:
            secret = typer.prompt("Enable secret", hide_input=True)
        else:
            secret = None

    return username, password, secret


def parse_hostname(running_config_snippet: str) -> Optional[str]:
    """Extract hostname from 'show running-config | include ^hostname' output.

    Expected line like: 'hostname R1'
    """
    for line in running_config_snippet.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("hostname "):
            return line.split(maxsplit=1)[1].strip()
    return None


def parse_interface_for_ip(ip_brief_output: str, target_ip: str) -> Optional[str]:
    """Find the interface name in 'show ip interface brief' that matches target_ip.

    The brief table typically has columns:
    Interface  IP-Address  OK?  Method  Status  Protocol
    We do a simple whitespace-split and compare the second column to target_ip.
    """
    target_ip = target_ip.strip()
    for line in ip_brief_output.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("interface"):
            # Skip header or empty lines
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        iface, ip_addr = parts[0], parts[1]
        if ip_addr == target_ip:
            return iface
    return None


def discover_host(
    ip: str,
    *,
    device_type: str,
    port: int,
    username: str,
    password: Optional[str],
    secret: Optional[str],
    timeout: float,
    keepalive: int,
    global_delay_factor: Optional[float],
    verbose: bool,
) -> Dict[str, str]:
    """Attempt to connect to a single IP and collect hostname and interface.

    Returns a dict with keys: ip, status, hostname, interface, message
    """
    try:
        try:
            from netmiko import ConnectHandler
        except Exception as e:  # pragma: no cover - runtime import failure path
            return {
                "ip": ip,
                "status": "failed",
                "hostname": "",
                "interface": "",
                "message": f"Netmiko import error: {e.__class__.__name__}: {e}",
            }

        # Build Netmiko connection parameters
        kwargs: Dict[str, object] = {
            "device_type": device_type,
            "host": ip,
            "port": port,
            "username": username,
            "timeout": timeout,
            "session_timeout": timeout,
            "banner_timeout": timeout,
            "auth_timeout": timeout,
            "conn_timeout": timeout,
            "keepalive": keepalive,
        }
        if password is not None:
            kwargs["password"] = password
        if secret is not None:
            kwargs["secret"] = secret
        if global_delay_factor is not None:
            kwargs["global_delay_factor"] = global_delay_factor

        if verbose:
            console.log(f"Connecting to {ip} ...")

        with ConnectHandler(**kwargs) as conn:
            # If secret is provided, Netmiko will auto-enable on connect; otherwise, try to enter enable if needed
            try:
                if secret:
                    conn.enable()
            except Exception:
                # It's okay if enable is not needed or fails; we only run 'show' commands
                pass

            # Get hostname
            hostname_raw = conn.send_command(
                "show running-config | include ^hostname",
                expect_string=None,
                use_textfsm=False,
            )
            hostname = parse_hostname(hostname_raw) or ""

            # Get interface brief and find matching interface
            ip_brief = conn.send_command(
                "show ip interface brief",
                expect_string=None,
                use_textfsm=False,
            )
            iface = parse_interface_for_ip(ip_brief, ip) or ""

            return {
                "ip": ip,
                "status": "ok" if hostname or iface else "ok",
                "hostname": hostname,
                "interface": iface,
                "message": "",
            }

    except Exception as e:
        return {
            "ip": ip,
            "status": "failed",
            "hostname": "",
            "interface": "",
            "message": f"{e.__class__.__name__}: {e}",
        }


@app.command()
def run(
    subnet: str = typer.Option(
        ..., "--subnet",
        help="IPv4 subnet in CIDR notation (e.g., 10.0.3.0/24).",
        rich_help_panel="Inputs",
    ),
    output_file: Path = typer.Option(
        Path("subnet_inventory.csv"), "--output-file",
        help="Path to write CSV results (ip,hostname,interface,status,message).",
        rich_help_panel="Output",
    ),
    username: Optional[str] = typer.Option(
        None, "--username", "-u", envvar=[ENV_USERNAME],
        help="Device login username (defaults to $NETMIKO_USERNAME if set).",
        rich_help_panel="Credentials",
    ),
    password: Optional[str] = typer.Option(
        None, "--password", "-p", envvar=[ENV_PASSWORD],
        help="Device login password (defaults to $NETMIKO_PASSWORD if set).",
        rich_help_panel="Credentials",
    ),
    secret: Optional[str] = typer.Option(
        None, "--secret", "-s", envvar=[ENV_SECRET],
        help="Enable secret (defaults to $NETMIKO_SECRET if set).",
        rich_help_panel="Credentials",
    ),
    ask_password: bool = typer.Option(
        False, "--ask-password/--no-ask-password",
        help="Prompt for the login password if not provided via CLI/env.",
        rich_help_panel="Credentials",
    ),
    ask_secret: bool = typer.Option(
        False, "--ask-secret/--no-ask-secret",
        help="Prompt for the enable secret if not provided via CLI/env.",
        rich_help_panel="Credentials",
    ),
    device_type: str = typer.Option(
        "cisco_ios", "--device-type",
        help="Netmiko device_type (e.g., cisco_ios, cisco_xe).",
        rich_help_panel="Connection",
    ),
    port: int = typer.Option(
        22, "--port",
        help="SSH port.",
        rich_help_panel="Connection",
    ),
    timeout: float = typer.Option(
        15.0, "--timeout",
        help="Connection/command timeout in seconds.",
        rich_help_panel="Connection",
    ),
    keepalive: int = typer.Option(
        5, "--keepalive",
        help="TCP keepalive interval in seconds.",
        rich_help_panel="Connection",
    ),
    global_delay_factor: Optional[float] = typer.Option(
        None, "--global-delay-factor",
        help="Increase if devices are slow to respond (e.g., 2.0).",
        rich_help_panel="Connection",
    ),
    max_workers: int = typer.Option(
        50, "--max-workers",
        help="Max concurrent sessions (increase for faster scans).",
        rich_help_panel="Execution",
    ),
    verbose: bool = typer.Option(
        False, "--verbose/--quiet",
        help="Enable verbose logging.",
        rich_help_panel="Output",
    ),
):
    """Scan a subnet, try SSH to each IP, collect hostname and interface, save CSV.

    Exits non-zero if any target fails to connect.
    """
    # Resolve creds
    username, password, secret = resolve_credentials(
        username=username,
        password=password,
        secret=secret,
        ask_password=ask_password,
        ask_secret=ask_secret,
    )

    # Build IP list from subnet
    try:
        net: IPv4Network = ip_network(subnet, strict=False)  # allow host-like /32
    except Exception as e:
        raise typer.BadParameter(f"Invalid subnet '{subnet}': {e}")

    targets: List[str] = [str(ip) for ip in net.hosts()] or [str(net.network_address)]

    console.print(f"[bold]Scanning[/bold] {len(targets)} IP(s) in subnet [cyan]{subnet}[/cyan] ...")

    results: List[Dict[str, str]] = []

    # Set up a progress bar
    progress = Progress(
        SpinnerColumn(),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TextColumn("•"),
        TextColumn("{task.description}"),
        TimeElapsedColumn(),
        console=console,
    )

    task_id = progress.add_task("Connecting", total=len(targets))

    with progress:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [
                pool.submit(
                    discover_host,
                    ip,
                    device_type=device_type,
                    port=port,
                    username=username,
                    password=password,
                    secret=secret,
                    timeout=timeout,
                    keepalive=keepalive,
                    global_delay_factor=global_delay_factor,
                    verbose=verbose,
                )
                for ip in targets
            ]

            for fut in as_completed(futures):
                res = fut.result()
                results.append(res)
                progress.advance(task_id)

    # Sort results by IP for stable output
    results.sort(key=lambda r: r.get("ip", ""))

    # Write CSV
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["ip", "hostname", "interface", "status", "message"],
        )
        writer.writeheader()
        writer.writerows(results)

    # Show a summary table
    table = Table(title=f"Subnet Discovery Results ({subnet})")
    table.add_column("IP", style="cyan")
    table.add_column("Hostname", style="green")
    table.add_column("Interface", style="magenta")
    table.add_column("Status")
    table.add_column("Message", overflow="fold")

    failures = 0
    for r in results:
        status = r.get("status", "")
        if status != "ok":
            failures += 1
        table.add_row(
            r.get("ip", ""),
            r.get("hostname", ""),
            r.get("interface", ""),
            status,
            r.get("message", ""),
        )

    console.print(table)
    console.print(f"CSV written to: [bold]{output_file}[/bold]")

    if failures:
        console.print(f"[red]{failures}[/red] host(s) failed.")
        raise typer.Exit(code=1)


if __name__ == "__main__":  # pragma: no cover
    app()