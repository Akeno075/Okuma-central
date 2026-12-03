from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
POLICY_PATH = DATA_DIR / "thinc_write_policy.json"

DEFAULT_POLICY: dict[str, Any] = {
    "version": 1,
    "enabled": False,
    "machine_ip": "",
    "subsystem": "NC_AL",
    "rules": [],
}


class PolicyError(PermissionError):
    """La política local no autoriza el cambio solicitado."""


def ensure_policy_file(path: Path = POLICY_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(
            json.dumps(DEFAULT_POLICY, indent=4, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return path


def load_write_policy(path: Path = POLICY_PATH) -> dict[str, Any]:
    ensure_policy_file(path)
    try:
        policy = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyError(f"No se pudo leer la política de escritura: {exc}") from exc
    if not isinstance(policy, dict):
        raise PolicyError("La política debe ser un objeto JSON.")
    if policy.get("enabled") is not True:
        return policy
    if not isinstance(policy.get("rules", []), list):
        raise PolicyError("El campo 'rules' debe ser una lista.")
    return policy


def validate_write_permission(
    policy: dict[str, Any],
    machine_ip: str,
    subsystem: str,
    index: int,
    value: float,
) -> dict[str, Any]:
    """Valida IP, subsistema, índice y límites; no realiza ninguna escritura."""
    if policy.get("enabled") is not True:
        raise PolicyError(
            "La escritura está deshabilitada. Primero debe habilitarse una regla "
            "específica en data/thinc_write_policy.json."
        )

    ip = str(machine_ip).strip()
    configured_ip = str(policy.get("machine_ip", "")).strip()
    if not ip or not configured_ip or ip.casefold() != configured_ip.casefold():
        raise PolicyError("La IP seleccionada no coincide con la máquina autorizada en la política.")

    subsystem_value = str(subsystem).strip().upper()
    allowed_subsystem = str(policy.get("subsystem", "")).strip().upper()
    if not subsystem_value or subsystem_value != allowed_subsystem:
        raise PolicyError("El subsistema solicitado no coincide con el autorizado.")

    if isinstance(index, bool) or not isinstance(index, int) or index < 1:
        raise PolicyError("El índice debe ser un entero positivo.")

    try:
        numeric_value = float(value)
    except (TypeError, ValueError) as exc:
        raise PolicyError("El nuevo valor debe ser numérico.") from exc
    if not math.isfinite(numeric_value):
        raise PolicyError("El nuevo valor debe ser finito.")

    for rule in policy.get("rules", []):
        if not isinstance(rule, dict) or rule.get("enabled") is not True:
            continue
        if int(rule.get("index", -1)) != index:
            continue
        try:
            minimum = float(rule["min"])
            maximum = float(rule["max"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PolicyError(f"La regla de CV{index} no contiene límites numéricos válidos.") from exc
        if not math.isfinite(minimum) or not math.isfinite(maximum) or minimum > maximum:
            raise PolicyError(f"Los límites configurados para CV{index} no son válidos.")
        if not minimum <= numeric_value <= maximum:
            raise PolicyError(
                f"El valor {numeric_value:g} está fuera del rango autorizado "
                f"[{minimum:g}, {maximum:g}] para CV{index}."
            )
        if not str(rule.get("reason", "")).strip():
            raise PolicyError(f"La regla de CV{index} requiere una justificación.")
        return rule

    raise PolicyError(f"No existe una regla habilitada para CV{index} en {ip}.")


def confirmation_phrase(machine_ip: str, subsystem: str, index: int) -> str:
    return f"ESCRIBIR {machine_ip} {subsystem.upper()} CV{index}"
