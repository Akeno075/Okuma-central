"""Analizador XML de respuestas MTConnect (sin dependencias externas)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Iterable


STRUCTURAL_TAGS = {
    "MTConnectStreams", "Header", "Streams", "DeviceStream",
    "ComponentStream", "Samples", "Events", "Conditions", "Condition",
    "Assets", "Asset",
}


def local_name(tag: str) -> str:
    """Elimina el namespace XML de una etiqueta."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _text(element: ET.Element) -> str:
    return " ".join(part.strip() for part in element.itertext() if part and part.strip())


def _parse_xml(xml_bytes: bytes) -> ET.Element:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise RuntimeError(f"La respuesta no contiene XML válido: {exc}") from exc

    root_tag = local_name(root.tag)
    if root_tag.lower().endswith("error"):
        detail = _text(root) or "El Agent devolvió un documento de error."
        raise RuntimeError(f"Error MTConnect: {detail[:700]}")
    return root


def parse_probe(xml_bytes: bytes, requested_device: str = "") -> dict:
    """Interpreta /probe y obtiene dispositivos, DataItems y metadatos."""
    root = _parse_xml(xml_bytes)
    root_tag = local_name(root.tag)
    if root_tag != "MTConnectDevices":
        raise RuntimeError(
            f"Se esperaba MTConnectDevices en /probe; se recibió {root_tag}."
        )

    header = next((node for node in root.iter() if local_name(node.tag) == "Header"), None)
    device_elements = [
        node for node in root.iter()
        if local_name(node.tag) == "Device" and node.attrib.get("name")
    ]
    device_names = [node.attrib["name"] for node in device_elements]

    if not device_names:
        raise RuntimeError("El documento /probe no contiene ningún Device con nombre.")

    selected_device = requested_device or device_names[0]
    selected = next((node for node in device_elements if node.attrib.get("name") == selected_device), None)
    if selected is None:
        available = ", ".join(device_names)
        raise RuntimeError(
            f"El dispositivo '{selected_device}' no aparece en /probe. Dispositivos recibidos: {available}"
        )

    items: list[dict[str, str]] = []
    for element in selected.iter():
        if local_name(element.tag) != "DataItem":
            continue
        attrs = element.attrib
        items.append({
            "id": attrs.get("id", ""),
            "name": attrs.get("name", attrs.get("id", "")),
            "type": attrs.get("type", ""),
            "category": attrs.get("category", ""),
            "subType": attrs.get("subType", ""),
            "units": attrs.get("units", ""),
            "nativeUnits": attrs.get("nativeUnits", ""),
            "representation": attrs.get("representation", ""),
        })

    description = next((node for node in selected.iter() if local_name(node.tag) == "Description"), None)
    machine_description = _text(description) if description is not None else ""
    header_attrs = dict(header.attrib) if header is not None else {}

    return {
        "device_names": device_names,
        "device_name": selected_device,
        "manufacturer": description.attrib.get("manufacturer", "") if description is not None else "",
        "serial_number": description.attrib.get("serialNumber", "") if description is not None else "",
        "description": machine_description,
        "header": header_attrs,
        "items": items,
        "root": root_tag,
    }


def _find_device_stream(element: ET.Element, parent_map: dict[ET.Element, ET.Element]) -> str:
    current = element
    while current in parent_map:
        current = parent_map[current]
        if local_name(current.tag) == "DeviceStream":
            return current.attrib.get("name", "")
    return ""


def parse_current(
    xml_bytes: bytes,
    item_metadata: list[dict] | None = None,
    requested_device: str = "",
) -> dict:
    """Interpreta /current y devuelve solo observaciones MTConnect con dataItemId.

    Se filtran los nodos que no son observaciones. Esto evita mostrar como
    observaciones independientes elementos internos de una condición, por
    ejemplo Message o NativeCode.
    """
    root = _parse_xml(xml_bytes)
    root_tag = local_name(root.tag)
    if root_tag != "MTConnectStreams":
        raise RuntimeError(
            f"Se esperaba MTConnectStreams en /current; se recibió {root_tag}."
        )

    metadata_by_id = {
        str(item.get("id")): item
        for item in (item_metadata or [])
        if item.get("id")
    }
    parent_map = {child: parent for parent in root.iter() for child in list(parent)}
    header = next((node for node in root.iter() if local_name(node.tag) == "Header"), None)
    observations: list[dict[str, str]] = []
    stream_devices: set[str] = set()

    for element in root.iter():
        tag = local_name(element.tag)
        if tag == "DeviceStream":
            if element.attrib.get("name"):
                stream_devices.add(element.attrib["name"])
            continue
        if tag in STRUCTURAL_TAGS:
            continue

        data_item_id = element.attrib.get("dataItemId", "")
        if not data_item_id:
            continue

        device_name = _find_device_stream(element, parent_map)
        if device_name:
            stream_devices.add(device_name)
        if requested_device and device_name and device_name != requested_device:
            continue

        text_value = _text(element)
        metadata = metadata_by_id.get(data_item_id, {})
        name = metadata.get("name") or data_item_id
        units = metadata.get("units", "")
        category = metadata.get("category", "")
        data_type = metadata.get("type", tag)
        subtype = metadata.get("subType", element.attrib.get("subType", ""))

        details: list[str] = []
        for key in ("state", "severity", "nativeCode", "qualifier", "compositionId", "code"):
            if element.attrib.get(key):
                details.append(f"{key}={element.attrib[key]}")
        # Las condiciones MTConnect pueden llevar campos hijos como Message,
        # NativeCode o Qualifier. Se conservan en Detalle y no se duplican como
        # observaciones porque esos hijos normalmente carecen de dataItemId.
        for child in list(element):
            child_value = _text(child)
            if child_value:
                details.append(f"{local_name(child.tag)}={child_value}")

        observations.append({
            "device_name": device_name,
            "name": name,
            "id": data_item_id,
            "type": data_type,
            "category": category,
            "subType": subtype,
            "value": text_value or "(sin valor textual)",
            "units": units,
            "timestamp": element.attrib.get("timestamp", ""),
            "sequence": element.attrib.get("sequence", ""),
            "details": "; ".join(details),
            "xml_tag": tag,
        })

    if requested_device and requested_device not in stream_devices:
        received = ", ".join(sorted(stream_devices)) or "ninguno"
        raise RuntimeError(
            f"/current no devolvió un DeviceStream para '{requested_device}'. "
            f"Dispositivos recibidos: {received}"
        )

    return {
        "header": dict(header.attrib) if header is not None else {},
        "device_names": sorted(stream_devices),
        "observations": observations,
        "root": root_tag,
    }


def _normalise(value: str) -> str:
    return "".join(char.lower() for char in value if char.isalnum())


def find_summary_value(observations: Iterable[dict], aliases: tuple[str, ...]) -> str:
    wanted = {_normalise(alias) for alias in aliases}
    for observation in observations:
        keys = {
            _normalise(str(observation.get("name", ""))),
            _normalise(str(observation.get("id", ""))),
        }
        if wanted.intersection(keys):
            value = str(observation.get("value", ""))
            unit = str(observation.get("units", ""))
            return f"{value} {unit}".strip()
    return "No publicado por este dispositivo"


def make_summary(observations: list[dict]) -> list[tuple[str, str]]:
    """Construye un resumen usando etiquetas habituales de Okuma MTConnect."""

    operational_mode = find_summary_value(
        observations, ("fmode", "f1mode", "f2mode")
    )
    cnc_mode = find_summary_value(observations, ("pmode",))

    summary = [
        ("Disponibilidad", find_summary_value(observations, ("avail", "availability"))),
        ("Paro de emergencia", find_summary_value(observations, ("estop", "emergencyStop"))),
        ("Modo de operación", operational_mode),
        ("Modo CNC", cnc_mode),
        ("Programa CNC", find_summary_value(observations, ("pprogram", "p1program", "p2program"))),
        ("Ejecución", find_summary_value(observations, ("pexecution", "p1execution", "p2execution"))),
        ("Piezas producidas", find_summary_value(observations, ("ppartcount", "p1partcount", "p2partcount"))),
        ("Velocidad husillo 1", find_summary_value(observations, ("S1speed", "s1speed", "MS1speed"))),
        ("Carga husillo 1", find_summary_value(observations, ("S1load", "s1load", "MS1load"))),
        ("Posición eje X", find_summary_value(observations, ("X1actm", "x1actm", "MX1actm"))),
        ("Posición eje Z", find_summary_value(observations, ("Z1actm", "z1actm", "MZ1actm"))),
    ]

    conditions = [
        observation for observation in observations
        if observation.get("category", "").upper() == "CONDITION"
        or observation.get("xml_tag", "").lower() in {"normal", "warning", "fault", "unavailable"}
    ]

    if conditions:
        parts = []
        for observation in conditions[:5]:
            part = f"{observation.get('name')}: {observation.get('xml_tag')} {observation.get('value')}"
            if observation.get("details"):
                part += f" ({observation['details']})"
            parts.append(part)

        alarm_text = " | ".join(parts)

        if len(conditions) > 5:
            alarm_text += f" | ... ({len(conditions)} condiciones)"
    else:
        alarm_text = "No se recibieron observaciones CONDITION; no confirma ausencia de alarmas"

    summary.append(("Alarmas / condiciones", alarm_text))
    return summary
