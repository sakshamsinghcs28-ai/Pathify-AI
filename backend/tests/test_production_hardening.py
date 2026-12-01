"""Unit and integration test verifying production hardening:
1. Rejection of hardcoded or missing JWT secrets in production mode.
2. Secure CORS configuration without wildcard credentials.
3. Prevention of internal exception details from leaking to users in 500/503 responses.
"""

import asyncio
import os
import sys
import json
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import httpx
from httpx import ASGITransport
from starlette.requests import Request
from backend.app.config import AppSettings, app_settings
from backend.app.main import app, global_unhandled_exception_handler


def assert_raises(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except Exception:
        return
    raise AssertionError(f"Expected exception was not raised by {fn}")


def test_jwt_production_validation():
    # 1. In production, missing or insecure key must be rejected
    os.environ["ENVIRONMENT"] = "production"
    try:
        # Insecure default string
        assert_raises(AppSettings, jwt_secret_key="pathify-ai-secret-key-prod-2026-supersecure")

        # Empty string
        assert_raises(AppSettings, jwt_secret_key="")

        # Short key (< 32 chars)
        assert_raises(AppSettings, jwt_secret_key="short-secret-key")

        # Valid high-entropy key
        valid_settings = AppSettings(jwt_secret_key="a" * 64)
        assert valid_settings.jwt_secret_key == "a" * 64
        print("  ✓ Production mode strictly rejects insecure or missing JWT secret keys.", flush=True)
    finally:
        os.environ["ENVIRONMENT"] = "development"

    # 2. In development, dynamic ephemeral secret generated if missing
    dev_settings = AppSettings(jwt_secret_key="")
    assert len(dev_settings.jwt_secret_key) >= 32
    print("  ✓ Development mode generates a secure dynamic key when omitted.", flush=True)


def test_cors_configuration():
    # 1. Comma-separated CORS string parsed properly
    s1 = AppSettings(cors_origins="https://pathify.ai, https://example.com, *")
    # Wildcard '*' must be stripped
    assert "*" not in s1.cors_origins
    assert "https://pathify.ai" in s1.cors_origins
    assert "https://example.com" in s1.cors_origins
    print("  ✓ Wildcard '*' stripped from CORS origins when credentials are enabled.", flush=True)

    # 2. Active app_settings has secure origins and regex
    assert "*" not in app_settings.cors_origins
    assert "http://localhost:5000" in app_settings.cors_origins
    assert "https://pathify-ai-frontend.vercel.app" in app_settings.cors_origins
    assert app_settings.cors_origin_regex is not None
    print("  ✓ AppSettings CORS origins are verified safe for production (including Vercel).", flush=True)

    # 3. Preflight OPTIONS request with Vercel origin
    from starlette.middleware.cors import CORSMiddleware
    from starlette.responses import PlainTextResponse

    async def dummy_app(scope, receive, send):
        response = PlainTextResponse("OK")
        await response(scope, receive, send)

    cors = CORSMiddleware(
        app=dummy_app,
        allow_origins=app_settings.cors_origins,
        allow_origin_regex=app_settings.cors_origin_regex,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
        allow_headers=["Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With"],
    )

    scope = {
        "type": "http",
        "method": "OPTIONS",
        "path": "/api/health",
        "headers": [
            (b"origin", b"https://pathify-ai-frontend.vercel.app"),
            (b"access-control-request-method", b"POST"),
            (b"access-control-request-headers", b"authorization,content-type"),
        ],
    }

    messages = []
    async def send(message):
        messages.append(message)

    async def receive():
        return {"type": "http.request"}

    coro = cors(scope, receive, send)
    try:
        coro.send(None)
    except StopIteration:
        pass

    start_msg = next((m for m in messages if m["type"] == "http.response.start"), None)
    assert start_msg is not None, "Preflight response was not generated"
    assert start_msg["status"] == 200, f"Expected 200 for preflight, got {start_msg['status']}"

    headers = {k.decode().lower(): v.decode() for k, v in start_msg["headers"]}
    assert headers.get("access-control-allow-origin") == "https://pathify-ai-frontend.vercel.app"
    assert headers.get("access-control-allow-credentials") == "true"
    assert "POST" in headers.get("access-control-allow-methods", "")
    print("  ✓ OPTIONS preflight request for Vercel origin returns 200 OK with credentials.", flush=True)


def test_exception_masking_in_production():
    original_debug = app_settings.debug
    try:
        scope = {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "server": ("127.0.0.1", 5000),
            "path": "/api/test-failure",
            "headers": [],
        }
        req = Request(scope)
        sensitive_exc = RuntimeError("Database connection password=SuperSecret123 host=internal-pg-srv failed")

        # 1. When debug is False (production default)
        app_settings.debug = False
        coro = global_unhandled_exception_handler(req, sensitive_exc)
        try:
            coro.send(None)
        except StopIteration as e:
            res = e.value

        assert res.status_code == 500
        data = json.loads(res.body.decode("utf-8"))
        assert data["success"] is False
        assert "SuperSecret123" not in data["detail"]
        assert "internal-pg-srv" not in data["detail"]
        assert data["detail"] == "An internal server error occurred. Please try again later."
        print("  ✓ Global unhandled exception handler masks internal details when debug=False.", flush=True)

        # 2. When debug is True (development)
        app_settings.debug = True
        coro_dev = global_unhandled_exception_handler(req, sensitive_exc)
        try:
            coro_dev.send(None)
        except StopIteration as e:
            res_dev = e.value

        data_dev = json.loads(res_dev.body.decode("utf-8"))
        assert "SuperSecret123" in data_dev["detail"]
        print("  ✓ Global unhandled exception handler retains detail when debug=True for local troubleshooting.", flush=True)

        # 3. Unhandled 500 responses include CORS headers for allowed Vercel origin, and omit for disallowed
        app_settings.debug = False
        allowed_req = Request({
            "type": "http",
            "method": "POST",
            "scheme": "https",
            "server": ("pathify-ai.onrender.com", 443),
            "path": "/api/resume/correct/123",
            "headers": [(b"origin", b"https://pathify-ai-frontend.vercel.app")],
        })
        coro_cors = global_unhandled_exception_handler(allowed_req, sensitive_exc)
        try:
            coro_cors.send(None)
        except StopIteration as e:
            res_cors = e.value

        assert res_cors.status_code == 500
        assert res_cors.headers.get("access-control-allow-origin") == "https://pathify-ai-frontend.vercel.app"
        assert res_cors.headers.get("access-control-allow-credentials") == "true"

        disallowed_req = Request({
            "type": "http",
            "method": "POST",
            "scheme": "https",
            "server": ("pathify-ai.onrender.com", 443),
            "path": "/api/resume/correct/123",
            "headers": [(b"origin", b"https://malicious-site.example.com")],
        })
        coro_blocked = global_unhandled_exception_handler(disallowed_req, sensitive_exc)
        try:
            coro_blocked.send(None)
        except StopIteration as e:
            res_blocked = e.value

        assert res_blocked.status_code == 500
        assert "access-control-allow-origin" not in res_blocked.headers
        print("  ✓ Unhandled 500 responses include CORS headers only for allowed origins.", flush=True)
    finally:
        app_settings.debug = original_debug


async def test_asgi_500_cors_headers():
    """Verify full ASGI app stack attaches CORS headers on unhandled 500 exceptions."""
    from fastapi.routing import APIRoute

    route_path = "/api/__test_unhandled_500__"

    async def boom():
        raise RuntimeError("Simulated unhandled backend failure")

    test_route = APIRoute(route_path, boom, methods=["POST"])
    app.router.routes.insert(0, test_route)
    try:
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                route_path,
                headers={"Origin": "https://pathify-ai-frontend.vercel.app"},
            )
            assert res.status_code == 500, f"Expected 500, got {res.status_code}"
            assert res.headers.get("access-control-allow-origin") == "https://pathify-ai-frontend.vercel.app"
            assert res.headers.get("access-control-allow-credentials") == "true"
            assert res.json().get("success") is False

            res_evil = await client.post(
                route_path,
                headers={"Origin": "https://evil.example.com"},
            )
            assert res_evil.status_code == 500
            assert "access-control-allow-origin" not in res_evil.headers
        print("  ✓ Full ASGI middleware stack emits CORS headers on 500 responses for Vercel origin.", flush=True)
    finally:
        app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != route_path]


if __name__ == "__main__":
    print("\n--- Running Production Hardening Tests ---", flush=True)
    test_jwt_production_validation()
    test_cors_configuration()
    test_exception_masking_in_production()
    asyncio.run(test_asgi_500_cors_headers())
    print("\nALL PRODUCTION HARDENING TESTS PASSED!\n", flush=True)
