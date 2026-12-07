"""Cliente HTTP para el ThincBridge instalado en el CNC.

Contrato esperado del puente:
- GET  /health
- GET  /api/common-variables
- GET  /api/common-variable?index=N
- POST /api/common-variables/write  {
    "index": N, "value": NUMBER, "expected_old_value": NUMBER, "confirm": true
  }

La escritura solo se permite cuando /health indica explícitamente
write_enabled=true y read_only=false. Cada cambio se verifica en el CNC y
permanece aplicado hasta una nueva escritura; no hay restauración automática.
"""
from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class ThincBridgeError(RuntimeError):
    """Error de comunicación o respuesta del ThincBridge."""


class ThincBridgeClient:
    def __init__(
        self,
        host: str,
        port: int = 5010,
        scheme: str = "http",
        timeout: float = 30.0,
        api_token: str | None = None,
    ):
        host = (host or "").strip()
        if not host:
            raise ValueError("Selecciona un torno detectado antes de conectar con ThincBridge.")
        if not 1 <= int(port) <= 65535:
            raise ValueError("El puerto del ThincBridge no es válido.")
        if scheme not in {"http", "https"}:
            raise ValueError("El protocolo debe ser HTTP o HTTPS.")
        self.base_url = f"{scheme}://{host}:{int(port)}"
        self.timeout = timeout
        self.api_token = (api_token if api_token is not None else os.environ.get("OKUMA_THINC_TOKEN", "")).strip()

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None
        headers = {"Accept": "application/json", "Connection": "close"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        if payload is not None:
            data = json.dumps(payload, allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read(2 * 1024 * 1024 + 1)
                if len(body) > 2 * 1024 * 1024:
                    raise ThincBridgeError("La respuesta del ThincBridge supera 2 MB.")
                result = json.loads(body.decode("utf-8-sig"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read(1500).decode("utf-8", errors="replace")
            except OSError:
                pass
            finally:
                exc.close()
            try:
                parsed = json.loads(detail) if detail else {}
                detail = str(parsed.get("error") or detail)
            except (ValueError, AttributeError):
                pass
            if exc.code == 401:
                raise ThincBridgeError(
                    "ThincBridge requiere autenticación. Configura OKUMA_THINC_TOKEN "
                    "en la computadora central y el mismo token en el archivo de configuración del puente."
                ) from exc
            raise ThincBridgeError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise ThincBridgeError(f"No se pudo conectar con {self.base_url}: {exc.reason}") from exc
        except (TimeoutError, OSError) as exc:
            raise ThincBridgeError(f"No se pudo completar la solicitud al ThincBridge: {exc}") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ThincBridgeError("El ThincBridge respondió con JSON no válido.") from exc

        if not isinstance(result, dict):
            raise ThincBridgeError("La respuesta del ThincBridge no es un objeto JSON.")
        if result.get("ok") is False:
            raise ThincBridgeError(str(result.get("error") or "El ThincBridge rechazó la solicitud."))
        return result

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def get_published_variables(self) -> dict[str, Any]:
        """Obtiene las variables que MTConnect publique actualmente."""
        return self._request("GET", "/api/common-variables")

    def read_variable(self, index: int) -> dict[str, Any]:
        index = self._validate_index(index)
        query = urllib.parse.urlencode({"index": index})
        try:
            return self._request("GET", f"/api/common-variable?{query}")
        except ThincBridgeError as exc:
            # Compatibilidad temporal: el puente actual solamente devuelve el
            # rango completo publicado por MTConnect (hoy CV1-CV30).
            if "HTTP 404" not in str(exc) and "HTTP 405" not in str(exc):
                raise
            published = self.get_published_variables()
            for item in published.get("variables", []):
                if int(item.get("index", -1)) == index:
                    return {
                        "ok": True,
                        "index": index,
                        "value": item.get("value"),
                        "source": "MTConnect current",
                    }
            raise ThincBridgeError(
                f"CV{index} no está dentro del rango publicado actualmente por MTConnect. "
                "La lectura individual CV1-CV1000 se habilitará al actualizar el ThincBridge."
            ) from exc

    def write_variable(
        self, index: int, value: float, *, expected_old_value: float
    ) -> dict[str, Any]:
        """Solicita una escritura compare-and-set y exige lectura de verificación.

        El puente solo escribe si el valor actual todavía coincide con el valor
        que la interfaz leyó antes de pedir confirmación. Esto evita sobrescribir
        silenciosamente un cambio concurrente.
        """
        index = self._validate_index(index)
        number = float(value)
        expected = float(expected_old_value)
        if not math.isfinite(number):
            raise ValueError("El valor nuevo debe ser un número finito.")
        if not math.isfinite(expected):
            raise ValueError("El valor actual esperado debe ser un número finito.")

        health = self.health()
        if health.get("write_enabled") is not True or health.get("read_only") is not False:
            raise ThincBridgeError(
                "La escritura sigue deshabilitada en el ThincBridge. "
                "Se requiere una versión que informe write_enabled=true y read_only=false."
            )
        if int(health.get("common_variable_count", 0) or 0) < index:
            raise ThincBridgeError(
                f"THINC no reporta capacidad suficiente para CV{index}."
            )

        result = self._request(
            "POST",
            "/api/common-variables/write",
            {
                "index": index,
                "value": number,
                "expected_old_value": expected,
                "confirm": True,
            },
        )
        if result.get("verified") is not True:
            raise ThincBridgeError(
                "El puente no confirmó la escritura. Consulta de nuevo la variable "
                "antes de intentar otra operación."
            )
        return result

    @staticmethod
    def _validate_index(index: int) -> int:
        try:
            parsed = int(index)
        except (TypeError, ValueError) as exc:
            raise ValueError("El índice de variable debe ser un entero entre 1 y 1000.") from exc
        if str(parsed) != str(index).strip() or not 1 <= parsed <= 1000:
            raise ValueError("El índice de variable debe estar entre CV1 y CV1000.")
        return parsed
