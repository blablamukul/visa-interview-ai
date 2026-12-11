from __future__ import annotations

from collections.abc import Iterable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend.app.resources import check_readiness


def install_health_routes(
    app: FastAPI,
    *,
    service_name: str,
    load_balancer_paths: Iterable[str] = (),
) -> None:
    async def liveness() -> dict[str, str]:
        return {"status": "ok", "service": service_name}

    async def readiness(request: Request) -> JSONResponse:
        resources = request.app.state.resources
        checks = await check_readiness(
            resources,
            timeout_seconds=request.app.state.settings.dependency_timeout_seconds,
        )
        ready = all(check.ok for check in checks.values())
        return JSONResponse(
            status_code=200 if ready else 503,
            content={
                "status": "ready" if ready else "not_ready",
                "service": service_name,
                "checks": {name: check.as_payload() for name, check in checks.items()},
            },
        )

    app.add_api_route("/healthz", liveness, methods=["GET"], name=f"{service_name}_live")
    app.add_api_route("/readyz", readiness, methods=["GET"], name=f"{service_name}_ready")
    for index, path in enumerate(load_balancer_paths):
        app.add_api_route(
            path,
            readiness,
            methods=["GET"],
            name=f"{service_name}_lb_ready_{index}",
        )
