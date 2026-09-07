"""Config flow do Deco S7 (setup + opcoes pela UI)."""
from __future__ import annotations

import logging
import time
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_POLL_INTERVAL,
    CONF_SPEED_INTERVAL,
    CONF_TRACKED_CLIENTS,
    CONF_TZ_OFFSET_MIN,
    CONF_UPNP_INTERVAL,
    DEFAULT_HOST,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_SPEED_INTERVAL,
    DEFAULT_TZ_OFFSET_MIN,
    DEFAULT_UPNP_INTERVAL,
    DOMAIN,
    MIN_POLL_INTERVAL,
    MIN_UPNP_INTERVAL,
    SPEED_INTERVAL_CHOICES,
)
from .deco_api import DecoAuthError, DecoSession

_LOGGER = logging.getLogger(__name__)


def _validate(host: str, password: str) -> str | None:
    """Roda no executor: loga e devolve um id estavel (mac do no master) ou None.

    O 1o handshake do router as vezes e rejeitado transitoriamente (a 2a tentativa
    entra na hora, sem esperar o bloqueio de 30s da senha errada) -> 1 retry.
    """
    session = DecoSession(host, password)
    for attempt in range(2):
        try:
            session.login()  # levanta DecoAuthError se a senha for rejeitada
            break
        except DecoAuthError:
            if attempt == 0:
                time.sleep(2)
                continue
            raise
    try:
        devices = session.get_device_list()
        for d in devices:
            if d.get("role") == "master" and d.get("mac"):
                return d["mac"]
        if devices and devices[0].get("mac"):
            return devices[0]["mac"]
    except Exception:  # noqa: BLE001 - id estavel e opcional
        pass
    finally:
        session.logout()
    return None


class DecoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Fluxo de configuracao inicial."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST]
            password = user_input[CONF_PASSWORD]
            try:
                unique = await self.hass.async_add_executor_job(
                    _validate, host, password
                )
            except DecoAuthError:
                errors["base"] = "invalid_auth"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Falha ao conectar no Deco S7")
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(unique or host)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Deco S7 ({host})", data=user_input
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
                vol.Required(CONF_PASSWORD): str,
            }
        )
        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return DecoOptionsFlow()


class DecoOptionsFlow(OptionsFlow):
    """Opcoes: trocar senha + intervalos de poll e offset de fuso."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self.config_entry
        if user_input is not None:
            new_pw = (user_input.get(CONF_PASSWORD) or "").strip()
            if new_pw and new_pw != entry.data.get(CONF_PASSWORD):
                # valida a nova senha antes de gravar
                try:
                    await self.hass.async_add_executor_job(
                        _validate, entry.data[CONF_HOST], new_pw
                    )
                except DecoAuthError:
                    errors["base"] = "invalid_auth"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Falha ao validar nova senha do Deco S7")
                    errors["base"] = "cannot_connect"
                else:
                    self.hass.config_entries.async_update_entry(
                        entry, data={**entry.data, CONF_PASSWORD: new_pw}
                    )
            if not errors:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_TRACKED_CLIENTS: user_input.get(CONF_TRACKED_CLIENTS, []),
                        # o SelectSelector devolve string -> volta pra int
                        CONF_SPEED_INTERVAL: int(user_input[CONF_SPEED_INTERVAL]),
                        CONF_POLL_INTERVAL: user_input[CONF_POLL_INTERVAL],
                        CONF_UPNP_INTERVAL: user_input[CONF_UPNP_INTERVAL],
                        CONF_TZ_OFFSET_MIN: user_input[CONF_TZ_OFFSET_MIN],
                    },
                )

        opts = entry.options
        # lista de clientes conhecidos (por nome) p/ o usuario marcar quais rastrear
        clients = (entry.runtime_data.data.data or {}).get("clients", [])
        current = list(opts.get(CONF_TRACKED_CLIENTS, []))
        labels: dict[str, str] = {}
        for c in clients:
            mac = c.get("mac")
            if mac:
                labels[mac] = c.get("name") or mac
        for mac in current:
            labels.setdefault(mac, mac)
        client_options = [
            SelectOptionDict(value=mac, label=f"{labels[mac]} ({mac})")
            for mac in sorted(labels, key=lambda m: labels[m].lower())
        ]

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_TRACKED_CLIENTS, default=current
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=client_options,
                        multiple=True,
                        mode=SelectSelectorMode.DROPDOWN,
                        custom_value=False,
                    )
                ),
                vol.Optional(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_SPEED_INTERVAL,
                    default=str(opts.get(CONF_SPEED_INTERVAL, DEFAULT_SPEED_INTERVAL)),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=str(v), label=f"{v}s")
                            for v in SPEED_INTERVAL_CHOICES
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                        custom_value=False,
                    )
                ),
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=opts.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_POLL_INTERVAL)),
                vol.Optional(
                    CONF_UPNP_INTERVAL,
                    default=opts.get(CONF_UPNP_INTERVAL, DEFAULT_UPNP_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_UPNP_INTERVAL)),
                vol.Optional(
                    CONF_TZ_OFFSET_MIN,
                    default=opts.get(CONF_TZ_OFFSET_MIN, DEFAULT_TZ_OFFSET_MIN),
                ): vol.All(vol.Coerce(int), vol.Range(min=-720, max=840)),
            }
        )
        return self.async_show_form(
            step_id="init", data_schema=schema, errors=errors
        )
