"""Logs never hold passwords, tokens, codes or emails (ARCHITECTURE §13)."""

import json

import pytest

from tests.conftest import Api
from tests.helpers import PASSWORD, bearer, login, sign_up

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"


async def test_auth_flow_leaves_no_secrets_in_logs(api: Api, capsys: pytest.CaptureFixture[str]) -> None:
    signed_up = await sign_up(api, EMAIL)
    code = api.outbox.last_code(EMAIL)
    tokens = (await login(api.client, EMAIL)).json()["tokens"]
    refreshed = (
        await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    ).json()
    await api.client.get("/api/v1/me", headers=bearer(refreshed))

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    text = json.dumps(lines)

    secrets = [PASSWORD, EMAIL, code, *tokens.values(), *refreshed.values(), *signed_up["tokens"].values()]
    for secret in secrets:
        if isinstance(secret, str) and len(secret) > 5:
            assert secret not in text
    access = [line for line in lines if line["event"] == "request"]
    assert {line["route"] for line in access} >= {"/api/v1/auth/login", "/api/v1/me"}
    me_line = next(line for line in access if line["route"] == "/api/v1/me")
    assert me_line["user"]
    assert me_line["user"] != signed_up["user"]["id"]
