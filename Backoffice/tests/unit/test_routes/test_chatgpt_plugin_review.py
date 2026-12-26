"""Tests for the temporary ChatGPT plugin review-demo upload."""

from io import BytesIO
from unittest.mock import patch

import pytest
from werkzeug.datastructures import FileStorage

from app.services.public.chatgpt_plugin_review import save_review_demo_upload

pytestmark = [pytest.mark.unit]


def _mp4_storage(payload: bytes = b"\x00\x00\x00\x18ftypisom") -> FileStorage:
    return FileStorage(stream=BytesIO(payload), filename="review-demo.mp4", content_type="video/mp4")


class TestSaveReviewDemoUpload:
    def test_rejects_missing_file(self, app):
        with app.app_context():
            assert save_review_demo_upload(None) == "Choose an MP4 file to upload."

    def test_rejects_non_mp4_extension(self, app):
        upload = FileStorage(stream=BytesIO(b"not-mp4"), filename="notes.txt")
        with app.app_context():
            assert save_review_demo_upload(upload) == "The review walkthrough must be an MP4 file."

    def test_rejects_invalid_mp4_header(self, app):
        upload = FileStorage(stream=BytesIO(b"not-an-mp4-file"), filename="review-demo.mp4")
        with app.app_context():
            assert save_review_demo_upload(upload) == "The uploaded file is not a valid MP4."

    def test_stores_valid_mp4(self, app):
        upload = _mp4_storage()
        with app.app_context(), \
             patch("app.services.public.chatgpt_plugin_review.check_upload_safe", return_value=None), \
             patch("app.services.public.chatgpt_plugin_review.storage.upload") as mock_upload:
            assert save_review_demo_upload(upload) is None
        mock_upload.assert_called_once()
        assert mock_upload.call_args.args[1] == "chatgpt-plugin/review-demo.mp4"


class TestReviewDemoUploadRoute:
    def test_anonymous_is_redirected(self, client):
        resp = client.get("/admin/chatgpt-plugin/review-demo")
        assert resp.status_code in (302, 401)

    def test_admin_without_system_manager_is_denied(self, logged_in_client):
        resp = logged_in_client.get("/admin/chatgpt-plugin/review-demo", follow_redirects=False)
        assert resp.status_code == 302
        location = resp.headers.get("Location") or ""
        assert location.endswith("/")
        assert "/admin/chatgpt-plugin/review-demo" not in location

    def test_system_manager_can_open_page(self, logged_in_client):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True), \
             patch("app.routes.admin.chatgpt_plugin_review.review_demo_in_storage", return_value=False):
            resp = logged_in_client.get("/admin/chatgpt-plugin/review-demo")
        assert resp.status_code == 200
        assert b"Review walkthrough" in resp.data
        assert b"/chatgpt-plugin/review-demo.mp4" in resp.data

    def test_system_manager_can_upload(self, logged_in_client):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True), \
             patch("app.routes.admin.chatgpt_plugin_review.save_review_demo_upload", return_value=None) as mock_save:
            resp = logged_in_client.post(
                "/admin/chatgpt-plugin/review-demo",
                data={"video": (BytesIO(b"\x00\x00\x00\x18ftypisom"), "review-demo.mp4")},
                content_type="multipart/form-data",
                follow_redirects=False,
            )
        assert resp.status_code == 302
        mock_save.assert_called_once()
