"""API-24: the sidecar fails closed without a key, compares keys in constant time, limits body size."""

import hmac

import pytest
from fastapi.testclient import TestClient

PAYLOAD = {"Text": "hello", "From": "en", "To": "am"}


@pytest.fixture()
def client():
    from app import app as fastapi_app

    return TestClient(fastapi_app)


@pytest.fixture()
def production_mode(monkeypatch):
    """The real (model-loading) configuration: the test-only escape hatch off, no dev flag."""
    import app as app_module

    monkeypatch.setattr(app_module, "DISABLE_MODEL_LOAD", False)
    monkeypatch.setattr(app_module, "ALLOW_UNAUTHENTICATED", False)
    monkeypatch.setattr(app_module, "API_KEY", "")
    return app_module


class TestFailClosedWithoutKey:
    def test_translate_is_refused_when_no_key_is_configured(self, client, production_mode):
        resp = client.post("/api/translate", json=PAYLOAD)
        assert resp.status_code == 503
        assert "not configured" in resp.json()["detail"]

    def test_batch_and_languages_are_refused_too(self, client, production_mode):
        assert client.post("/api/translate/batch", json=[PAYLOAD]).status_code == 503
        assert client.get("/languages").status_code == 503

    def test_health_stays_public(self, client, production_mode):
        assert client.get("/health").status_code == 200

    def test_explicit_dev_flag_allows_unauthenticated(self, client, production_mode, monkeypatch):
        monkeypatch.setattr(production_mode, "ALLOW_UNAUTHENTICATED", True)
        assert client.get("/languages").status_code == 200

    def test_a_configured_key_is_enforced_even_with_the_dev_flag(self, client, production_mode, monkeypatch):
        monkeypatch.setattr(production_mode, "ALLOW_UNAUTHENTICATED", True)
        monkeypatch.setattr(production_mode, "API_KEY", "secret123")
        assert client.get("/languages").status_code == 401
        assert client.get("/languages", headers={"x-api-key": "secret123"}).status_code == 200


class TestConstantTimeComparison:
    def test_uses_hmac_compare_digest(self, client, production_mode, monkeypatch):
        monkeypatch.setattr(production_mode, "API_KEY", "secret123")
        calls = []
        real = hmac.compare_digest

        def spy(a, b):
            calls.append((a, b))
            return real(a, b)

        monkeypatch.setattr(production_mode.hmac, "compare_digest", spy)
        assert client.get("/languages", headers={"x-api-key": "wrong"}).status_code == 401
        assert calls == [(b"wrong", b"secret123")]

    def test_missing_and_non_ascii_keys_are_rejected_not_crashed(self, client, production_mode, monkeypatch):
        monkeypatch.setattr(production_mode, "API_KEY", "secret123")
        assert client.get("/languages").status_code == 401
        assert client.get("/languages", headers={"x-api-key": "päss".encode("latin-1")}).status_code == 401


class TestRequestSizeLimit:
    def test_declared_oversize_body_is_rejected_before_parsing(self, client, monkeypatch):
        import app as app_module

        # The middleware captured the limit at startup; rebuild a client around a smaller one.
        from fastapi import FastAPI

        small = FastAPI()
        small.add_middleware(app_module._BodyLimitMiddleware, max_bytes=64)

        @small.post("/echo")
        async def echo(payload: dict):
            return payload

        small_client = TestClient(small)
        assert small_client.post("/echo", json={"a": "x"}).status_code == 200
        resp = small_client.post("/echo", json={"a": "x" * 500})
        assert resp.status_code == 413
        assert "exceeds" in resp.json()["detail"]

    def test_chunked_oversize_body_is_rejected(self):
        import app as app_module
        from fastapi import FastAPI

        small = FastAPI()
        small.add_middleware(app_module._BodyLimitMiddleware, max_bytes=64)

        @small.post("/echo")
        async def echo(payload: dict):
            return payload

        def chunks():
            yield b'{"a": "'
            yield b"x" * 200
            yield b'"}'

        resp = TestClient(small).post("/echo", content=chunks(), headers={"content-type": "application/json"})
        assert resp.status_code == 413

    def test_default_limit_covers_a_full_batch(self):
        import app as app_module

        worst_case = app_module.MAX_BATCH_ITEMS * app_module.MAX_INPUT_CHARS * 3
        assert app_module.MAX_REQUEST_BYTES >= worst_case
