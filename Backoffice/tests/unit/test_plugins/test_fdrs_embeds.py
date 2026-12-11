"""FDRS Tools → Embeds: status of each frontend dashboard type and how it is set."""

from __future__ import annotations

import pytest

from app.models import EmbedContent
from plugins.fdrs.services import fdrs_embed_status as embeds
from plugins.fdrs.services.fdrs_endpoint_source import SOURCE_ORIGINAL, apply_source_to_all_switchable
from plugins.fdrs.services.fdrs_public_embeds import FRONTEND_EMBEDS, frontend_embed
from tests.factories import create_test_template

pytestmark = [pytest.mark.unit]

POWERBI = "https://app.powerbi.com/view?r=abc123"
TABLEAU = "https://public.tableau.com/views/Book/Sheet1"


def _row(**overrides):
    values = dict(
        title="Dashboard",
        category="other",
        embed_url=POWERBI,
        embed_type="powerbi",
        is_active=True,
        sort_order=1,
    )
    values.update(overrides)
    return EmbedContent(**values)


def _status(type_name):
    return next(row for row in embeds.embed_status()["rows"] if row["embed_type"] == type_name)


class TestCatalog:
    def test_the_frontend_asks_for_five_types(self):
        assert [item.embed_type for item in FRONTEND_EMBEDS] == [
            "UNIFIED-PLANNING",
            "OVERVIEW-INTERNATIONAL",
            "GLOBAL-INITIATIVES",
            "OCAC",
            "BOCA",
        ]

    def test_every_slot_is_a_known_page_slot(self):
        from app.models.embed_content import PAGE_SLOTS

        assert all(item.page_slot in PAGE_SLOTS for item in FRONTEND_EMBEDS)

    def test_lookup_ignores_case(self):
        assert frontend_embed(" ocac ").page_slot == "ocac"
        assert frontend_embed("nope") is None


class TestStatus:
    def test_nothing_set_lists_every_type_as_missing(self, db_session):
        status = embeds.embed_status()
        assert status["missing"] == [item.embed_type for item in FRONTEND_EMBEDS]
        for name in ("OCAC", "GLOBAL-INITIATIVES"):
            row = _status(name)
            assert row["serving"] == embeds.SOURCE_ORIGINAL
            assert row["can_use_databank"] is False
        assert _status("OCAC")["choice"] == embeds.SOURCE_ORIGINAL
        assert _status("GLOBAL-INITIATIVES")["choice"] == embeds.SOURCE_DATABANK
        assert "no active embed" in _status("GLOBAL-INITIATIVES")["note"]
        assert _status("OCAC")["note"] == ""

    def test_an_older_page_serves_databank_as_soon_as_it_has_an_active_row(self, db_session):
        db_session.add(_row(page_slot="unified_planning"))
        db_session.commit()
        row = _status("UNIFIED-PLANNING")
        assert (row["choice"], row["serving"], row["can_use_databank"]) == ("databank", "databank", True)
        assert row["slot_items"][0]["kind_label"] == "Power BI"
        assert row["slot_items"][0]["host"] == "app.powerbi.com"
        assert row["needs_setup"] is False
        assert "UNIFIED-PLANNING" not in embeds.embed_status()["missing"]

    def test_a_new_page_waits_for_the_switch_even_with_an_embed(self, db_session):
        db_session.add(_row(page_slot="boca"))
        db_session.commit()
        row = _status("BOCA")
        assert (row["choice"], row["serving"], row["can_use_databank"]) == ("original", "original", True)
        assert "Switch to Databank" in row["note"]

    def test_only_inactive_rows_cannot_be_switched_to(self, db_session):
        db_session.add(_row(page_slot="ocac", is_active=False))
        db_session.commit()
        row = _status("OCAC")
        assert row["can_use_databank"] is False
        assert row["needs_setup"] is True
        assert [item["is_active"] for item in row["slot_items"]] == [False]

    def test_forwarding_the_endpoint_forwards_every_type(self, db_session):
        db_session.add(_row(page_slot="unified_planning"))
        db_session.commit()
        assert apply_source_to_all_switchable(SOURCE_ORIGINAL) is None
        status = embeds.embed_status()
        assert status["forwarded_all"] is True
        assert {row["serving"] for row in status["rows"]} == {embeds.SOURCE_ORIGINAL}
        assert "Endpoints tab" in _status("UNIFIED-PLANNING")["note"]

    def test_rows_on_other_pages_are_not_listed(self, db_session):
        db_session.add_all([
            _row(title="Free", embed_url=POWERBI + "&a=1"),
            _row(title="Website only", embed_url=POWERBI + "&a=2", page_slot="grbm"),
            _row(title="Here", embed_url=POWERBI + "&a=3", page_slot="ocac", is_active=False),
        ])
        db_session.commit()
        assert [i["title"] for i in _status("OCAC")["slot_items"]] == ["Here"]


class TestReplaceAndShow:
    def _on_page(self, db_session, **overrides):
        item = _row(page_slot="ocac", title="Old", **overrides)
        db_session.add(item)
        db_session.commit()
        return item

    def test_replace_changes_title_and_address_but_keeps_position_and_visibility(self, db_session):
        item = self._on_page(db_session, sort_order=7, is_active=False)
        result = embeds.replace_embed(frontend_embed("OCAC"), item.id, title="New", url=TABLEAU)
        db_session.commit()
        assert result.outcome == embeds.OUTCOME_ASSIGNED
        assert (item.title, item.embed_url, item.embed_type) == ("New", TABLEAU, "tableau")
        assert (item.page_slot, item.sort_order, item.is_active) == ("ocac", 7, False)

    def test_replace_with_nothing_new_reports_no_change(self, db_session):
        item = self._on_page(db_session)
        result = embeds.replace_embed(frontend_embed("OCAC"), item.id, title="Old", url=POWERBI)
        assert result.outcome == embeds.OUTCOME_ALREADY

    def test_replace_refuses_an_address_another_embed_on_the_page_uses(self, db_session):
        item = self._on_page(db_session)
        db_session.add(_row(page_slot="ocac", title="Other", embed_url=TABLEAU))
        db_session.commit()
        result = embeds.replace_embed(frontend_embed("OCAC"), item.id, title="Old", url=TABLEAU)
        assert result.outcome == embeds.OUTCOME_FAILED
        assert "Other" in result.message
        assert item.embed_url == POWERBI

    def test_replace_refuses_a_bad_address_and_a_row_on_another_page(self, db_session):
        item = self._on_page(db_session)
        assert embeds.replace_embed(
            frontend_embed("OCAC"), item.id, title="x", url="https://example.com/a"
        ).outcome == embeds.OUTCOME_FAILED
        assert embeds.replace_embed(
            frontend_embed("BOCA"), item.id, title="x", url=TABLEAU
        ).outcome == embeds.OUTCOME_FAILED

    def test_hide_and_show(self, db_session):
        item = self._on_page(db_session)
        spec = frontend_embed("OCAC")
        assert embeds.set_active(spec, item.id, False).outcome == embeds.OUTCOME_ASSIGNED
        assert item.is_active is False
        assert embeds.set_active(spec, item.id, False).outcome == embeds.OUTCOME_ALREADY
        assert embeds.set_active(spec, item.id, True).outcome == embeds.OUTCOME_ASSIGNED
        assert item.is_active is True


class TestPlaceEmbed:
    def test_creates_a_row_in_the_slot(self, db_session):
        spec = frontend_embed("OCAC")
        result = embeds.place_embed(spec, title="OCAC overview", url=POWERBI, kind="powerbi", description="About")
        db_session.commit()
        assert result.outcome == embeds.OUTCOME_CREATED
        item = EmbedContent.query.one()
        assert (item.page_slot, item.is_active, item.embed_type, item.title) == ("ocac", True, "powerbi", "OCAC overview")
        assert item.category == spec.category
        assert item.description == "About"

    def test_running_it_twice_does_not_duplicate(self, db_session):
        spec = frontend_embed("OCAC")
        embeds.place_embed(spec, title="One", url=POWERBI, kind="powerbi")
        db_session.commit()
        again = embeds.place_embed(spec, title="One", url="https://APP.powerbi.com/view?r=abc123#page", kind="powerbi")
        db_session.commit()
        assert again.outcome == embeds.OUTCOME_ALREADY
        assert EmbedContent.query.count() == 1

    def test_reuses_an_unassigned_row_with_the_same_address(self, db_session):
        db_session.add(_row(title="Existing", is_active=False))
        db_session.commit()
        result = embeds.place_embed(frontend_embed("BOCA"), title="New name", url=POWERBI, kind="powerbi")
        db_session.commit()
        assert result.outcome == embeds.OUTCOME_ASSIGNED
        item = EmbedContent.query.one()
        assert (item.title, item.page_slot, item.is_active) == ("Existing", "boca", True)

    def test_a_row_on_another_page_is_not_stolen(self, db_session):
        db_session.add(_row(title="Migration", page_slot="grbm"))
        db_session.commit()
        result = embeds.place_embed(frontend_embed("BOCA"), title="Same address", url=POWERBI, kind="powerbi")
        db_session.commit()
        assert result.outcome == embeds.OUTCOME_CREATED
        assert {item.page_slot for item in EmbedContent.query.all()} == {"grbm", "boca"}

    def test_a_disallowed_address_is_refused(self, db_session):
        result = embeds.place_embed(frontend_embed("OCAC"), title="Bad", url="https://example.com/x", kind="powerbi")
        assert result.outcome == embeds.OUTCOME_FAILED
        assert "not allowed" in result.message
        assert EmbedContent.query.count() == 0

    def test_the_type_is_worked_out_from_the_address(self, db_session):
        embeds.place_embed(frontend_embed("OCAC"), title="Power BI", url=POWERBI, kind="")
        embeds.place_embed(frontend_embed("BOCA"), title="Tableau", url=TABLEAU, kind="")
        db_session.commit()
        assert {i.title: i.embed_type for i in EmbedContent.query.all()} == {
            "Power BI": "powerbi",
            "Tableau": "tableau",
        }

    def test_an_address_of_neither_kind_is_refused_when_no_type_is_given(self, db_session):
        result = embeds.place_embed(frontend_embed("OCAC"), title="x", url="https://example.com/a", kind="")
        assert result.outcome == embeds.OUTCOME_FAILED
        assert result.message == "Use a Power BI or Tableau address."

    def test_an_unknown_kind_is_refused(self, db_session):
        result = embeds.place_embed(frontend_embed("OCAC"), title="Bad", url=POWERBI, kind="flash")
        assert result.outcome == embeds.OUTCOME_FAILED

    def test_a_blank_title_falls_back_to_the_type_label(self, db_session):
        embeds.place_embed(frontend_embed("OCAC"), title="  ", url=POWERBI, kind="powerbi")
        db_session.commit()
        assert EmbedContent.query.one().title == "OCAC"

    def test_new_rows_go_to_the_end_of_the_slot(self, db_session):
        spec = frontend_embed("GLOBAL-INITIATIVES")
        db_session.add(_row(page_slot=spec.page_slot, sort_order=4))
        db_session.commit()
        embeds.place_embed(spec, title="Second", url=POWERBI + "&n=2", kind="powerbi")
        db_session.commit()
        assert EmbedContent.query.filter_by(title="Second").one().sort_order == 5


class TestAssignAndRemove:
    def test_assign_activates_a_free_row(self, db_session):
        item = _row(is_active=False)
        db_session.add(item)
        db_session.commit()
        result = embeds.assign_existing(frontend_embed("OCAC"), item.id)
        db_session.commit()
        assert result.outcome == embeds.OUTCOME_ASSIGNED
        assert (item.page_slot, item.is_active) == ("ocac", True)

    def test_assign_refuses_a_row_on_another_page(self, db_session):
        item = _row(page_slot="phsm")
        db_session.add(item)
        db_session.commit()
        assert embeds.assign_existing(frontend_embed("OCAC"), item.id).outcome == embeds.OUTCOME_FAILED
        assert item.page_slot == "phsm"

    def test_assign_a_missing_row_fails(self, db_session):
        assert embeds.assign_existing(frontend_embed("OCAC"), 99999).outcome == embeds.OUTCOME_FAILED

    def test_remove_clears_the_slot_and_keeps_the_row(self, db_session):
        item = _row(page_slot="boca")
        db_session.add(item)
        db_session.commit()
        assert embeds.remove_from_slot(frontend_embed("BOCA"), item.id).outcome == embeds.OUTCOME_ASSIGNED
        db_session.commit()
        assert EmbedContent.query.one().page_slot is None
        assert embeds.remove_from_slot(frontend_embed("BOCA"), item.id).outcome == embeds.OUTCOME_FAILED


VISUAL_URL = "https://localhost/upr/support-flow"


@pytest.fixture
def one_visual(monkeypatch):
    """One plugin visual, accepted as a Databank address on this host."""
    visual = {
        "id": "upr.support_flow",
        "title": "Support flow",
        "description": "Who supports whom",
        "category": "analysis",
        "aspect_ratio": "16:9",
        "endpoint": "upr.support_flow",
        "url": VISUAL_URL,
    }
    monkeypatch.setattr(embeds, "available_visuals", lambda: [visual])
    monkeypatch.setattr(
        "app.models.embed_content._databank_visual_paths_and_host",
        lambda: ({"/upr/support-flow"}, "localhost"),
    )
    return visual


class TestSource:
    def test_databank_needs_an_active_embed(self, db_session):
        spec = frontend_embed("OCAC")
        result = embeds.set_source(spec, "databank")
        assert result.outcome == embeds.OUTCOME_FAILED
        assert _status("OCAC")["choice"] == "original"

        db_session.add(_row(page_slot="ocac", is_active=False))
        db_session.commit()
        assert embeds.set_source(spec, "databank").outcome == embeds.OUTCOME_FAILED

    def test_switching_back_and_forth(self, db_session):
        db_session.add(_row(page_slot="ocac"))
        db_session.commit()
        spec = frontend_embed("OCAC")
        assert embeds.set_source(spec, "databank").outcome == embeds.OUTCOME_ASSIGNED
        assert _status("OCAC")["serving"] == "databank"
        assert embeds.set_source(spec, "databank").outcome == embeds.OUTCOME_ALREADY
        assert embeds.set_source(spec, "original").outcome == embeds.OUTCOME_ASSIGNED
        assert _status("OCAC")["serving"] == "original"
        assert _status("OCAC")["note"].startswith("A Databank embed is ready")

    def test_an_older_page_can_be_switched_away_from_databank(self, db_session):
        db_session.add(_row(page_slot="global_initiatives"))
        db_session.commit()
        spec = frontend_embed("GLOBAL-INITIATIVES")
        assert embeds.set_source(spec, "original").outcome == embeds.OUTCOME_ASSIGNED
        row = _status("GLOBAL-INITIATIVES")
        assert (row["choice"], row["serving"]) == ("original", "original")

    def test_hiding_the_last_embed_falls_back_to_the_original_api(self, db_session):
        item = _row(page_slot="unified_planning")
        db_session.add(item)
        db_session.commit()
        assert _status("UNIFIED-PLANNING")["serving"] == "databank"
        embeds.set_active(frontend_embed("UNIFIED-PLANNING"), item.id, False)
        db_session.commit()
        row = _status("UNIFIED-PLANNING")
        assert (row["choice"], row["serving"]) == ("databank", "original")

    def test_an_unknown_source_is_refused(self, db_session):
        assert embeds.set_source(frontend_embed("OCAC"), "elsewhere").outcome == embeds.OUTCOME_FAILED


class TestVisuals:
    def test_the_list_comes_from_the_plugin_manager(self, app, monkeypatch):
        class Manager:
            def list_embed_visuals(self):
                return [{"id": "a", "title": "A", "url": "https://x/y"}]

        monkeypatch.setattr(app, "plugin_manager", Manager(), raising=False)
        assert [v["id"] for v in embeds.available_visuals()] == ["a"]

    def test_a_failing_plugin_manager_gives_an_empty_list(self, app, monkeypatch):
        class Manager:
            def list_embed_visuals(self):
                raise RuntimeError("boom")

        monkeypatch.setattr(app, "plugin_manager", Manager(), raising=False)
        assert embeds.available_visuals() == []

    def test_create_makes_a_databank_row_on_the_page(self, app, db_session, one_visual):
        with app.test_request_context("https://localhost/"):
            result = embeds.place_visual(frontend_embed("BOCA"), "upr.support_flow")
        db_session.commit()
        assert result.outcome == embeds.OUTCOME_CREATED
        item = EmbedContent.query.one()
        assert (item.page_slot, item.embed_type, item.embed_url, item.is_active) == ("boca", "databank", VISUAL_URL, True)
        assert (item.title, item.description, item.aspect_ratio) == ("Support flow", "Who supports whom", "16:9")

    def test_creating_twice_does_not_duplicate(self, app, db_session, one_visual):
        with app.test_request_context("https://localhost/"):
            embeds.place_visual(frontend_embed("BOCA"), "upr.support_flow")
            db_session.commit()
            again = embeds.place_visual(frontend_embed("BOCA"), "upr.support_flow")
        assert again.outcome == embeds.OUTCOME_ALREADY
        assert EmbedContent.query.count() == 1

    def test_an_unknown_visual_is_refused(self, db_session, one_visual):
        result = embeds.place_visual(frontend_embed("BOCA"), "nope")
        assert result.outcome == embeds.OUTCOME_FAILED
        assert EmbedContent.query.count() == 0

    def test_replace_swaps_a_power_bi_embed_for_a_visual_in_place(self, app, db_session, one_visual):
        item = _row(page_slot="ocac", sort_order=3, is_active=False)
        db_session.add(item)
        db_session.commit()
        with app.test_request_context("https://localhost/"):
            result = embeds.replace_with_visual(frontend_embed("OCAC"), item.id, "upr.support_flow")
        db_session.commit()
        assert result.outcome == embeds.OUTCOME_ASSIGNED
        assert (item.embed_type, item.embed_url, item.title) == ("databank", VISUAL_URL, "Support flow")
        assert (item.page_slot, item.sort_order, item.is_active) == ("ocac", 3, False)


class TestEmbedCode:
    def test_iframe_source(self):
        code = '<iframe title="x" src="https://app.powerbi.com/view?r=abc&amp;pageName=P1" width="1000" height="600"></iframe>'
        url, kind, ratio = embeds.address_from_embed_code(code)
        assert url == "https://app.powerbi.com/view?r=abc&pageName=P1"
        assert kind == "powerbi"
        assert ratio == "1000:600"

    def test_tableau_placeholder_uses_its_parameters_not_the_script(self):
        code = (
            "<div class='tableauPlaceholder'><object class='tableauViz'>"
            "<param name='host_url' value='https%3A%2F%2Fpublic.tableau.com%2F' />"
            "<param name='name' value='Book/Sheet1' /></object></div>"
            "<script src='https://public.tableau.com/javascripts/api/viz_v1.js'></script>"
        )
        url, kind, _ratio = embeds.address_from_embed_code(code)
        assert (url, kind) == (TABLEAU, "tableau")

    def test_a_bare_address(self):
        assert embeds.address_from_embed_code(POWERBI)[:2] == (POWERBI, "powerbi")

    @pytest.mark.parametrize("code", [None, "", "   ", '<iframe src="https://example.com/x"></iframe>', 12])
    def test_nothing_usable(self, code):
        assert embeds.address_from_embed_code(code) == (None, None, None)


class TestImport:
    def _fake_original(self, monkeypatch, by_type):
        def fake(embed_type):
            value = by_type.get(embed_type, [])
            if isinstance(value, Exception):
                raise value
            return value

        monkeypatch.setattr(embeds, "fetch_original_embeds", fake)

    def test_creates_what_the_original_api_serves(self, db_session, monkeypatch):
        self._fake_original(
            monkeypatch,
            {
                "OCAC": [
                    {"Order": 2, "TitleEn": "Second", "EmbedCode": f'<iframe src="{POWERBI}&p=2"></iframe>'},
                    {"Order": 1, "TitleEn": "First", "TextEn": "Text", "EmbedCode": f'<iframe src="{POWERBI}&p=1"></iframe>'},
                ]
            },
        )
        results = embeds.import_from_original(embeds.specs_for(["OCAC"]))
        db_session.commit()
        assert [r.outcome for r in results] == [embeds.OUTCOME_CREATED, embeds.OUTCOME_CREATED]
        titles = [i.title for i in EmbedContent.query.order_by(EmbedContent.sort_order).all()]
        assert titles == ["First", "Second"]
        assert EmbedContent.query.filter_by(title="First").one().description == "Text"

        again = embeds.import_from_original(embeds.specs_for(["OCAC"]))
        assert {r.outcome for r in again} == {embeds.OUTCOME_ALREADY}
        assert EmbedContent.query.count() == 2

    def test_reports_what_it_could_not_copy(self, db_session, monkeypatch):
        self._fake_original(
            monkeypatch,
            {
                "OCAC": [{"TitleEn": "Odd host", "EmbedCode": '<iframe src="https://example.com/a"></iframe>'}],
                "BOCA": embeds.OriginalApiError("FDRS_DATA_API_KEY is not configured."),
            },
        )
        results = embeds.import_from_original(embeds.specs_for(["OCAC", "BOCA", "UNIFIED-PLANNING"]))
        assert [r.outcome for r in results] == [embeds.OUTCOME_SKIPPED, embeds.OUTCOME_FAILED, embeds.OUTCOME_SKIPPED]
        assert EmbedContent.query.count() == 0

    def test_needs_the_legacy_key(self, app, monkeypatch):
        monkeypatch.setitem(app.config, "FDRS_DATA_API_KEY", None)
        with pytest.raises(embeds.OriginalApiError):
            embeds.fetch_original_embeds("OCAC")

    def test_the_request_never_follows_redirects_and_carries_the_type(self, app, monkeypatch):
        monkeypatch.setitem(app.config, "FDRS_DATA_API_BASE", "https://legacy.example.org")
        monkeypatch.setitem(app.config, "FDRS_DATA_API_KEY", "server-key")
        seen = {}

        class Response:
            status_code = 200

            def json(self):
                return [{"TitleEn": "x"}, "junk"]

        def fake_get(url, **kwargs):
            seen.update(url=url, **kwargs)
            return Response()

        monkeypatch.setattr(embeds.requests, "get", fake_get)
        assert embeds.fetch_original_embeds("BOCA") == [{"TitleEn": "x"}]
        assert seen["url"] == "https://legacy.example.org/api/embeddedcontent"
        assert seen["params"] == {"type": "BOCA", "apiKey": "server-key"}
        assert seen["allow_redirects"] is False

    @pytest.mark.parametrize(
        "payload, expected",
        [({"Id": 6, "Type": "OCAC", "TitleEn": "OCAC"}, [{"Id": 6, "Type": "OCAC", "TitleEn": "OCAC"}]), ({}, [])],
    )
    def test_a_single_object_answer_is_read_as_one_row(self, app, monkeypatch, payload, expected):
        monkeypatch.setitem(app.config, "FDRS_DATA_API_BASE", "https://legacy.example.org")
        monkeypatch.setitem(app.config, "FDRS_DATA_API_KEY", "server-key")

        class Response:
            status_code = 200

            def json(self):
                return payload

        monkeypatch.setattr(embeds.requests, "get", lambda url, **kwargs: Response())
        assert embeds.fetch_original_embeds("OCAC") == expected

    def test_a_failed_request_does_not_leak_the_key(self, app, monkeypatch):
        monkeypatch.setitem(app.config, "FDRS_DATA_API_BASE", "https://legacy.example.org")
        monkeypatch.setitem(app.config, "FDRS_DATA_API_KEY", "server-key")

        def boom(url, **kwargs):
            raise embeds.requests.ConnectionError("https://legacy.example.org/?apiKey=server-key")

        monkeypatch.setattr(embeds.requests, "get", boom)
        with pytest.raises(embeds.OriginalApiError) as caught:
            embeds.fetch_original_embeds("OCAC")
        assert "server-key" not in str(caught.value)


class TestRoutes:
    def test_the_tools_page_has_an_embeds_tab(self, logged_in_sm_client, db_session, monkeypatch):
        from app.utils.indicators import data_quality_constants

        template = create_test_template(db_session, name="FDRS embeds page template")
        monkeypatch.setattr(data_quality_constants, "FDRS_TEMPLATE_ID", template.id)
        db_session.add(_row(title="Live OCAC", page_slot="ocac"))
        db_session.commit()
        response = logged_in_sm_client.get("/admin/fdrs-tools")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert 'data-tab="embeds"' in body
        assert 'id="panel-embeds"' in body
        assert 'id="fdrs-embed-modal"' in body
        assert 'data-fdrs-embed-open="add"' in body
        assert 'data-fdrs-embed-open="replace"' in body
        assert "<code" in body and ">OCAC</code>" in body
        assert ">BOCA</code>" in body
        assert "Live OCAC" in body

    def test_anonymous_post_is_refused(self, client):
        response = client.post("/admin/fdrs-tools/embeds", data={"action": "import_missing"})
        assert response.status_code in (302, 401, 403)

    def test_create_sets_the_slot(self, logged_in_sm_client, db_session):
        response = logged_in_sm_client.post(
            "/admin/fdrs-tools/embeds",
            data={
                "action": "create",
                "embed_type": "BOCA",
                "title": "BOCA dashboard",
                "embed_url": POWERBI,
            },
        )
        assert response.status_code == 302
        assert response.headers["Location"].endswith("#embeds")
        item = EmbedContent.query.one()
        assert (item.page_slot, item.title, item.is_active) == ("boca", "BOCA dashboard", True)

    def test_a_bad_address_changes_nothing(self, logged_in_sm_client, db_session):
        logged_in_sm_client.post(
            "/admin/fdrs-tools/embeds",
            data={"action": "create", "embed_type": "OCAC", "title": "Bad", "kind": "powerbi", "embed_url": "https://example.com/x"},
        )
        assert EmbedContent.query.count() == 0

    def test_replace_hide_show_and_remove(self, logged_in_sm_client, db_session):
        item = _row(page_slot="ocac", title="Old")
        db_session.add(item)
        db_session.commit()
        post = lambda **data: logged_in_sm_client.post(  # noqa: E731
            "/admin/fdrs-tools/embeds", data={"embed_type": "OCAC", "item_id": str(item.id), **data}
        )
        post(action="replace", title="Renamed", embed_url=TABLEAU)
        db_session.refresh(item)
        assert (item.title, item.embed_type, item.embed_url) == ("Renamed", "tableau", TABLEAU)
        post(action="hide")
        db_session.refresh(item)
        assert item.is_active is False
        post(action="show")
        db_session.refresh(item)
        assert item.is_active is True
        post(action="remove")
        db_session.refresh(item)
        assert item.page_slot is None

    def test_the_dialog_can_read_what_the_original_api_serves(self, logged_in_sm_client, db_session, monkeypatch):
        db_session.add(_row(title="Have it"))
        db_session.commit()
        monkeypatch.setattr(
            embeds,
            "fetch_original_embeds",
            lambda embed_type: [
                {"Order": 1, "TitleEn": "Have it", "EmbedCode": f'<iframe src="{POWERBI}"></iframe>'},
                {"Order": 2, "TitleEn": "New one", "EmbedCode": f'<iframe src="{TABLEAU}"></iframe>'},
                {"Order": 3, "TitleEn": "Odd", "EmbedCode": '<iframe src="https://example.com/a"></iframe>'},
            ],
        )
        response = logged_in_sm_client.get("/admin/fdrs-tools/embeds/original?embed_type=OCAC")
        assert response.status_code == 200
        items = response.get_json()["items"]
        assert [(i["title"], i["usable"], i["in_databank"]) for i in items] == [
            ("Have it", True, True),
            ("New one", True, False),
            ("Odd", False, False),
        ]

    def test_the_dialog_gets_a_readable_error_when_the_original_api_is_down(self, logged_in_sm_client, monkeypatch):
        def boom(embed_type):
            raise embeds.OriginalApiError("The original data API could not be reached.")

        monkeypatch.setattr(embeds, "fetch_original_embeds", boom)
        payload = logged_in_sm_client.get("/admin/fdrs-tools/embeds/original?embed_type=BOCA").get_json()
        assert payload["items"] == []
        assert "could not be reached" in payload["error"]

    def test_the_preview_refuses_an_unknown_type(self, logged_in_sm_client):
        assert logged_in_sm_client.get("/admin/fdrs-tools/embeds/original?embed_type=NOPE").status_code == 400

    def test_the_preview_refuses_anonymous_users(self, client):
        assert client.get("/admin/fdrs-tools/embeds/original?embed_type=OCAC").status_code in (302, 401, 403)

    def test_the_switch_and_the_plugin_visuals_are_on_the_page(self, logged_in_sm_client, db_session, monkeypatch, one_visual):
        from app.utils.indicators import data_quality_constants

        template = create_test_template(db_session, name="FDRS embeds switch template")
        monkeypatch.setattr(data_quality_constants, "FDRS_TEMPLATE_ID", template.id)
        db_session.add(_row(page_slot="ocac"))
        db_session.commit()
        body = logged_in_sm_client.get("/admin/fdrs-tools").get_data(as_text=True)
        # Two columns per page: Databank and Original API, each with its own switch button.
        assert body.count("<div data-fdrs-original-list") == 5
        assert 'name="source" value="databank"' in body
        assert 'name="source" value="original"' in body
        assert "Live on the website" in body
        # Pages without an embed cannot be switched to Databank, and offer the plugin visual to create.
        assert "Website uses" in body
        assert "Databank needs an embed first." in body
        assert 'value="create_visual"' in body
        assert "Support flow" in body

    def test_set_source_route(self, logged_in_sm_client, db_session):
        db_session.add(_row(page_slot="ocac"))
        db_session.commit()
        post = lambda embed_type, source: logged_in_sm_client.post(  # noqa: E731
            "/admin/fdrs-tools/embeds", data={"action": "set_source", "embed_type": embed_type, "source": source}
        )
        assert post("OCAC", "databank").status_code == 302
        assert _status("OCAC")["serving"] == "databank"
        post("BOCA", "databank")  # no embed: refused
        assert _status("BOCA")["choice"] == "original"
        post("OCAC", "original")
        assert _status("OCAC")["serving"] == "original"

    def test_create_visual_route(self, logged_in_sm_client, db_session, one_visual):
        response = logged_in_sm_client.post(
            "/admin/fdrs-tools/embeds",
            base_url="https://localhost",
            data={"action": "create_visual", "embed_type": "OCAC", "visual_id": "upr.support_flow"},
        )
        assert response.status_code == 302
        item = EmbedContent.query.one()
        assert (item.page_slot, item.embed_type, item.embed_url) == ("ocac", "databank", VISUAL_URL)

    def test_unknown_type_is_refused(self, logged_in_sm_client, db_session):
        response = logged_in_sm_client.post(
            "/admin/fdrs-tools/embeds", data={"action": "create", "embed_type": "NOPE", "title": "x"}
        )
        assert response.status_code == 302
        assert EmbedContent.query.count() == 0

    def test_set_up_missing_copies_only_the_types_that_have_no_embed(self, logged_in_sm_client, db_session, monkeypatch):
        db_session.add(_row(page_slot="unified_planning"))
        db_session.commit()
        asked = []

        def fake_fetch(embed_type):
            asked.append(embed_type)
            if embed_type == "OCAC":
                return [{"TitleEn": "OCAC", "EmbedCode": f'<iframe src="{POWERBI}&o=1"></iframe>'}]
            return []

        monkeypatch.setattr(embeds, "fetch_original_embeds", fake_fetch)
        logged_in_sm_client.post("/admin/fdrs-tools/embeds", data={"action": "import_missing"})
        assert "UNIFIED-PLANNING" not in asked
        assert set(asked) == {"OVERVIEW-INTERNATIONAL", "GLOBAL-INITIATIVES", "OCAC", "BOCA"}
        assert EmbedContent.query.filter_by(page_slot="ocac").count() == 1
