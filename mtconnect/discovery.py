"""Descubrimiento automático de dispositivos MTConnect.

Las búsquedas son exclusivamente de lectura y se realizan sobre redes IPv4
privadas detectadas en las interfaces activas, o sobre una red explícita para
pruebas. El número de dispositivos encontrados no está limitado por código.
"""
from __future__ import annotations

import ipaddress
import itertools
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Iterable

from .client import probe
from .network import get_local_ipv4_networks

DEFAULT_PORTS = (5000, 5001)
DEFAULT_WORKERS = 64
BATCH_MULTIPLIER = 8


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
            metadata = probe(base_url, timeout=max(1, int(request_timeout)))
            manufacturer = str(metadata.get("manufacturer", ""))
            device_name = str(metadata.get("device_name", ""))
            description = str(metadata.get("description", ""))
            identity = f"{manufacturer} {device_name} {description}".lower()
            serial_number = str(metadata.get("serial_number", ""))
            identity_key = serial_number or f"ip:{ip}"
            return {
                "ip": ip,
                "port": port,
                "bridge_port": 5010,
                "base_url": base_url,
                "device_name": device_name,
                "device_names": metadata.get("device_names", []),
                "manufacturer": manufacturer,
                "serial_number": serial_number,
                "description": description,
                "items_count": len(metadata.get("items", [])),
                "url": metadata.get("url", ""),
                "is_okuma": "okuma" in identity,
                "identity_key": identity_key,
                "bridge_available": False,
                "bridge_error": "No comprobado",
                "bridge_health": None,
            }
        except Exception:
            # Un puerto abierto no implica que sea un Agent MTConnect válido.
            continue
    return None


def _iter_batches(values: Iterable[str], batch_size: int):
    iterator = iter(values)
    while True:
        batch = list(itertools.islice(iterator, batch_size))
        if not batch:
            return
        yield batch


def _normalize_networks(networks: str | Iterable[str] | None) -> list[ipaddress.IPv4Network]:
    if networks is None:
        networks = get_local_ipv4_networks()
    if isinstance(networks, str):
        networks = [networks]

    parsed: list[ipaddress.IPv4Network] = []
    for item in networks:
        network = ipaddress.ip_network(str(item), strict=False)
        if network.version != 4:
            raise ValueError(f"Solo se admiten redes IPv4: {network}")
        if not network.network_address.is_private:
            raise ValueError(f"Solo se permite escanear redes IPv4 privadas: {network}")
        parsed.append(network)

    if not parsed:
        raise ValueError("No hay redes IPv4 que explorar.")

    # Colapsa subredes solapadas sin perder la prioridad de los adaptadores:
    # la red Ethernet física se explora antes que Wi-Fi.
    collapsed = list(ipaddress.collapse_addresses(parsed))

    def source_priority(network: ipaddress.IPv4Network) -> int:
        source_indexes = [
            index for index, source in enumerate(parsed)
            if source.subnet_of(network)
        ]
        return min(source_indexes, default=len(parsed))

    return sorted(
        collapsed,
        key=lambda network: (
            source_priority(network),
            int(network.network_address),
            network.prefixlen,
        ),
    )


def discover_agents(
    network: str | Iterable[str] | None = None,
    ports: tuple[int, ...] = DEFAULT_PORTS,
    exclude_ips: tuple[str, ...] = (),
    max_workers: int = DEFAULT_WORKERS,
    connect_timeout: float = 0.4,
    request_timeout: float = 2.0,
    on_result: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Busca Agents MTConnect en redes privadas locales.

    Si ``network`` es None, obtiene automáticamente las redes IPv4 de las
    interfaces activas. Puede recibir una sola red o varias redes para pruebas.
    Los resultados no tienen un límite de cantidad de dispositivos. Si se
    proporciona ``on_result``, cada dispositivo válido se notifica tan pronto
    como termina su validación, sin esperar al resto de la subred.
    """
    if not ports or any(not 1 <= port <= 65535 for port in ports):
        raise ValueError("Los puertos configurados no son válidos.")
    if max_workers < 1:
        raise ValueError("max_workers debe ser mayor que cero.")

    excluded = {str(ipaddress.ip_address(ip)) for ip in exclude_ips}
    networks = _normalize_networks(network)
    results_by_ip: dict[str, dict[str, Any]] = {}
    batch_size = max_workers * BATCH_MULTIPLIER

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for subnet in networks:
            targets = (
                str(ip)
                for ip in subnet.hosts()
                if str(ip) not in excluded and not ip.is_loopback and not ip.is_link_local
            )
            for batch in _iter_batches(targets, batch_size):
                futures = {
                    executor.submit(
                        _scan_host,
                        ip,
                        ports,
                        connect_timeout,
                        request_timeout,
                    ): ip
                    for ip in batch
                }
                for future in as_completed(futures):
                    try:
                        result = future.result()
                        if result is not None:
                            results_by_ip[result["ip"]] = result
                            if on_result is not None:
                                try:
                                    on_result(dict(result))
                                except Exception:
                                    # Un consumidor de progreso no debe cancelar el escaneo.
                                    pass
                    except Exception:
                        continue

    return sorted(results_by_ip.values(), key=lambda item: ipaddress.ip_address(item["ip"]))


__all__ = ["discover_agents", "DEFAULT_PORTS", "get_local_ipv4_networks"]
