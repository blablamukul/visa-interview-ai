from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI

from backend.app.config import Settings
from backend.app.planner.provider import (
    GoogleGenAIPlannerModelClient,
    PlannerModelClient,
)

PlannerClientFactory = Callable[[str], PlannerModelClient]


def create_planner_model_client(
    settings: Settings,
    *,
    client_factory: PlannerClientFactory | None = None,
) -> PlannerModelClient | None:
    api_key = settings.google_api_key.strip()
    if not api_key:
        return None
    factory = client_factory or (lambda value: GoogleGenAIPlannerModelClient(api_key=value))
    return factory(api_key)


def install_planner_model_client(
    app: FastAPI,
    settings: Settings,
    *,
    client_factory: PlannerClientFactory | None = None,
) -> PlannerModelClient | None:
    existing = getattr(app.state, "planner_model_client", None)
    if callable(getattr(existing, "generate_structured", None)):
        return existing
    client = create_planner_model_client(settings, client_factory=client_factory)
    if client is not None:
        app.state.planner_model_client = client
    return client


__all__ = [
    "PlannerClientFactory",
    "create_planner_model_client",
    "install_planner_model_client",
]
