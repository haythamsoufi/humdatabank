"""Plugin static files stay login-only; reporting guidance is a core documentation page."""

from __future__ import annotations

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin

from plugins.global_award.routes import bp

pytestmark = [pytest.mark.unit]

ASSETS = ("css/ga-analysis.css",)


class _PlainUser(UserMixin):
    """Signed in, holds no permission and no role: what a focal point looks like to a guard."""

    id = "1"


@pytest.fixture
def client():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test", TESTING=True)
    manager = LoginManager(app)
    manager.user_loader(lambda user_id: _PlainUser() if user_id == "1" else None)
    app.register_blueprint(bp)
    return app.test_client()


def _sign_in(client):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True


@pytest.mark.parametrize("filename", ASSETS)
def test_a_signed_in_user_can_load_plugin_static_files(client, filename):
    _sign_in(client)

    response = client.get(f"/global-award/static/{filename}")

    assert response.status_code == 200
    assert "private" in response.headers["Cache-Control"]


@pytest.mark.parametrize("filename", ASSETS)
def test_an_anonymous_visitor_cannot_load_the_assets(client, filename):
    response = client.get(f"/global-award/static/{filename}")

    assert response.status_code in (302, 401)


def test_the_reporting_guidance_is_a_core_documentation_page():
    from pathlib import Path

    from plugins.global_award.constants import GUIDANCE_DOC

    docs = Path(__file__).resolve().parents[3] / "docs" / f"{GUIDANCE_DOC}.md"
    text = docs.read_text(encoding="utf-8")
    assert docs.is_file()
    assert text.startswith("# Data Guidance, Global Award")
    assert "CC-SHL-01" in text
    assert "Q4: 21 Jun to 16 Sep 2027" in text
    assert "O1-OC1.2-01" in text
    assert "Survey percentages add up to 100%" in text
    assert "[nana.gamkrelidze@ifrc.org](mailto:nana.gamkrelidze@ifrc.org)" in text
    assert (
        "[Counting People Reached: Technical Note]"
        "(https://ifrc.org/sites/default/files/2024-06/Counting%20People%20Reached.pdf)"
    ) in text
    assert (
        "[Measuring and aggregating population figures for planning and monitoring]"
        "(https://imhandbook.cccmcluster.org/part2/files/OCHA%20Approaches%20to%20determining%20people%20reached%202022.pdf)"
    ) in text
    assert (
        "[Humanitarian data models for deduplication in cash coordination: briefing note]"
        "(https://interoperability.ifrc.org/wp-content/uploads/2024/10/Deduplication_briefing-note.pdf)"
    ) in text
    assert (
        "[IFRC Data Playbook](https://preparecenter.org/wp-content/uploads/2022/11/DTPB_V1.pdf)"
    ) in text
    assert (
        "[Emergency Toolkit 5.3.1: Reporting population data]"
        "(https://www.careemergencytoolkit.org/meal/42-information-management/"
        "5-internal-information-management-at-the-country-office-level/"
        "5-3-data-and-information-collection-and-reporting/5-3-1-reporting-population-data/)"
    ) in text
    assert (
        "[Afghanistan ODA Results 2024 to 2025: Methodology]"
        "(https://assets.publishing.service.gov.uk/media/68937931303b0dad411d4ea5/"
        "Afghanistan-ODA-Results-2024-2025--Methodology.pdf)"
    ) in text
