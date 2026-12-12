from typing import Any

import pytest

from app.core.config import Settings
from app.main import create_app
from tests.admin.conftest import edited_catalog  # noqa: F401 (a fixture the admin contract tests use)
from tests.integration.test_coach import premium  # noqa: F401 (a fixture the coach contract tests use)


@pytest.fixture(scope="module")
def openapi(settings: Settings) -> dict[str, Any]:
    return create_app(settings).openapi()
