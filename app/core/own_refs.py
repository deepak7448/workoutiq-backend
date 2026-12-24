"""How the apps name a person's own food or exercise wherever a catalogue id goes: `custom:<client_uuid>`
(API.md §7a). Catalogue ids are snake_case keys, so the two can never be mixed up."""

import uuid

OWN_PREFIX = "custom:"
# Lowercase with hyphens, as str(uuid) writes it, so the phone can compare ids as text.
UUID_PATTERN = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def own_ref(client_uuid: uuid.UUID) -> str:
    return f"{OWN_PREFIX}{client_uuid}"


def own_uuid(ref: str) -> uuid.UUID | None:
    """The client_uuid of `custom:<uuid>`; None for a catalogue key. The schemas have checked the form."""
    if not ref.startswith(OWN_PREFIX):
        return None
    return uuid.UUID(ref.removeprefix(OWN_PREFIX))
