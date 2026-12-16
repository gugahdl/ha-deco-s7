"""Botoes do Deco S7: reboot (todos / por no) e reset do contador de WAN."""
from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DecoConfigEntry
from .const import DOMAIN, MANUFACTURER, MODEL, node_device_name
from .coordinator import DecoDataUpdateCoordinator
from .deco_api import DecoAuthError
from .entity import DecoEntity


def _hub_device_id(hass: HomeAssistant, entry: DecoConfigEntry) -> str | None:
    """Id (no registro) do device hub, p/ aninhar os nos via `via_device_id`.
    O hub e criado em __init__.async_setup_entry antes das plataformas, entao
    normalmente ja existe aqui."""
    hub = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    return hub.id if hub else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Cria os botoes do hub + um botao de reboot por no (dinamico)."""
    runtime = entry.runtime_data
    async_add_entities(
        [
            DecoRebootAllButton(runtime.data, entry),
            DecoWanResetButton(runtime.upnp, entry),
            DecoSyslogButton(runtime.data, entry),
        ]
    )

    tracked: set[str] = set()

    @callback
    def _add_node_buttons() -> None:
        coord = runtime.data
        if not coord.data:
            return
        new: list[DecoNodeRebootButton] = []
        for node in coord.data.get("devices", []):
            nid = node.get("device_id")
            if not nid or nid in tracked:
                continue
            tracked.add(nid)
            # o master usa o botao "Reiniciar todos" do hub (nao duplicar)
            if node.get("role") == "master":
                continue
            new.append(DecoNodeRebootButton(coord, entry, nid))
        if new:
            async_add_entities(new)

    _add_node_buttons()
    entry.async_on_unload(runtime.data.async_add_listener(_add_node_buttons))


class DecoRebootAllButton(DecoEntity, ButtonEntity):
    """Reinicia TODOS os nos Deco (derruba a internet por 1-2 min)."""

    _attr_translation_key = "reboot_all"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, entry: DecoConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_reboot"

    async def async_press(self) -> None:
        macs = [
            d.get("mac_raw") or d["mac"]
            for d in (self.coordinator.data or {}).get("devices", [])
        ]
        if not macs:
            raise HomeAssistantError("Nenhum no Deco conhecido ainda")
        session = self._entry.runtime_data.session
        try:
            await self.hass.async_add_executor_job(session.reboot, macs)
        except DecoAuthError as exc:
            raise HomeAssistantError(f"Reboot falhou: {exc}") from exc


class DecoNodeRebootButton(CoordinatorEntity[DecoDataUpdateCoordinator], ButtonEntity):
    """Reinicia UM no Deco especifico (reboot do master = casa inteira sem net)."""

    _attr_has_entity_name = True
    _attr_translation_key = "reboot"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: DecoDataUpdateCoordinator,
        entry: DecoConfigEntry,
        node_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._node_id = node_id
        self._attr_unique_id = f"{entry.entry_id}_node_{node_id}_reboot"

    def _node(self) -> dict[str, Any] | None:
        for node in (self.coordinator.data or {}).get("devices", []):
            if node.get("device_id") == self._node_id:
                return node
        return None

    @property
    def device_info(self) -> DeviceInfo:
        node = self._node() or {}
        return DeviceInfo(
            identifiers={(DOMAIN, self._node_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=node_device_name(node) if node else self._node_id,
            sw_version=node.get("software_ver") or None,
            via_device_id=_hub_device_id(self.hass, self._entry),
        )

    async def async_press(self) -> None:
        node = self._node()
        mac = (node.get("mac_raw") or node.get("mac")) if node else None
        if not mac:
            raise HomeAssistantError("No nao encontrado (ainda sem dados)")
        session = self._entry.runtime_data.session
        try:
            await self.hass.async_add_executor_job(session.reboot, [mac])
        except DecoAuthError as exc:
            raise HomeAssistantError(f"Reboot falhou: {exc}") from exc


class DecoSyslogButton(DecoEntity, ButtonEntity):
    """Baixa o syslog do master + slaves (salva em /config e notifica)."""

    _attr_translation_key = "fetch_syslog"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:file-document-outline"

    def __init__(self, coordinator, entry: DecoConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_fetch_syslog"

    async def async_press(self) -> None:
        await self.hass.services.async_call(DOMAIN, "fetch_syslog", blocking=True)


class DecoWanResetButton(DecoEntity, ButtonEntity):
    """Zera o acumulado local de WAN (nao toca no roteador)."""

    _attr_translation_key = "wan_reset"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:backup-restore"
    # desabilitado por padrao: acao destrutiva do acumulado, evita clique acidental
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, entry: DecoConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_wan_reset"

    async def async_press(self) -> None:
        await self.coordinator.async_reset()
