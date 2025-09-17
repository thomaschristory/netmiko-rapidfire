"""Netmiko Rapidfire CLI package.

This package exposes a Typer application entry point under
`netmiko_rapidfire.cli:app`, registered as the `netmiko-rapidfire` script.

The CLI connects to multiple Cisco IOS devices using Netmiko and pushes a
list of configuration commands read from a file.
"""

__all__ = ["__version__"]
__version__ = "0.1.0"
