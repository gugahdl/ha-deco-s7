"""Sensores do Deco S7."""
from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DecoConfigEntry
from .const import DOMAIN, MANUFACTURER, MODEL, node_device_name
from .coordinator import DecoDataUpdateCoordinator, DecoUpnpCoordinator
from .entity import DecoEntity


def _hub_device_id(hass: HomeAssistant, entry: DecoConfigEntry) -> str | None:
    """Id (no registro) do device hub, p/ aninhar os nos via `via_device_id`.
    O hub e criado em __init__.async_setup_entry antes das plataformas, entao
    normalmente ja existe aqui."""
    hub = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    return hub.id if hub else None


@dataclass(frozen=True, kw_only=True)
class DecoSensorEntityDescription(SensorEntityDescription):
    """Descricao de sensor com funcoes de valor/atributos."""

    value_fn: Callable[[dict[str, Any]], StateType]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


_SECRET_KEY_HINTS = ("password", "passwd", "pwd", "psk")


def _redact(obj: Any) -> Any:
    """Redige recursivamente valores de chaves sensiveis (senha PPPoE/WiFi/PSK)
    antes de expor como atributo. Blindagem p/ instalacoes com PPPoE/estatica."""
    if isinstance(obj, dict):
        return {
            k: ("***" if any(h in k.lower() for h in _SECRET_KEY_HINTS) else _redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact(i) for i in obj]
    return obj


def _decode_b64(value: Any) -> Any:
    """SSIDs/nomes vem em base64 no payload do Deco."""
    if not isinstance(value, str) or not value:
        return value
    try:
        return base64.b64decode(value).decode("utf-8")
    except Exception:  # noqa: BLE001
        return value


def _primary_ssid(wlan: dict[str, Any]) -> str | None:
    """SSID host da primeira banda (schema real: wlan[band][host][ssid], base64)."""
    for band in wlan.values():
        if isinstance(band, dict):
            ssid = band.get("host", {}).get("ssid")
            if ssid:
                return _decode_b64(ssid)
    return None


def _wlan_summary(wlan: dict[str, Any]) -> dict[str, Any]:
    """Resumo SEGURO do WiFi por banda. NUNCA inclui senha (o payload cru do
    Deco traz host/guest password em base64 -> jamais expor como atributo)."""
    out: dict[str, Any] = {}
    for band_key, band in wlan.items():
        if not isinstance(band, dict):
            continue
        host = band.get("host", {}) if isinstance(band.get("host"), dict) else {}
        guest = band.get("guest", {}) if isinstance(band.get("guest"), dict) else {}
        out[band_key] = {
            "ssid": _decode_b64(host.get("ssid", "")),
            "enable": host.get("enable"),
            "channel": host.get("channel"),
            "encryption_mode": host.get("encryption_mode"),
            "guest_ssid": _decode_b64(guest.get("ssid", "")) if guest else None,
            "guest_enable": guest.get("enable") if guest else None,
        }
    return out


# campos enxutos da lista de clientes (evita estourar o limite de 16KB de
# atributos de UMA entidade; mesmo conjunto do antigo /clients_light do addon)
_LIGHT_FIELDS = (
    "name",
    "ip",
    "online",
    "connection_type",
    "signal_level",
)


def _light_clients(clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: c.get(k) for k in _LIGHT_FIELDS} for c in clients]


def _cpu_percent(data: dict[str, Any]) -> int | None:
    """cpu_usage do router vem como fracao (ex.: '0.31') -> converte pra %."""
    v = data.get("performance", {}).get("cpu_usage")
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def _mem_percent(data: dict[str, Any]) -> int | None:
    v = data.get("performance", {}).get("mem_usage")
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def _master_software_ver(data: dict[str, Any]) -> str | None:
    for d in data.get("devices", []):
        if d.get("role") == "master" and d.get("software_ver"):
            return d["software_ver"]
    devices = data.get("devices", [])
    return devices[0].get("software_ver") if devices else None


# --- sensores que vem do coordinator vxWorks ---
DATA_SENSORS: tuple[DecoSensorEntityDescription, ...] = (
    DecoSensorEntityDescription(
        key="client_list",
        translation_key="client_list",
        icon="mdi:lan",
        value_fn=lambda d: sum(1 for c in d.get("clients", []) if c.get("online")),
        attrs_fn=lambda d: {
            "clients": _light_clients(d.get("clients", [])),
            "count": len(d.get("clients", [])),
            "online_count": sum(1 for c in d.get("clients", []) if c.get("online")),
        },
    ),
    DecoSensorEntityDescription(
        key="usage_monthly",
        translation_key="usage_monthly",
        icon="mdi:chart-donut",
        native_unit_of_measurement=UnitOfInformation.GIGABYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        value_fn=lambda d: d.get("usage", {}).get("total_gb"),
        attrs_fn=lambda d: {
            "month": d.get("usage", {}).get("month"),
            "clients": d.get("usage", {}).get("clients", []),
        },
    ),
    DecoSensorEntityDescription(
        key="nodes",
        translation_key="nodes",
        icon="mdi:router-wireless",
        native_unit_of_measurement="nós",
        value_fn=lambda d: len(d.get("devices", [])),
        attrs_fn=lambda d: {"devices": d.get("devices", [])},
    ),
    DecoSensorEntityDescription(
        key="wan_status",
        translation_key="wan_status",
        icon="mdi:wan",
        value_fn=lambda d: d.get("wan", {}).get("ipv4", {}).get("inet_status"),
        attrs_fn=lambda d: {
            "wan": _redact(d.get("wan", {})),
            "wan_ipv4": _redact(d.get("wan_ipv4", {})),
        },
    ),
    DecoSensorEntityDescription(
        key="performance",
        translation_key="performance",
        icon="mdi:cpu-64-bit",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_cpu_percent,
        attrs_fn=lambda d: {
            "cpu_percent": _cpu_percent(d),
            "mem_percent": _mem_percent(d),
            "performance": d.get("performance", {}),
        },
    ),
    DecoSensorEntityDescription(
        key="memory",
        translation_key="memory",
        icon="mdi:memory",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # valor principal = uso %, igual ao "CPU %"; a DISPONIVEL (livre) fica no
        # atributo mem_free_percent. OBS: o router entrega isso cacheado (varia
        # devagar, nao segundo a segundo como a velocidade dos clientes).
        value_fn=_mem_percent,
        attrs_fn=lambda d: {
            "mem_used_percent": _mem_percent(d),
            "mem_free_percent": (
                None if _mem_percent(d) is None else 100 - _mem_percent(d)
            ),
        },
    ),
    DecoSensorEntityDescription(
        key="firmware",
        translation_key="firmware",
        icon="mdi:chip",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_master_software_ver,
        # sem attrs: cloud?form=firmware_status saiu do poll (gerava erro no httpd)
    ),
    DecoSensorEntityDescription(
        key="wifi",
        translation_key="wifi",
        icon="mdi:wifi",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: _primary_ssid(d.get("wlan", {})),
        attrs_fn=lambda d: _wlan_summary(d.get("wlan", {})),
    ),
)

# --- sensores que vem do coordinator UPnP ---
_GB = UnitOfInformation.GIGABYTES

UPNP_SENSORS: tuple[DecoSensorEntityDescription, ...] = (
    DecoSensorEntityDescription(
        key="wan_total",
        translation_key="wan_total",
        icon="mdi:swap-vertical-bold",
        native_unit_of_measurement=_GB,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.get("gb_total"),
        attrs_fn=lambda d: {
            "gb_sent": d.get("gb_sent"),
            "gb_received": d.get("gb_received"),
            "gb_download": d.get("gb_download"),
            "gb_upload": d.get("gb_upload"),
            "today": d.get("today"),
            "month": d.get("month"),
            "last_update": d.get("last_update"),
        },
    ),
    DecoSensorEntityDescription(
        key="wan_today",
        translation_key="wan_today",
        icon="mdi:calendar-today",
        native_unit_of_measurement=_GB,
        device_class=SensorDeviceClass.DATA_SIZE,
        value_fn=lambda d: d.get("today", {}).get("gb_total"),
        attrs_fn=lambda d: {"today": d.get("today")},
    ),
    DecoSensorEntityDescription(
        key="wan_month",
        translation_key="wan_month",
        icon="mdi:calendar-month",
        native_unit_of_measurement=_GB,
        device_class=SensorDeviceClass.DATA_SIZE,
        value_fn=lambda d: d.get("month", {}).get("gb_total"),
        attrs_fn=lambda d: {"month": d.get("month")},
    ),
    DecoSensorEntityDescription(
        key="wan_download",
        translation_key="wan_download",
        icon="mdi:download",
        native_unit_of_measurement=_GB,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.get("gb_download"),
    ),
    DecoSensorEntityDescription(
        key="wan_upload",
        translation_key="wan_upload",
        icon="mdi:upload",
        native_unit_of_measurement=_GB,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.get("gb_upload"),
    ),
    DecoSensorEntityDescription(
        key="external_ip",
        translation_key="external_ip",
        icon="mdi:ip-network",
        value_fn=lambda d: d.get("external_ip") or None,
        attrs_fn=lambda d: {
            "connection_status": d.get("connection_status"),
            "uptime_seconds": d.get("uptime_seconds"),
            "last_error": d.get("last_error"),
            "last_update": d.get("last_update"),
        },
    ),
    DecoSensorEntityDescription(
        key="wan_history",
        translation_key="wan_history",
        icon="mdi:chart-bar",
        native_unit_of_measurement="dias",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: len(d.get("daily", {})),
        attrs_fn=lambda d: {"daily": d.get("daily", {}), "monthly": d.get("monthly", {})},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Cria os sensores agregados + um sensor de status por no Deco."""
    runtime = entry.runtime_data
    entities: list[SensorEntity] = []
    for desc in DATA_SENSORS:
        entities.append(DecoSensor(runtime.data, entry, desc))
    for desc in UPNP_SENSORS:
        entities.append(DecoSensor(runtime.upnp, entry, desc))
    async_add_entities(entities)

    # um device por no Deco (master/slave), criados dinamicamente
    tracked_nodes: set[str] = set()

    @callback
    def _add_nodes() -> None:
        coord = runtime.data
        if not coord.data:
            return
        new: list[DecoNodeSensor] = []
        for node in coord.data.get("devices", []):
            nid = node.get("device_id")
            if nid and nid not in tracked_nodes:
                tracked_nodes.add(nid)
                new.append(DecoNodeSensor(coord, entry, nid))
        if new:
            async_add_entities(new)

    _add_nodes()
    entry.async_on_unload(runtime.data.async_add_listener(_add_nodes))


class DecoSensor(DecoEntity, SensorEntity):
    """Sensor generico dirigido por uma DecoSensorEntityDescription."""

    entity_description: DecoSensorEntityDescription

    def __init__(
        self,
        coordinator: DecoDataUpdateCoordinator | DecoUpnpCoordinator,
        entry: DecoConfigEntry,
        description: DecoSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    @property
    def native_value(self) -> StateType:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.coordinator.data or self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)


class DecoNodeSensor(CoordinatorEntity[DecoDataUpdateCoordinator], SensorEntity):
    """Status de UM no Deco (master/slave). Cada no vira um device proprio,
    aninhado sob o hub via `via_device_id`."""

    _attr_has_entity_name = True
    _attr_translation_key = "node_status"
    _attr_icon = "mdi:router-wireless"

    def __init__(
        self,
        coordinator: DecoDataUpdateCoordinator,
        entry: DecoConfigEntry,
        node_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._node_id = node_id
        self._attr_unique_id = f"{entry.entry_id}_node_{node_id}"

    def _node(self) -> dict[str, Any] | None:
        for node in (self.coordinator.data or {}).get("devices", []):
            if node.get("device_id") == self._node_id:
                return node
        return None

    @property
    def device_info(self) -> DeviceInfo:
        node = self._node() or {}
        if node.get("role") == "master":
            # funde o no master no proprio device do hub "Deco S7"
            return DeviceInfo(
                identifiers={(DOMAIN, self._entry.entry_id)},
                manufacturer=MANUFACTURER,
                model=MODEL,
                name="Deco S7",
            )
        return DeviceInfo(
            identifiers={(DOMAIN, self._node_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=node_device_name(node) if node else self._node_id,
            sw_version=node.get("software_ver") or None,
            via_device_id=_hub_device_id(self.hass, self._entry),
        )

    @property
    def native_value(self) -> StateType:
        node = self._node()
        return node.get("inet_status") if node else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        node = self._node()
        if not node:
            return None
        return {
            k: node.get(k)
            for k in (
                "role",
                "mac",
                "ip",
                "connection_type",
                "signal_level",
                "parent_device_id",
                "software_ver",
                "hardware_ver",
            )
        }
