"""Cliente HTTP de solo lectura para MTConnect Agent."""
from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .parser import parse_current, parse_probe

DEFAULT_TIMEOUT = 8
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
USER_AGENT = "OkumaCentralMonitor/1.3 (read-only MTConnect client)"
AGENT_PORT_CANDIDATES = (5000, 5001)


def fetch_xml(base_url: str, path: str, timeout: int = DEFAULT_TIMEOUT) -> tuple[bytes, str]:
    """Ejecuta GET y devuelve XML + URL final. No realiza operaciones de escritura."""
    url = base_url.rstrip("/") + "/" + path.lstrip("/")
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/xml, text/xml;q=0.9",
            "User-Agent": USER_AGENT,
            "Connection": "close",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status < 200 or status >= 300:
                raise RuntimeError(f"HTTP {status} al consultar {url}")
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise RuntimeError(
                    f"La respuesta de {url} supera el límite de {MAX_RESPONSE_BYTES // (1024 * 1024)} MB."
                )
            return body, response.geturl()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(1200).decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        finally:
            exc.close()
        raise RuntimeError(f"HTTP {exc.code} al consultar {url}. {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"No se pudo acceder a {url}: {reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError(f"Tiempo de espera agotado al consultar {url}") from exc


def _device_path(device_name: str, command: str) -> str:
    encoded = urllib.parse.quote(device_name, safe="._-")
    return f"{encoded}/{command}"


def _try_paths(base_url: str, paths: list[str], parser, timeout: int = DEFAULT_TIMEOUT):
    errors: list[str] = []
    for path in dict.fromkeys(paths):
        try:
            body, final_url = fetch_xml(base_url, path, timeout=timeout)
            result = parser(body)
            result["url"] = final_url
            result["raw_size"] = len(body)
            return result
        except Exception as exc:
            errors.append(f"{path}: {exc}")
    raise RuntimeError("No se pudo completar la consulta MTConnect. " + " | ".join(errors[-3:]))


def probe(base_url: str, device_name: str = "", timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Obtiene la estructura y los DataItems del dispositivo (/probe)."""
    paths = []
    if device_name.strip():
        paths.append(_device_path(device_name.strip(), "probe"))
    paths.append("probe")
    return _try_paths(
        base_url,
        paths,
        lambda body: parse_probe(body, requested_device=device_name.strip()),
        timeout=timeout,
    )


def current(
    base_url: str,
    device_name: str = "",
    probe_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Obtiene la instantánea actual (/current) en modo exclusivamente lectura."""
    selected_device = device_name.strip()
    metadata = probe_metadata
    # Consultar /probe también cuando el usuario escribió Device Name pero aún
    # no existe metadata en caché. Así se recuperan los nombres, unidades y
    # categorías reales de los DataItems para interpretar /current.
    if metadata is None:
        metadata = probe(base_url, selected_device)
    if not selected_device:
        selected_device = str(metadata.get("device_name", "")).strip()

    paths = []
    if selected_device:
        paths.append(_device_path(selected_device, "current"))
    paths.append("current")

    result = _try_paths(
        base_url,
        paths,
        lambda body: parse_current(
            body,
            item_metadata=(metadata or {}).get("items", []),
            requested_device=selected_device,
        ),
    )
    result["device_name"] = selected_device or (metadata or {}).get("device_name", "")
    result["probe"] = metadata or {}
    return result


def detect_agent(ip: str, scheme: str = "http", ports: tuple[int, ...] = AGENT_PORT_CANDIDATES) -> dict[str, Any]:
    """Prueba /probe en puertos candidatos; no hace un barrido general de la red."""
    results = []
    for port in ports:
        base_url = f"{scheme}://{ip}:{port}"
        try:
            metadata = probe(base_url, timeout=3)
            results.append({"port": port, "metadata": metadata, "url": metadata.get("url", "")})
        except Exception as exc:
            results.append({"port": port, "error": str(exc)})
    return {"ip": ip, "results": results}
