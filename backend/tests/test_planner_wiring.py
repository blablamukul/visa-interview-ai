from __future__ import annotations

from fastapi import FastAPI

from backend.app.config import Settings
from backend.app.planner.wiring import (
    create_planner_model_client,
    install_planner_model_client,
)


class FakeModelClient:
    async def generate_structured(self, **kwargs):
        return kwargs


def test_planner_model_client_factory_is_secret_safe_and_reuses_app_state() -> None:
    observed_keys: list[str] = []

    def factory(api_key: str) -> FakeModelClient:
        observed_keys.append(api_key)
        return FakeModelClient()

    missing = create_planner_model_client(
        Settings(google_api_key=""),
        client_factory=factory,
    )
    app = FastAPI()
    installed = install_planner_model_client(
        app,
        Settings(google_api_key="secret-test-key"),
        client_factory=factory,
    )
    reused = install_planner_model_client(
        app,
        Settings(google_api_key="different-key"),
        client_factory=factory,
    )

    assert missing is None
    assert installed is reused
    assert app.state.planner_model_client is installed
    assert observed_keys == ["secret-test-key"]
