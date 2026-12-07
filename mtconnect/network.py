"""Detección de redes IPv4 locales para descubrimiento MTConnect.

En Windows se consulta Get-NetIPAddress mediante PowerShell. En otros sistemas,
psutil es opcional. Solo se consideran direcciones privadas IPv4 no loopback ni
link-local para evitar barridos accidentales de interfaces públicas.
"""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import subprocess
from typing import Any


def _interface_priority(alias: str) -> int:
    """Prioriza Ethernet físico, después Wi-Fi y finalmente otras interfaces."""
    name = alias.strip().lower()
    if name == "ethernet" or name.startswith("ethernet "):
        return 0
    if name in {"wi-fi", "wifi", "wlan"} or "wi-fi" in name or "wireless" in name:
        return 1
    return 2


def _normalize_interface_records(records: Any) -> list[str]:
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list):
        raise ValueError("La información de interfaces de red no tiene un formato válido.")

    priorities: dict[str, int] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        address = str(record.get("IPAddress") or record.get("ip") or "").strip()
        prefix = record.get("PrefixLength", record.get("prefixlen"))
        alias = str(record.get("InterfaceAlias") or record.get("interface") or "")
        try:
            interface = ipaddress.ip_interface(f"{address}/{int(prefix)}")
        except (ValueError, TypeError):
            continue
        ip = interface.ip
        if ip.version != 4 or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            continue
        if not ip.is_private:
            continue
        network = str(interface.network)
        priority = _interface_priority(alias)
        priorities[network] = min(priority, priorities.get(network, priority))

    return sorted(
        priorities,
        key=lambda item: (
            priorities[item],
            int(ipaddress.ip_network(item).network_address),
            ipaddress.ip_network(item).prefixlen,
        ),
    )


def _windows_interface_records() -> Any:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise RuntimeError("PowerShell no está disponible para detectar las redes IPv4 locales.")

    # Get-NetAdapter -Physical excluye adaptadores virtuales de VMware,
    # VirtualBox e Hyper-V. Se conservan Ethernet y Wi-Fi físicos activos.
    command = (
        "$physical = @(Get-NetAdapter -Physical -ErrorAction Stop | "
        "Where-Object {$_.Status -eq 'Up'}); "
        "$up = @($physical | Select-Object -ExpandProperty InterfaceIndex); "
        "Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred -ErrorAction SilentlyContinue | "
        "Where-Object {($up -contains $_.InterfaceIndex) -and "
        "$_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*'} | "
        "Select-Object IPAddress,PrefixLength,InterfaceAlias,InterfaceIndex | ConvertTo-Json -Compress"
    )
    completed = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"No se pudieron consultar las interfaces IPv4 físicas: {detail or 'PowerShell devolvió un error.'}")
    output = completed.stdout.strip()
    if not output:
        return []
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError("PowerShell devolvió datos de red que no pudieron interpretarse.") from exc


def _psutil_interface_records() -> list[dict[str, Any]]:
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "No fue posible detectar automáticamente las redes. En Windows se requiere PowerShell; "
            "como alternativa instala psutil con: python -m pip install psutil."
        ) from exc

    records: list[dict[str, Any]] = []
    stats = psutil.net_if_stats()
    for interface_name, addresses in psutil.net_if_addrs().items():
        if interface_name in stats and not stats[interface_name].isup:
            continue
        for address in addresses:
            if address.family == socket.AF_INET and address.address and address.netmask:
                try:
                    prefix = ipaddress.IPv4Network(f"0.0.0.0/{address.netmask}").prefixlen
                except ValueError:
                    continue
                records.append({"IPAddress": address.address, "PrefixLength": prefix})
    return records


def get_local_ipv4_networks() -> list[str]:
    """Devuelve las subredes privadas IPv4 asociadas a interfaces activas.

    No presupone una IP concreta ni una cantidad de tornos. Las IP se descubren
    durante el escaneo de cada subred. No se exploran interfaces públicas.
    """
    if os.name == "nt":
        try:
            records = _windows_interface_records()
        except (RuntimeError, OSError, subprocess.SubprocessError):
            records = _psutil_interface_records()
    else:
        records = _psutil_interface_records()

    networks = _normalize_interface_records(records)
    if not networks:
        raise RuntimeError(
            "No se encontraron redes IPv4 privadas activas. Comprueba que la computadora "
            "esté conectada a la red industrial o agrega psutil como alternativa de detección."
        )
    return networks


__all__ = ["get_local_ipv4_networks"]
