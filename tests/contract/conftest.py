from typing import Any

import pytest

from app.core.config import Settings
from app.main import create_app


@pytest.fixture(scope="module")
def openapi(settings: Settings) -> dict[str, Any]:
    return create_app(settings).openapi()
