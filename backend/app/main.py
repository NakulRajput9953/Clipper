"""FastAPI application entry point for Clipper."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from backend.app.api.routes import has_valid_session
from backend.app.api.routes import router as api_router
from backend.app.config import get_settings
from backend.app.schemas import HealthResponse
from backend.app.sources.youtube import log_startup_status

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Report whether the optional YouTube source has its JS runtime."""
    if settings.host in {"0.0.0.0", "::"} and not settings.app_password:
        raise RuntimeError(
            "HOST is set to a network address but APP_PASSWORD is empty. "
            "Set APP_PASSWORD in .env before allowing other devices to connect."
        )
    log_startup_status()
    from backend.app.pipeline.job_runner import _cleanup_old_downloads

    _cleanup_old_downloads()
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Local AI-powered video clipping and reframing tool",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)


@app.middleware("http")
async def require_password_session(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    """Protect pages and APIs with the signed session cookie when configured."""
    if settings.app_password:
        path = request.url.path
        public = path in {"/health", "/login", "/api/auth/login"}
        if not public and not has_valid_session(request.cookies.get("clipper_session")):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Log in to Clipper to continue."}, status_code=401)
            return RedirectResponse(url="/login", status_code=303)
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse, include_in_schema=False, response_model=None)
async def login_page() -> Response:
    if not settings.app_password:
        return RedirectResponse(url="/", status_code=303)
    return HTMLResponse(
        """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Log in · Clipper</title>
<style>
body { margin: 0; min-height: 100vh; display: grid; place-items: center;
  background: #101112; color: #e5e6e0; font: 15px system-ui, sans-serif; }
.card { width: min(360px, calc(100% - 40px)); padding: 24px; background: #181a1b;
  border: 1px solid #2c2e2e; border-radius: 14px; }
h1 { font-size: 21px; }
label { display: block; margin: 18px 0 7px; }
input { box-sizing: border-box; width: 100%; padding: 12px; background: #121414;
  color: #f0f0ec; border: 1px solid #383b38; border-radius: 8px; font: inherit; }
button { margin-top: 14px; padding: 11px 16px; border: 0; border-radius: 8px;
  background: #d2f071; color: #191b15; font: inherit; cursor: pointer; }
p { min-height: 20px; color: #f0d48d; font-size: 13px; }
</style>
<main class="card">
  <h1>Clipper</h1>
  <form id="login">
    <label for="password">App password</label>
    <input id="password" type="password" autocomplete="current-password" required>
    <button>Log in</button>
    <p id="message" role="alert"></p>
  </form>
</main>
<script>
document.getElementById('login').addEventListener('submit', async (event) => {
  event.preventDefault();
  const password = document.getElementById('password');
  const message = document.getElementById('message');
  const response = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password: password.value }),
  });
  if (response.ok) {
    location.assign('/');
  } else {
    message.textContent = (await response.json()).detail || 'Login failed.';
    password.value = '';
  }
});
</script>
</html>"""
    )


# CORS Middleware to allow requests from the Vite frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Root health check endpoint for quick pinging
@app.get("/health", response_model=HealthResponse, tags=["Health"])
async def root_health() -> HealthResponse:
    """Root health check returning server status."""
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=settings.app_version,
    )


# Mount versioned API routes
app.include_router(api_router, prefix="/api")
# Keep the original health/status URL available for existing local scripts.
app.include_router(api_router, prefix="/api/v1")

# Production startup serves the compiled React app from the same origin/port.
# Development keeps Vite separate and uses its proxy as before.
if os.getenv("CLIPPER_MODE", "production").lower() == "production":
    frontend_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if frontend_dist.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
