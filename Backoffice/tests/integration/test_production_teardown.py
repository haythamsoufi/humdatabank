"""``production_client`` ends requests the way the production WSGI server does."""
import contextvars
from unittest.mock import patch

import pytest
from flask import render_template_string, stream_template_string
from sqlalchemy.orm.exc import DetachedInstanceError

from app.extensions import db
from app.models import SubmittedDocument
from tests.factories import create_test_user


@pytest.mark.integration
class TestProductionTeardown:
    def test_request_removes_its_own_session_and_leaves_the_test_session(self, production_client, db_session):
        test_session = db_session()
        with patch.object(db.session, "remove", wraps=db.session.remove) as remove:
            resp = production_client.get("/login")

        assert resp.status_code == 200
        assert remove.called
        assert db_session() is test_session

    def test_streamed_template_renders_after_the_session_is_removed(self, app, db_session):
        """The 2026-12-11 entry-form failure in miniature: what a streamed template sees in production."""
        uploader = create_test_user(db_session, name="FDRS Importer")
        doc = SubmittedDocument(filename="annual-report.pdf", uploaded_by_user_id=uploader.id)
        db_session.add(doc)
        db_session.commit()
        doc_id = doc.id
        source = "{{ doc.uploaded_by_user.name }}"

        def buffered_request():
            with app.test_request_context():
                return render_template_string(source, doc=db.session.get(SubmittedDocument, doc_id))

        def streamed_request():
            with app.test_request_context():
                body = stream_template_string(source, doc=db.session.get(SubmittedDocument, doc_id))
            # The server reads the body after the request context has been popped.
            return "".join(body)

        assert contextvars.Context().run(buffered_request) == "FDRS Importer"
        with pytest.raises(DetachedInstanceError):
            contextvars.Context().run(streamed_request)
