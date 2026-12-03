"""Descubrimiento automático de dispositivos MTConnect.
Todas las operaciones son exclusivamente de lectura.
"""
from __future__ import annotations

import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .client import probe


DEFAULT_PORTS = (5000, 5001)
DEFAULT_WORKERS = 48


def _port_is_open(ip: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _scan_host(
    ip: str,
    ports: tuple[int, ...],
    connect_timeout: float,
    request_timeout: float,
) -> dict[str, Any] | None:

    for port in ports:
        if not _port_is_open(ip, port, connect_timeout):
            continue

        base_url = f"http://{ip}:{port}"

        try:
            metadata = probe(base_url, timeout=int(request_timeout))

            manufacturer = str(metadata.get("manufacturer", ""))
            device_name = str(metadata.get("device_name", ""))
            description = str(metadata.get("description", ""))

            identity = f"{manufacturer} {device_name} {description}".lower()

            return {
                "ip": ip,
                "port": port,
                "base_url": base_url,
                "device_name": device_name,
                "device_names": metadata.get("device_names", []),
                "manufacturer": manufacturer,
                "serial_number": metadata.get("serial_number", ""),
                "description": description,
                "items_count": len(metadata.get("items", [])),
                "url": metadata.get("url", ""),
                "is_okuma": "okuma" in identity,
            }

        except Exception:
            # El puerto está abierto, pero no necesariamente es un Agent MTConnect.
            continue

    return None


def discover_agents(
    network: str,
    ports: tuple[int, ...] = DEFAULT_PORTS,
    exclude_ips: tuple[str, ...] = (),
    max_workers: int = DEFAULT_WORKERS,
    connect_timeout: float = 0.4,
    request_timeout: float = 3.0,
) -> list[dict[str, Any]]:
    """Busca Agents MTConnect en una red IPv4."""

    subnet = ipaddress.ip_network(network, strict=False)

    if subnet.version != 4:
        raise ValueError("Solo se admiten redes IPv4.")

    if subnet.num_addresses > 4096:
        raise ValueError("La red es demasiado grande para este descubrimiento.")

    if not ports or any(not 1 <= port <= 65535 for port in ports):
        raise ValueError("Los puertos configurados no son válidos.")

    excluded = {
        str(ipaddress.ip_address(ip))
        for ip in exclude_ips
    }

    targets = [
        str(ip)
        for ip in subnet.hosts()
        if str(ip) not in excluded
    ]

    if not targets:
        return []

    results: list[dict[str, Any]] = []

    workers = min(max_workers, len(targets))

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(
                _scan_host,
                ip,
                ports,
                connect_timeout,
                request_timeout,
            ): ip
            for ip in targets
        }

        for future in as_completed(futures):
            try:
                result = future.result()
                if result is not None:
                    results.append(result)
            except Exception:
                continue

    return sorted(
        results,
        key=lambda item: ipaddress.ip_address(item["ip"]),
    )


__all__ = ["discover_agents", "DEFAULT_PORTS"]
