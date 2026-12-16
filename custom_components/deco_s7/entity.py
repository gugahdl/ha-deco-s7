"""Base de entidade do Deco S7 (device registry + coordinator)."""
from __future__ import annotations

from homeassistant.const import CONF_HOST
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .const import DOMAIN, MANUFACTURER, MODEL, node_model


class DecoEntity(CoordinatorEntity[DataUpdateCoordinator]):
    """Entidade base ligada ao device do roteador."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DataUpdateCoordinator, entry) -> None:
        super().__init__(coordinator)
        self._entry = entry

    def _master_node(self) -> dict | None:
        # sempre pelo coordinator de dados (o de UPnP nao tem a lista de nos),
        # p/ o modelo do hub nao alternar entre entidades
        runtime = getattr(self._entry, "runtime_data", None)
        data = getattr(getattr(runtime, "data", None), "data", None) or {}
        for node in data.get("devices", []) or []:
            if node.get("role") == "master":
                return node
        return None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            manufacturer=MANUFACTURER,
            model=node_model(self._master_node()),
            name="Deco",
            configuration_url=f"http://{self._entry.data[CONF_HOST]}",
        )
