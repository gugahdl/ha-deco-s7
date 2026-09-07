"""Base de entidade do Deco S7 (device registry + coordinator)."""
from __future__ import annotations

from homeassistant.const import CONF_HOST
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .const import DOMAIN, MANUFACTURER, MODEL


class DecoEntity(CoordinatorEntity[DataUpdateCoordinator]):
    """Entidade base ligada ao device do roteador."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DataUpdateCoordinator, entry) -> None:
        super().__init__(coordinator)
        self._entry = entry

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name="Deco S7",
            configuration_url=f"http://{self._entry.data[CONF_HOST]}",
        )
