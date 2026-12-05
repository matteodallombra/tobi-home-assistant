"""Connect Music Assistant to a paired Tobi library."""

from dataclasses import replace
from typing import TYPE_CHECKING

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from music_assistant.models.setup_flow import SetupFlowError

from . import CONF_HOME_ASSISTANT_URL, CONF_PAIRING_CODE

if TYPE_CHECKING:
    from music_assistant.models.setup_flow import SetupSession

ENTRIES = (
    ConfigEntry(key=CONF_HOME_ASSISTANT_URL, type=ConfigEntryType.STRING, required=True),
    ConfigEntry(key=CONF_PAIRING_CODE, type=ConfigEntryType.SECURE_STRING, required=True),
)


async def run_setup(session: SetupSession) -> None:
    """Collect the Home Assistant address and check the scoped connection."""
    data = dict(session.context.setup_data)
    errors = None
    while True:
        entries = [
            replace(entry, value=data.get(entry.key)) if entry.type != ConfigEntryType.SECURE_STRING
            else entry
            for entry in ENTRIES
        ]
        data.update(await session.form(entries, step_id="user", errors=errors, last_step=True))
        try:
            await session.finish(data)
            return
        except SetupFlowError as error:
            errors = {"base": error.translation_key or str(error)}
