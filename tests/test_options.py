"""Option « Afficher aussi les jours bleus » (0.3.2) : flux d'options et calendrier."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.calendrier_tempo.calendar import EVENT_COLORS
from custom_components.calendrier_tempo.const import (
    API_BASE_URL,
    CONF_JOURS_BLEUS,
    DOMAIN,
    NAME,
)

from .conftest import REMAINING, TOMORROW, prediction

PARIS = ZoneInfo("Europe/Paris")
ENTITY_ID = "calendar.calendrier_tempo"

# Événements de 0.3.1 sur l'horizon de la fixture (jours bleus exclus).
EVENTS_0_3_1 = [
    ("2026-12-07", "Jour blanc (officiel)"),
    ("2026-12-09", "Jour blanc ou rouge ? (30 %)"),
    ("2026-12-10", "Jour rouge ou blanc ? (50 %)"),
    ("2026-12-11", "Jour rouge ou blanc ? (50 %)"),
    ("2026-12-12", "Jour blanc ou rouge ? (30 %)"),
    ("2026-12-15", "Jour rouge ou blanc ? (41 %)"),
]
BLUE_FORECAST = "Jour bleu prévu (probabilité 90 %)"


async def _setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    options: dict[str, Any] | None = None,
    lang: str = "fr",
) -> MockConfigEntry:
    await hass.config.async_set_time_zone("Europe/Paris")
    hass.config.language = lang
    freezer.move_to(datetime(2026, 12, 7, 9, 0, tzinfo=PARIS))
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DOMAIN, title=NAME, options=options or {}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _events(hass: HomeAssistant) -> list[tuple[str, str]]:
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "start_date_time": datetime(2026, 12, 1, tzinfo=PARIS),
            "end_date_time": datetime(2027, 1, 1, tzinfo=PARIS),
        },
        target={"entity_id": ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    return [(e["start"], e["summary"]) for e in response[ENTITY_ID]["events"]]


def _mock_blue_today(aioclient_mock: Any) -> None:
    aioclient_mock.get(
        f"{API_BASE_URL}/today",
        json={"status": "ok", "date": "2026-12-07", "couleur": "BLEU", "code": 1},
    )
    aioclient_mock.get(f"{API_BASE_URL}/tomorrow", json=TOMORROW)
    aioclient_mock.get(f"{API_BASE_URL}/remaining", json=REMAINING)
    aioclient_mock.get(
        f"{API_BASE_URL}/predictions",
        json={"predictions": [prediction("2026-12-10", "ROUGE")]},
    )


def test_default_event_colors_unchanged() -> None:
    """Option absente : blanc et rouge seulement, comme en 0.3.1."""
    assert EVENT_COLORS == ("blanc", "rouge")


async def test_option_absent_or_off_identical_to_0_3_1(
    hass: HomeAssistant, mock_api: Any, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, freezer, {CONF_JOURS_BLEUS: False})
    assert await _events(hass) == EVENTS_0_3_1


async def test_option_off_blue_day_state_off(
    hass: HomeAssistant, aioclient_mock: Any, freezer: FrozenDateTimeFactory
) -> None:
    _mock_blue_today(aioclient_mock)
    await _setup(hass, freezer)
    state = hass.states.get(ENTITY_ID)
    assert state.state == "off"
    assert state.attributes["message"] == "Jour rouge ou blanc ? (50 %)"


async def test_option_on_blue_events(
    hass: HomeAssistant, mock_api: Any, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, freezer, {CONF_JOURS_BLEUS: True})
    events = await _events(hass)
    # Tous les jours de l'horizon (J0 à J+15) ont un événement.
    assert [start for start, _ in events] == [f"2026-12-{d:02d}" for d in range(7, 23)]
    by_day = dict(events)
    for start, summary in EVENTS_0_3_1:
        assert by_day[start] == summary
    # J+1 bleu publié par EDF : officiel ; jours bleus prévus : même texte que les autres.
    assert by_day["2026-12-08"] == "Jour bleu (officiel)"
    for day in ("13", "14", *map(str, range(16, 23))):
        assert by_day[f"2026-12-{day}"] == BLUE_FORECAST

    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "start_date_time": datetime(2026, 12, 13, tzinfo=PARIS),
            "end_date_time": datetime(2026, 12, 14, tzinfo=PARIS),
        },
        target={"entity_id": ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert response[ENTITY_ID]["events"][0]["description"].splitlines() == [
        "Prévision calendrier-tempo.fr à J+6 : tendance indicative (6 à 15 jours).",
        "Probabilités : bleu 90 %, blanc 8 %, rouge 2 %.",
        "Température moyenne prévue : 1,1 °C.",
        "Seule la couleur publiée par EDF fait foi.",
    ]


async def test_option_on_blue_day_state_on(
    hass: HomeAssistant, aioclient_mock: Any, freezer: FrozenDateTimeFactory
) -> None:
    _mock_blue_today(aioclient_mock)
    await _setup(hass, freezer, {CONF_JOURS_BLEUS: True})
    state = hass.states.get(ENTITY_ID)
    assert state.state == "on"
    assert state.attributes["message"] == "Jour bleu (officiel)"


async def test_option_on_english(
    hass: HomeAssistant, mock_api: Any, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, freezer, {CONF_JOURS_BLEUS: True}, lang="en")
    by_day = dict(await _events(hass))
    assert by_day["2026-12-08"] == "Blue day (official)"
    assert by_day["2026-12-13"] == "Blue day forecast (90% probability)"


async def test_options_flow_shows_saves_and_reloads(
    hass: HomeAssistant, mock_api: Any, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _setup(hass, freezer)
    assert await _events(hass) == EVENTS_0_3_1

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    keys = {str(key): key for key in result["data_schema"].schema}
    assert list(keys) == [CONF_JOURS_BLEUS]
    assert keys[CONF_JOURS_BLEUS].default() is False

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_JOURS_BLEUS: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {CONF_JOURS_BLEUS: True}
    # Entrée rechargée : le calendrier montre les jours bleus sans redémarrage.
    assert entry.state is ConfigEntryState.LOADED
    assert ("2026-12-08", "Jour bleu (officiel)") in await _events(hass)

    # La case reflète la valeur enregistrée, et la décocher revient à 0.3.1.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    keys = {str(key): key for key in result["data_schema"].schema}
    assert keys[CONF_JOURS_BLEUS].default() is True
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_JOURS_BLEUS: False}
    )
    await hass.async_block_till_done()
    assert entry.options == {CONF_JOURS_BLEUS: False}
    assert await _events(hass) == EVENTS_0_3_1
