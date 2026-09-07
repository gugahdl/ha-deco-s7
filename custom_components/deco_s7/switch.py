"""Switch p/ pausar/retomar a atualizacao (polling) do Deco S7.

ON  = polling ativo (normal).
OFF = pausado -> a integracao NAO acessa o roteador, liberando a sessao unica
      do Deco para o app oficial (que briga pela mesma sessao). Retomar volta
      a atualizar na hora.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DecoConfigEntry
from .entity import DecoEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([DecoPollingSwitch(entry.runtime_data.data, entry)])


class DecoPollingSwitch(DecoEntity, SwitchEntity):
    """Liga/desliga o polling do coordinator de dados (sessao vxWorks)."""

    _attr_translation_key = "polling"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, entry: DecoConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_polling"

    @property
    def icon(self) -> str:
        return "mdi:sync" if not self.coordinator.paused else "mdi:sync-off"

    @property
    def is_on(self) -> bool:
        # ON = ativo (nao pausado)
        return not self.coordinator.paused

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.paused = False
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.paused = True
        self.async_write_ha_state()
