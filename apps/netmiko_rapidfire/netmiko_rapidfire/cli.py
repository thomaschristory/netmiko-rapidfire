"""Netmiko Rapidfire CLI

A simple, well-documented command-line tool to push configuration commands to
multiple Cisco IOS devices using Netmiko. It reads a flat list of hostnames/IPs
from a file and a list of configuration commands from another file.

Key features
- Typer-based CLI (easy to use; great --help output)
- Rich-powered output (progress bar and summary table)
- Credentials via environment or CLI options (with optional prompts)
- Concurrent execution across devices for speed
- Clear per-device success/failure reporting

Environment variables
- NETMIKO_USERNAME: default username if --username omitted
- NETMIKO_PASSWORD: default password if --password omitted
- NETMIKO_SECRET:   default enable secret if --secret omitted

Example usage (with uv)
- Run from the repository root (workspace root):
  uv run -p apps/netmiko_rapidfire netmiko-rapidfire \
    --hosts-file hosts.txt \
    --config-file config.txt \
    --username admin --ask-password --secret s3cr3t --verbose

Note: This script avoids classes for readability, relying on small functions.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
import os
import sys
import time

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, TimeElapsedColumn
from rich.table import Table
from rich.traceback import install as rich_traceback_install

# Better tracebacks with Rich for easier debugging if something goes wrong.
rich_traceback_install(show_locals=False)

# Instantiate a global Typer app and Rich console for colorful output.
app = typer.Typer(no_args_is_help=True, rich_markup_mode="rich")
console = Console()

# Standard environment variable names for credentials
ENV_USERNAME = "NETMIKO_USERNAME"
ENV_PASSWORD = "NETMIKO_PASSWORD"
ENV_SECRET = "NETMIKO_SECRET"

# Import Netmiko lazily in configure_device to keep CLI import fast and
# provide a nicer error message if Netmiko isn't installed yet.


def load_lines(
    path: Path,
    *,
    ignore_blank: bool = True,
    ignore_comments: bool = True,
    comment_prefixes: Tuple[str, ...] = ("#", "!", ";"),
) -> List[str]:
    """Load non-empty, non-comment lines from a text file.

    Parameters
    - path: Path to the text file.
    - ignore_blank: Drop blank/whitespace-only lines if True.
    - ignore_comments: Drop lines starting with comment prefixes if True.
    - comment_prefixes: Tuple of prefixes considered comments.

    Returns
    - A list of processed lines without surrounding whitespace.
    """
    lines: List[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if ignore_blank and not line:
            continue
        if ignore_comments and line.startswith(comment_prefixes):
            continue
        lines.append(line)
    return lines


def resolve_credentials(
    username: Optional[str],
    password: Optional[str],
    secret: Optional[str],
    ask_password: bool,
    ask_secret: bool,
) -> Tuple[str, Optional[str], Optional[str]]:
    """Resolve credentials using CLI options, environment variables, and prompts.

    Order of precedence (highest to lowest):
    1) CLI value provided explicitly
    2) Environment variables (NETMIKO_USERNAME / PASSWORD / SECRET)
    3) Interactive prompt if requested or necessary

    Returns
    - (username, password, secret)
    """
    # Username
    if not username:
        username = os.getenv(ENV_USERNAME)
    if not username:
        # This is the only value we always need; prompt if still missing.
        username = typer.prompt("Username", type=str)

    # Password
    if password is None:
        env_pw = os.getenv(ENV_PASSWORD)
        if env_pw:
            password = env_pw
        elif ask_password:
            password = typer.prompt("Password", hide_input=True)
        else:
            # It's valid to proceed without a password (e.g., key-based auth or AAA)
            password = None

    # Secret (enable password)
    if secret is None:
        env_secret = os.getenv(ENV_SECRET)
        if env_secret:
            secret = env_secret
        elif ask_secret:
            secret = typer.prompt("Enable secret", hide_input=True)
        else:
            secret = None

    return username, password, secret


def configure_device(
    host: str,
    *,
    device_type: str,
    port: int,
    username: str,
    password: Optional[str],
    secret: Optional[str],
    commands: List[str],
    timeout: float,
    keepalive: int,
    global_delay_factor: Optional[float],
    verbose: bool,
    log_dir: Optional[Path],
    save: bool,
) -> Dict[str, str]:
    """Connect to a single device and push the configuration.

    Returns a result dictionary with keys:
    - host: device hostname/IP
    - status: "ok" | "failed"
    - message: brief message describing the outcome or error
    - output: raw output from the device (when available)
    """
    start = time.time()
    try:
        from netmiko import ConnectHandler
        from netmiko.exceptions import (
            NetmikoAuthenticationException,
            NetmikoTimeoutException,
        )
    except Exception as e:  # pragma: no cover - dependency/runtime import guard
        return {
            "host": host,
            "status": "failed",
            "message": f"Netmiko import error: {e}",
            "output": "",
        }

    session_log: Optional[str] = None
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        # Sanitize host for filename usage
        safe = host.replace(":", "-").replace("/", "_")
        session_log = str(log_dir / f"{safe}.log")

    device: Dict[str, object] = {
        "device_type": device_type,
        "host": host,
        "port": port,
        "username": username,
        # Password/secret may be None; Netmiko will handle accordingly.
        "password": password,
        "secret": secret,
        # Timeouts
        "timeout": timeout,
        "conn_timeout": timeout,
        "banner_timeout": timeout,
        # Performance knobs
        "fast_cli": True,
        # Optional logging
        "session_log": session_log,
        # TCP keepalive (helps with some network middleboxes)
        "session_keepalive": True,
        "keepalive": keepalive,
    }
    if global_delay_factor is not None:
        device["global_delay_factor"] = global_delay_factor

    try:
        # Use context manager to ensure clean disconnect even on exceptions.
        with ConnectHandler(**device) as net:
            # Enter enable mode if a secret is provided.
            if secret:
                net.enable()

            # Send configuration commands. Netmiko will enter/exit config mode.
            cfg_output = net.send_config_set(commands)

            # Optionally save the config to NVRAM.
            if save:
                try:
                    save_output = net.save_config()
                except AttributeError:
                    # Fallback for platforms without save_config method
                    save_output = net.send_command_timing("write memory")
            else:
                save_output = ""

            elapsed = f"{time.time() - start:.1f}s"
            return {
                "host": host,
                "status": "ok",
                "message": f"Configured successfully in {elapsed}",
                "output": (cfg_output or "") + ("\n" + save_output if save_output else ""),
            }
    except NetmikoAuthenticationException as e:
        return {
            "host": host,
            "status": "failed",
            "message": f"Authentication failed: {e}",
            "output": "",
        }
    except NetmikoTimeoutException as e:
        return {
            "host": host,
            "status": "failed",
            "message": f"Timeout: {e}",
            "output": "",
        }
    except Exception as e:
        return {
            "host": host,
            "status": "failed",
            "message": f"Error: {e.__class__.__name__}: {e}",
            "output": "",
        }


@app.command()
def run(
    hosts_file: Path = typer.Option(
        ..., exists=True, file_okay=True, dir_okay=False, readable=True,
        help="Path to a file containing a flat list of hostnames/IPs (one per line).",
        rich_help_panel="Inputs",
    ),
    config_file: Path = typer.Option(
        ..., exists=True, file_okay=True, dir_okay=False, readable=True,
        help="Path to a file with configuration commands (one command per line).",
        rich_help_panel="Inputs",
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
        30.0, "--timeout",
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
        10, "--max-workers",
        help="Max concurrent device sessions.",
        rich_help_panel="Execution",
    ),
    save: bool = typer.Option(
        False, "--save/--no-save",
        help="Save the running-config to startup-config after changes.",
        rich_help_panel="Execution",
    ),
    log_dir: Optional[Path] = typer.Option(
        None, "--log-dir",
        help="If set, write per-device Netmiko session logs to this directory.",
        rich_help_panel="Output",
    ),
    verbose: bool = typer.Option(
        False, "--verbose/--quiet",
        help="Enable verbose output (includes per-device details).",
        rich_help_panel="Output",
    ),
) -> None:
    """Run the configuration against all devices in the hosts file.

    This function orchestrates reading inputs, resolving credentials, running
    device operations concurrently, and printing a Rich summary table.
    """
    # Load inputs
    try:
        hosts = load_lines(hosts_file)
        commands = load_lines(config_file)
    except Exception as e:
        console.print(f"[red]Failed to read input files: {e}[/red]")
        raise typer.Exit(code=2)

    if not hosts:
        console.print("[yellow]Host list is empty after filtering comments/blank lines.[/yellow]")
        raise typer.Exit(code=2)
    if not commands:
        console.print("[yellow]Config command list is empty after filtering comments/blank lines.[/yellow]")
        raise typer.Exit(code=2)

    # Resolve credentials based on CLI/env/prompt
    username, password, secret = resolve_credentials(
        username=username,
        password=password,
        secret=secret,
        ask_password=ask_password,
        ask_secret=ask_secret,
    )

    # Announce what will be done (without leaking secrets)
    console.rule("Netmiko Rapidfire")
    console.print(
        f"[bold]Targets:[/bold] {len(hosts)} device(s) | "
        f"[bold]Commands:[/bold] {len(commands)} | "
        f"[bold]Device type:[/bold] {device_type} | "
        f"[bold]Concurrency:[/bold] {max_workers}"
    )

    results: List[Dict[str, str]] = []

    # Prepare a nice progress display while we work
    progress = Progress(
        SpinnerColumn(style="cyan"),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        transient=True,
        console=console,
    )

    with progress:
        task_id = progress.add_task("Configuring devices", total=len(hosts))

        # Run device operations concurrently for speed.
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(
                    configure_device,
                    host,
                    device_type=device_type,
                    port=port,
                    username=username,
                    password=password,
                    secret=secret,
                    commands=commands,
                    timeout=timeout,
                    keepalive=keepalive,
                    global_delay_factor=global_delay_factor,
                    verbose=verbose,
                    log_dir=log_dir,
                    save=save,
                ): host
                for host in hosts
            }

            for future in as_completed(future_map):
                host = future_map[future]
                try:
                    result = future.result()
                except Exception as e:  # Catch unexpected executor errors
                    result = {
                        "host": host,
                        "status": "failed",
                        "message": f"Unhandled error: {e}",
                        "output": "",
                    }
                results.append(result)

                # Update progress and optionally show per-device detail
                progress.advance(task_id)
                status_emoji = "✅" if result.get("status") == "ok" else "❌"
                progress.log(f"{status_emoji} {host}: {result.get('message')}")

                if verbose and result.get("output"):
                    console.rule(f"Output: {host}")
                    console.print(result["output"])  # raw device output

    # Build a summary table
    table = Table(title="Summary", show_lines=False)
    table.add_column("Host", style="bold")
    table.add_column("Status")
    table.add_column("Message")

    failures = 0
    # Keep original order of hosts in the summary for familiarity.
    result_by_host = {r["host"]: r for r in results}
    for host in hosts:
        r = result_by_host.get(host) or {"status": "failed", "message": "No result"}
        status = r.get("status", "failed")
        msg = r.get("message", "")
        if status != "ok":
            failures += 1
        status_text = "[green]ok[/green]" if status == "ok" else "[red]failed[/red]"
        table.add_row(host, status_text, msg)

    console.print(table)

    if failures:
        console.print(f"[red]Completed with {failures} failure(s).[/red]")
        raise typer.Exit(code=1)
    else:
        console.print("[green]All devices configured successfully.[/green]")
        raise typer.Exit(code=0)


# Entry point when executed via `python -m netmiko_rapidfire.cli`
if __name__ == "__main__":
    app()
