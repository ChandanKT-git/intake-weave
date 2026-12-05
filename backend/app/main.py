import json
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import cases, documents, evaluations, failures, policies, review, runs
from app.api.schemas import HealthResponse
from app.core.config import settings
from app.database.service import migrate


@asynccontextmanager
async def lifespan(app):
    migrate()
    yield


class LocalOnlyMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get(b"origin", b"").decode()
            fetch_site = headers.get(b"sec-fetch-site", b"").decode()
            if (origin and origin not in settings.allowed_origins) or fetch_site == "cross-site":
                return await JSONResponse(
                    {"detail": "Only the local application may submit changes."}, status_code=403
                )(scope, receive, send)
        maximum = settings.max_file_bytes * settings.max_packet_files + 1024 * 1024
        length = headers.get(b"content-length", b"0")
        if not length.isdigit() or int(length) > maximum:
            return await JSONResponse(
                {"detail": "The request exceeds the packet size limit."}, status_code=413
            )(scope, receive, send)
        seen = 0

        async def bounded_receive():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > maximum:
                raise ValueError("request_body_limit")
            return message

        async def secure_send(message):
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + [
                    (b"x-content-type-options", b"nosniff"),
                    (b"cache-control", b"no-store"),
                ]
            await send(message)

        try:
            await self.app(scope, bounded_receive, secure_send)
        except ValueError as exc:
            if str(exc) != "request_body_limit":
                raise
            await JSONResponse(
                {"detail": "The request exceeds the packet size limit."}, status_code=413
            )(scope, receive, send)


app = FastAPI(
    title="intake-weave",
    version="0.1.0",
    description="Local synthetic administrative referral review. Not for real patient records, clinical decisions or coverage determinations.",
    lifespan=lifespan,
)
app.add_middleware(LocalOnlyMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])
app.include_router(cases.router, prefix="/api")
app.include_router(documents.router, prefix="/api")
app.include_router(review.router, prefix="/api")
app.include_router(runs.router, prefix="/api")
app.include_router(failures.router, prefix="/api")
app.include_router(policies.router, prefix="/api")
app.include_router(evaluations.router, prefix="/api")


@app.get("/api/health", response_model=HealthResponse)
def health():
    from app.intelligence.providers.assets import availability

    # This sync endpoint runs hash/marker checks in the threadpool, never inference.
    verified = availability()["verified"]
    return HealthResponse(
        status="ok",
        configurations={
            "baseline": "available",
            "improved": (
                "available"
                if verified
                else "unavailable: local OCR and model assets are not provisioned and verified"
            ),
        },
    )


if __name__ == "__main__":
    print(json.dumps(app.openapi(), indent=2))
