"""Helpers de presentación para la tabla de variables comunes."""
from __future__ import annotations

from typing import Any, Iterable


def pair_variables_for_table(variables: Iterable[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """Agrupa variables de dos en dos para columnas Variable/Valor x 2.

    Conserva el orden recibido por el parser. Si queda una variable impar,
    el segundo par de columnas permanece vacío en la última fila.
    """
    items = list(variables)
    return [
        (items[index], items[index + 1] if index + 1 < len(items) else None)
        for index in range(0, len(items), 2)
    ]
