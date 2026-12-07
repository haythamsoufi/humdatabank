"""AI-22: document/chunk ids are interpolated into request paths and redirects must not be followed."""

from unittest.mock import MagicMock, patch

import pytest

import databank_client
from databank_client import DatabankAPIError, get_chunk_context, get_public_document

VALID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

MALICIOUS_IDS = [
    "../../admin/users",
    f"{VALID}/../../admin",
    f"{VALID}?x=1",
    f"{VALID}#frag",
    f"{VALID}/extra",
    "%2e%2e/%2e%2e/admin",
    f"{VALID}\n",  # stripped by .strip(), still valid -> handled in the accepted test below
    "not-a-uuid",
    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaaX",
    "aaaaaaaaaaaa4aaa8aaaaaaaaaaaaaaa",
    "",
    "   ",
]


def _ok_response():
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"ok": True}
    return resp


class TestUuidValidation:
    @pytest.mark.parametrize("bad", [m for m in MALICIOUS_IDS if m.strip() == m and m != f"{VALID}\n"])
    def test_get_public_document_rejects_non_uuid(self, bad):
        with patch("databank_client.httpx.Client") as client_cls:
            with pytest.raises(DatabankAPIError):
                get_public_document(bad)
            client_cls.assert_not_called()

    @pytest.mark.parametrize("bad", [m for m in MALICIOUS_IDS if m.strip() == m and m != f"{VALID}\n"])
    def test_get_chunk_context_rejects_non_uuid(self, bad):
        with patch("databank_client.httpx.Client") as client_cls:
            with pytest.raises(DatabankAPIError):
                get_chunk_context(bad)
            client_cls.assert_not_called()

    @pytest.mark.parametrize("bad", [None, 123, ["x"], {"a": 1}])
    def test_non_string_ids_are_rejected_cleanly(self, bad):
        with pytest.raises(DatabankAPIError):
            get_public_document(bad)
        with pytest.raises(DatabankAPIError):
            get_chunk_context(bad)

    def test_valid_uuid_is_normalised_and_used_in_the_path(self):
        with patch("databank_client.httpx.Client") as client_cls:
            mock_get = client_cls.return_value.__enter__.return_value.get
            mock_get.return_value = _ok_response()
            get_public_document(f"  {VALID.upper()}\n")
            assert mock_get.call_args[0][0].endswith(f"/public/documents/{VALID}")
            get_chunk_context(VALID)
            assert mock_get.call_args[0][0].endswith(f"/public/documents/chunks/{VALID}/context")


class TestRedirectsAreNotFollowed:
    def test_client_is_built_with_follow_redirects_disabled(self):
        with patch("databank_client.httpx.Client") as client_cls:
            client_cls.return_value.__enter__.return_value.get.return_value = _ok_response()
            get_public_document(VALID)
            assert client_cls.call_args.kwargs["follow_redirects"] is False

    @pytest.mark.parametrize("status", [301, 302, 307, 308])
    def test_redirect_response_is_an_error_not_followed(self, status):
        resp = MagicMock()
        resp.status_code = status
        resp.headers = {"location": "https://evil.example/admin"}
        with patch("databank_client.httpx.Client") as client_cls:
            mock_get = client_cls.return_value.__enter__.return_value.get
            mock_get.return_value = resp
            with pytest.raises(DatabankAPIError, match="redirect") as exc:
                get_public_document(VALID)
            assert exc.value.status_code == status
            assert mock_get.call_count == 1

    def test_source_does_not_enable_redirect_following(self):
        from pathlib import Path

        source = Path(databank_client.__file__).read_text(encoding="utf-8")
        assert "follow_redirects=True" not in source
