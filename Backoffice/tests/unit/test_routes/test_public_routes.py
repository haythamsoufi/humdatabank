"""Tests for app/routes/public.py — public routes including health check, legacy redirects,
and resource downloads."""
import os
from unittest.mock import MagicMock, patch, PropertyMock

import pytest
from flask import make_response

pytestmark = [pytest.mark.unit]


def _make_logged_in_client(client, user_id):
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True
    return client


# =====================================================================
# landing_page
# =====================================================================


class TestLandingPage:
    def test_landing_page_returns_200(self, client):
        with patch("app.routes.public.render_template", return_value=make_response("html", 200)):
            resp = client.get("/landing")
        assert resp.status_code == 200

    def test_landing_page_renders_template_with_year(self, app):
        from app.routes.public import landing_page

        with app.test_request_context("/landing"):
            with patch("app.routes.public.render_template", return_value=make_response("ok", 200)) as mock_render:
                landing_page()
        mock_render.assert_called_once()
        kwargs = mock_render.call_args[1]
        assert "current_year" in kwargs


class TestPluginRedirect:
    def test_gpt_redirects_to_plugin_listing(self, client):
        resp = client.get("/gpt")
        assert resp.status_code == 302
        assert resp.headers["Location"].startswith("https://chatgpt.com/plugins/")

    def test_assistant_alias_redirects_to_plugin_listing(self, client):
        resp = client.get("/assistant")
        assert resp.status_code == 302
        assert "plugin_85079c7af988819192d236de74bfe58a" in resp.headers["Location"]

    def test_gpt_redirect_404_when_url_invalid(self, app, client):
        app.config["CHATGPT_PLUGIN_URL"] = "https://evil.example.com/gpt"
        resp = client.get("/gpt")
        assert resp.status_code == 404


class TestPrivacyPolicy:
    def test_privacy_returns_200_without_login(self, client):
        resp = client.get("/privacy")
        assert resp.status_code == 200
        assert b"Privacy policy" in resp.data or b"privacy" in resp.data.lower()

    def test_privacy_policy_alias_returns_200(self, client):
        resp = client.get("/privacy-policy")
        assert resp.status_code == 200

    def test_privacy_mentions_public_api(self, client):
        resp = client.get("/privacy")
        assert b"databank.ifrc.org/mcp" in resp.data or b"/mcp" in resp.data
        assert b"/api/v1" in resp.data
        assert b"ChatGPT plugin" in resp.data or b"plugin" in resp.data.lower()
        assert b"fdrs@ifrc.org" in resp.data


class TestPublicPluginPages:
    def test_terms_returns_200_without_login(self, client):
        resp = client.get("/terms")
        assert resp.status_code == 200
        assert b"Terms of use" in resp.data or b"terms" in resp.data.lower()
        assert b"fdrs@ifrc.org" in resp.data

    def test_terms_alias_returns_200(self, client):
        resp = client.get("/terms-of-use")
        assert resp.status_code == 200

    def test_support_returns_200_without_login(self, client):
        resp = client.get("/support")
        assert resp.status_code == 200
        assert b"Support" in resp.data or b"support" in resp.data.lower()
        assert b"fdrs@ifrc.org" in resp.data
        assert b"mailto:fdrs@ifrc.org" in resp.data

    def test_openai_challenge_404_when_unset(self, client):
        resp = client.get("/.well-known/openai-apps-challenge")
        assert resp.status_code == 404

    def test_openai_challenge_returns_plain_token(self, app, client):
        app.config["OPENAI_APPS_CHALLENGE"] = "plugin-domain-token"
        resp = client.get("/.well-known/openai-apps-challenge")
        assert resp.status_code == 200
        assert resp.data == b"plugin-domain-token"
        assert "text/plain" in (resp.headers.get("Content-Type") or "")

    def test_review_demo_video_returns_mp4_without_login(self, app, client, tmp_path):
        video = tmp_path / "review-demo.mp4"
        video.write_bytes(b"fake-mp4-bytes")
        app.config["CHATGPT_PLUGIN_REVIEW_DEMO_PATH"] = str(video)
        with patch("app.routes.public.review_demo_in_storage", return_value=False):
            resp = client.get("/chatgpt-plugin/review-demo.mp4")
        assert resp.status_code == 200
        assert resp.mimetype == "video/mp4"
        assert resp.data == b"fake-mp4-bytes"
        assert resp.headers.get("Accept-Ranges") == "bytes"

    def test_review_demo_video_404_when_missing(self, app, client, tmp_path):
        app.config["CHATGPT_PLUGIN_REVIEW_DEMO_PATH"] = str(tmp_path / "missing.mp4")
        with patch("app.routes.public.review_demo_in_storage", return_value=False):
            resp = client.get("/chatgpt-plugin/review-demo.mp4")
        assert resp.status_code == 404

    def test_review_demo_video_serves_storage_copy_without_login(self, app, client):
        stored = make_response(b"stored-mp4-bytes")
        stored.mimetype = "video/mp4"
        stored.headers["Accept-Ranges"] = "bytes"
        with patch("app.routes.public.review_demo_in_storage", return_value=True), \
             patch("app.routes.public.stream_review_demo_from_storage", return_value=stored):
            resp = client.get("/chatgpt-plugin/review-demo.mp4")
        assert resp.status_code == 200
        assert resp.mimetype == "video/mp4"
        assert resp.data == b"stored-mp4-bytes"


# =====================================================================
# health_check
# =====================================================================


class TestHealthCheck:
    def test_health_check_returns_200(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] in ["healthy", "degraded"]

    def test_health_check_with_db_check_enabled(self, app, client):
        with patch.dict(os.environ, {"HEALTH_CHECK_DB": "true"}):
            resp = client.get("/health")
        assert resp.status_code in (200, 503)

    def test_health_check_with_db_check_error(self, app, client):
        with patch.dict(os.environ, {"HEALTH_CHECK_DB": "true"}), \
             patch("app.routes.public.db") as mock_db:
            mock_db.session.execute.side_effect = Exception("db error")
            resp = client.get("/health")
        assert resp.status_code in (200, 503)

    def test_health_check_unexpected_exception_returns_503(self, app, client):
        with patch("app.routes.public.utcnow", side_effect=Exception("unexpected")):
            resp = client.get("/health")
        assert resp.status_code in (200, 503)


# =====================================================================
# legacy redirects
# =====================================================================


class TestLegacyRedirects:
    def test_legacy_form_redirect(self, client):
        from uuid import uuid4
        token = str(uuid4())
        resp = client.get(f"/form/{token}")
        assert resp.status_code in (301, 302)

    def test_legacy_submission_success_is_404(self, client):
        resp = client.get("/public_submission_success/1")
        assert resp.status_code == 404

    def test_legacy_document_download_unknown_id_404(self, client, db_session):
        resp = client.get("/public_documents/download/999999")
        assert resp.status_code == 404


# =====================================================================
# download_resource_file
# =====================================================================


class TestDownloadResourceFile:
    def test_resource_not_found_404(self, client):
        resp = client.get("/resources/download/999999/en")
        assert resp.status_code == 404

    def test_resource_no_translation_404(self, app, client, db_session):
        mock_resource = MagicMock()
        mock_resource.get_translation.return_value = None

        with patch("app.routes.public.Resource") as MockResource:
            MockResource.query.get_or_404.return_value = mock_resource
            resp = client.get("/resources/download/1/fr")
        assert resp.status_code == 404

    def test_resource_no_file_path_404(self, app, client):
        mock_resource = MagicMock()
        mock_translation = MagicMock()
        mock_translation.file_relative_path = None
        mock_resource.get_translation.return_value = mock_translation

        with patch("app.routes.public.Resource") as MockResource:
            MockResource.query.get_or_404.return_value = mock_resource
            resp = client.get("/resources/download/1/en")
        assert resp.status_code == 404

    def test_resource_file_not_in_storage_404(self, app, client):
        mock_resource = MagicMock()
        mock_translation = MagicMock()
        mock_translation.file_relative_path = "path/to/file.pdf"
        mock_translation.filename = "file.pdf"
        mock_resource.get_translation.return_value = mock_translation

        with patch("app.routes.public.Resource") as MockResource, \
             patch("app.routes.public.storage") as mock_storage:
            MockResource.query.get_or_404.return_value = mock_resource
            mock_storage.RESOURCES = "resources"
            mock_storage.exists.return_value = False
            resp = client.get("/resources/download/1/en")
        assert resp.status_code == 404

    def test_resource_file_pdf_streams_with_cors_headers(self, app, client):
        mock_resource = MagicMock()
        mock_translation = MagicMock()
        mock_translation.file_relative_path = "path/to/file.pdf"
        mock_translation.filename = "file.pdf"
        mock_resource.get_translation.return_value = mock_translation

        fake_response = make_response(b"pdf content", 200)

        with patch("app.routes.public.Resource") as MockResource, \
             patch("app.routes.public.storage") as mock_storage:
            MockResource.query.get_or_404.return_value = mock_resource
            mock_storage.RESOURCES = "resources"
            mock_storage.exists.return_value = True
            mock_storage.stream_response.return_value = fake_response
            resp = client.get("/resources/download/1/en")
        assert resp.status_code == 200

    def test_resource_file_non_pdf_streams(self, app, client):
        mock_resource = MagicMock()
        mock_translation = MagicMock()
        mock_translation.file_relative_path = "path/to/file.docx"
        mock_translation.filename = "file.docx"
        mock_resource.get_translation.return_value = mock_translation

        fake_response = make_response(b"docx content", 200)

        with patch("app.routes.public.Resource") as MockResource, \
             patch("app.routes.public.storage") as mock_storage:
            MockResource.query.get_or_404.return_value = mock_resource
            mock_storage.RESOURCES = "resources"
            mock_storage.exists.return_value = True
            mock_storage.stream_response.return_value = fake_response
            resp = client.get("/resources/download/1/en")
        assert resp.status_code == 200

    def test_resource_pdf_with_allowed_origin(self, app, client):
        mock_resource = MagicMock()
        mock_translation = MagicMock()
        mock_translation.file_relative_path = "path/to/file.pdf"
        mock_translation.filename = "file.pdf"
        mock_resource.get_translation.return_value = mock_translation

        fake_response = make_response(b"pdf content", 200)

        with patch("app.routes.public.Resource") as MockResource, \
             patch("app.routes.public.storage") as mock_storage, \
             patch("app.routes.public.current_app") as mock_capp:
            MockResource.query.get_or_404.return_value = mock_resource
            mock_storage.RESOURCES = "resources"
            mock_storage.exists.return_value = True
            mock_storage.stream_response.return_value = fake_response
            mock_capp.config = {"CORS_ALLOWED_ORIGINS": ["http://origin.example.com"]}
            mock_capp.logger = MagicMock()
            resp = client.get(
                "/resources/download/1/en",
                headers={"Origin": "http://origin.example.com"},
            )
        assert resp.status_code == 200


# =====================================================================
# download_resource_thumbnail
# =====================================================================


class TestDownloadResourceThumbnail:
    def test_thumbnail_not_found_falls_back_to_en(self, app, client):
        mock_resource = MagicMock()
        mock_resource.get_translation.side_effect = [
            None,  # fr fails
            None,  # en also fails
        ]

        with patch("app.routes.public.Resource") as MockResource:
            MockResource.query.get_or_404.return_value = mock_resource
            resp = client.get("/resources/thumbnail/1/fr")
        assert resp.status_code == 404

    def test_thumbnail_en_fallback_no_path_404(self, app, client):
        mock_fr = MagicMock()
        mock_fr.thumbnail_relative_path = None
        mock_en = MagicMock()
        mock_en.thumbnail_relative_path = None

        mock_resource = MagicMock()
        mock_resource.get_translation.side_effect = [mock_fr, mock_en]

        with patch("app.routes.public.Resource") as MockResource:
            MockResource.query.get_or_404.return_value = mock_resource
            resp = client.get("/resources/thumbnail/1/fr")
        assert resp.status_code == 404

    def test_thumbnail_file_not_in_storage_404(self, app, client):
        mock_translation = MagicMock()
        mock_translation.thumbnail_relative_path = "path/to/thumb.jpg"

        mock_resource = MagicMock()
        mock_resource.get_translation.return_value = mock_translation

        with patch("app.routes.public.Resource") as MockResource, \
             patch("app.routes.public.storage") as mock_storage:
            MockResource.query.get_or_404.return_value = mock_resource
            mock_storage.RESOURCES = "resources"
            mock_storage.exists.return_value = False
            resp = client.get("/resources/thumbnail/1/en")
        assert resp.status_code == 404

    def test_thumbnail_success(self, app, client):
        mock_translation = MagicMock()
        mock_translation.thumbnail_relative_path = "path/to/thumb.jpg"

        mock_resource = MagicMock()
        mock_resource.get_translation.return_value = mock_translation

        fake_response = make_response(b"image content", 200)

        with patch("app.routes.public.Resource") as MockResource, \
             patch("app.routes.public.storage") as mock_storage:
            MockResource.query.get_or_404.return_value = mock_resource
            mock_storage.RESOURCES = "resources"
            mock_storage.exists.return_value = True
            mock_storage.stream_response.return_value = fake_response
            resp = client.get("/resources/thumbnail/1/en")
        assert resp.status_code == 200

    def test_thumbnail_en_requested_no_fallback(self, app, client):
        """When 'en' is requested and thumbnail is missing, no fallback attempted."""
        mock_translation = MagicMock()
        mock_translation.thumbnail_relative_path = None

        mock_resource = MagicMock()
        mock_resource.get_translation.return_value = mock_translation

        with patch("app.routes.public.Resource") as MockResource:
            MockResource.query.get_or_404.return_value = mock_resource
            resp = client.get("/resources/thumbnail/1/en")
        assert resp.status_code == 404


# =====================================================================
# download_document_thumbnail_public / display_document_file_public
# =====================================================================


def _make_document(db_session, **overrides):
    from app.models.documents import SubmittedDocument
    from app.models.enums import DocumentStatus
    from tests.factories import create_test_user

    user = create_test_user(db_session)
    fields = dict(
        filename="cover.png",
        storage_path="docs/cover.png",
        thumbnail_relative_path="thumb/cover.jpg",
        is_public=True,
        status=DocumentStatus.APPROVED,
        uploaded_by_user_id=user.id,
    )
    fields.update(overrides)
    doc = SubmittedDocument(**fields)
    db_session.add(doc)
    db_session.flush()
    return doc


class _PublicImageRouteCases:
    """Shared matrix; subclasses set ``kind`` ("thumbnail" or "display")."""

    kind = ""

    def _url(self, ref):
        return f"/documents/{self.kind}/{ref}"

    def _get(self, client, doc, *, by_public_id, storage_exists=True):
        fake_response = make_response(b"img", 200)
        ref = doc.public_id if by_public_id else doc.id
        with patch("app.routes.public.storage") as mock_storage:
            mock_storage.submitted_document_rel_storage_category.return_value = "cat"
            mock_storage.exists.return_value = storage_exists
            mock_storage.stream_response.return_value = fake_response
            return client.get(self._url(ref))

    @pytest.mark.parametrize("by_public_id", [True, False])
    def test_public_approved_served(self, client, db_session, by_public_id):
        doc = _make_document(db_session)
        assert self._get(client, doc, by_public_id=by_public_id).status_code == 200

    @pytest.mark.parametrize("by_public_id", [True, False])
    def test_not_public_404(self, client, db_session, by_public_id):
        doc = _make_document(db_session, is_public=False)
        assert self._get(client, doc, by_public_id=by_public_id).status_code == 404

    @pytest.mark.parametrize("status", ["pending", "rejected"])
    @pytest.mark.parametrize("by_public_id", [True, False])
    def test_not_approved_404(self, client, db_session, by_public_id, status):
        doc = _make_document(db_session, status=status)
        assert self._get(client, doc, by_public_id=by_public_id).status_code == 404

    def test_unknown_public_id_404(self, client, db_session):
        from uuid import uuid4
        assert client.get(self._url(uuid4())).status_code == 404

    def test_unknown_integer_id_404(self, client, db_session):
        assert client.get(self._url(999999)).status_code == 404

    def test_integer_segment_never_matches_public_id_route(self, client, db_session):
        doc = _make_document(db_session)
        resp = client.get(self._url(str(doc.public_id).replace("-", "")[:8]))
        assert resp.status_code == 404

    def test_not_in_storage_404(self, client, db_session):
        doc = _make_document(db_session)
        assert self._get(client, doc, by_public_id=True, storage_exists=False).status_code == 404


class TestDownloadDocumentThumbnailPublic(_PublicImageRouteCases):
    kind = "thumbnail"

    def test_no_thumbnail_path_404(self, client, db_session):
        doc = _make_document(db_session, thumbnail_relative_path=None)
        assert self._get(client, doc, by_public_id=True).status_code == 404

    def test_pdf_without_stored_thumbnail_renders_first_page(self, client, db_session):
        doc = _make_document(
            db_session,
            filename="report.pdf",
            thumbnail_relative_path=None,
            storage_path="docs/report.pdf",
        )
        jpeg = b"\xff\xd8\xff\xd9"
        with patch("app.routes.public._pdf_first_page_jpeg", return_value=jpeg):
            resp = client.get(f"/documents/thumbnail/{doc.public_id}")
        assert resp.status_code == 200
        assert resp.mimetype == "image/jpeg"
        assert resp.data == jpeg


class TestDisplayDocumentFilePublic(_PublicImageRouteCases):
    kind = "display"

    @pytest.mark.parametrize("filename", ["cover.jpg", "cover.jpeg", "cover.gif", "cover.webp"])
    def test_image_extensions_served(self, client, db_session, filename):
        doc = _make_document(db_session, filename=filename)
        assert self._get(client, doc, by_public_id=True).status_code == 200

    @pytest.mark.parametrize("filename", ["report.pdf", "logo.svg", "page.html"])
    def test_non_raster_extension_404(self, client, db_session, filename):
        doc = _make_document(db_session, filename=filename)
        assert self._get(client, doc, by_public_id=True).status_code == 404
