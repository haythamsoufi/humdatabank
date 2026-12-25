"""Unit tests for FormTemplateAIService (AI form-builder assistant).

Covers: canonical schema -> models (create_template), edit operations
(apply_edits), skip-logic/validation rule normalization, draft-only and
RBAC safety invariants, translations, and draft discard.
"""

import json
import uuid
from unittest.mock import patch

import pytest

from app.models import (
    FormItem,
    FormPage,
    FormSection,
    FormTemplate,
    FormTemplateVersion,
    IndicatorBank,
)
from app.services.forms.template_ai_service import (
    FormTemplateAIError,
    FormTemplateAIService,
)

from tests.factories import (
    create_test_item,
    create_test_section,
    create_test_template,
    create_test_user,
)


AUTHZ = "app.services.organization.authorization_service.AuthorizationService"


@pytest.fixture
def service():
    return FormTemplateAIService()


@pytest.fixture
def user(db_session):
    return create_test_user(db_session)


@pytest.fixture
def grant_all_rbac():
    """Allow every RBAC permission + template access for the duration of a test."""
    with patch(f"{AUTHZ}.has_rbac_permission", return_value=True), \
         patch(f"{AUTHZ}.check_template_access", return_value=True):
        yield


def _make_indicator_bank(db_session):
    bank = IndicatorBank(
        name=f"AI Test Indicator {uuid.uuid4().hex[:8]}",
        definition="Test indicator",
        type="number",
        unit="People",
    )
    db_session.add(bank)
    db_session.flush()
    return bank


def _draft_template(db_session, **kwargs):
    """Template whose only version is a draft (so item/section ids are stable)."""
    return create_test_template(db_session, status="draft", **kwargs)


# ---------------------------------------------------------------------------
# create_template
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCreateTemplate:
    def test_creates_template_with_draft_version_and_structure(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        schema = {
            "name": "AI Health Form",
            "description": "Created by the assistant",
            "sections": [
                {
                    "ref": "s_main",
                    "name": "Main Section",
                    "items": [
                        {"ref": "q_text", "item_type": "question", "question_type": "text",
                         "label": "Programme name", "is_required": True},
                        {"item_type": "question", "question_type": "single_choice",
                         "label": "Sector", "options": ["Health", "WASH"]},
                        {"ref": "i_reached", "item_type": "indicator",
                         "label": "People reached", "indicator_bank_id": bank.id},
                        {"item_type": "document_field", "label": "Budget document",
                         "max_documents": 2},
                    ],
                },
            ],
        }

        result = service.create_template(schema, user)

        assert result["version_status"] == "draft"
        assert result["sections_created"] == 1
        assert result["items_created"] == 4
        assert result["warnings"] == []
        assert "edit_url" in result and str(result["template_id"]) in result["edit_url"]

        template = db_session.get(FormTemplate, result["template_id"])
        assert template is not None
        # Safety invariant: AI never publishes.
        assert template.published_version_id is None

        draft = db_session.get(FormTemplateVersion, result["version_id"])
        assert draft.status == "draft"
        assert draft.name == "AI Health Form"

        sections = FormSection.query.filter_by(version_id=draft.id, archived=False).all()
        assert len(sections) == 1
        items = (
            FormItem.query.filter_by(version_id=draft.id, archived=False)
            .order_by(FormItem.order)
            .all()
        )
        assert len(items) == 4
        assert items[0].type == "text"
        assert items[0].config["is_required"] is True
        assert items[1].options_json == ["Health", "WASH"]
        assert items[2].indicator_bank_id == bank.id
        assert items[2].unit == "People"
        assert items[3].is_document_field
        assert items[3].config["max_documents"] == 2

        # Ref map echoes created ids.
        assert result["refs"]["s_main"]["type"] == "section"
        assert result["refs"]["q_text"]["id"] == items[0].id
        assert result["refs"]["i_reached"]["id"] == items[2].id

        # Change log appended to the draft comment.
        assert "[AI " in (draft.comment or "")

    def test_layout_column_width_and_break_after_applied_on_create(
        self, db_session, app, service, user, grant_all_rbac
    ):
        """AI-created items can opt into the same 12-column layout grid the manual
        form builder UI exposes (item modal's 'Width' dropdown + 'Force new row'
        checkbox), instead of always defaulting every field to full width."""
        schema = {
            "name": "AI Layout Form",
            "sections": [
                {
                    "name": "Main Section",
                    "items": [
                        {"item_type": "question", "question_type": "text",
                         "label": "First name", "layout_column_width": 6},
                        {"item_type": "question", "question_type": "text",
                         "label": "Last name", "layout_column_width": 6,
                         "layout_break_after": True},
                        {"item_type": "question", "question_type": "textarea",
                         "label": "Notes"},
                    ],
                },
            ],
        }

        result = service.create_template(schema, user)

        draft = db_session.get(FormTemplateVersion, result["version_id"])
        items = (
            FormItem.query.filter_by(version_id=draft.id, archived=False)
            .order_by(FormItem.order)
            .all()
        )
        assert items[0].layout_column_width == 6
        assert items[0].layout_break_after is False
        assert items[1].layout_column_width == 6
        assert items[1].layout_break_after is True
        # Not specified -> keeps the model's full-width default.
        assert items[2].layout_column_width == 12
        assert items[2].layout_break_after is False

    def test_requires_create_permission(self, db_session, app, service, user):
        with patch(f"{AUTHZ}.has_rbac_permission", return_value=False):
            with pytest.raises(FormTemplateAIError, match="admin.templates.create"):
                service.create_template({"name": "Nope", "sections": []}, user)

    def test_requires_authenticated_user(self, db_session, app, service):
        with pytest.raises(FormTemplateAIError, match="Authentication required"):
            service.create_template({"name": "Nope", "sections": []}, None)

    def test_name_is_required(self, db_session, app, service, user, grant_all_rbac):
        with pytest.raises(FormTemplateAIError, match="'name' is required"):
            service.create_template({"sections": []}, user)

    def test_invalid_question_type_rolls_back(
        self, db_session, app, service, user, grant_all_rbac
    ):
        before = db_session.query(FormTemplate).count()
        schema = {
            "name": "Broken",
            "sections": [
                {"name": "S", "items": [
                    {"item_type": "question", "question_type": "not_a_type", "label": "Q"}
                ]}
            ],
        }
        with pytest.raises(FormTemplateAIError, match="invalid question_type"):
            service.create_template(schema, user)
        assert db_session.query(FormTemplate).count() == before

    def test_choice_question_without_options_warns(
        self, db_session, app, service, user, grant_all_rbac
    ):
        schema = {
            "name": "Choices",
            "sections": [
                {"name": "S", "items": [
                    {"item_type": "question", "question_type": "single_choice", "label": "Pick"}
                ]}
            ],
        }
        result = service.create_template(schema, user)
        assert any("without options" in w for w in result["warnings"])

    def test_unresolved_indicator_creates_item_with_warning(
        self, db_session, app, service, user, grant_all_rbac
    ):
        schema = {
            "name": "Indicators",
            "sections": [
                {"name": "S", "items": [
                    {"item_type": "indicator", "label": "Mystery", "indicator_bank_id": 99999999}
                ]}
            ],
        }
        result = service.create_template(schema, user)
        assert any("search_indicator_bank" in w for w in result["warnings"])
        item = FormItem.query.filter_by(version_id=result["version_id"]).first()
        assert item.indicator_bank_id is None
        assert item.item_type == "number"

    def test_pages_enable_pagination(self, db_session, app, service, user, grant_all_rbac):
        schema = {
            "name": "Paged",
            "pages": [{"ref": "p1", "name": "Page One"}],
            "sections": [{"name": "S", "page_ref": "p1", "items": []}],
        }
        result = service.create_template(schema, user)
        draft = db_session.get(FormTemplateVersion, result["version_id"])
        assert draft.is_paginated is True
        page = FormPage.query.filter_by(version_id=draft.id).first()
        section = FormSection.query.filter_by(version_id=draft.id).first()
        assert section.page_id == page.id

    def test_duplicate_refs_rejected(self, db_session, app, service, user, grant_all_rbac):
        schema = {
            "name": "Dups",
            "sections": [
                {"ref": "x", "name": "A", "items": []},
                {"ref": "x", "name": "B", "items": []},
            ],
        }
        with pytest.raises(FormTemplateAIError, match="Duplicate ref"):
            service.create_template(schema, user)

    def test_repeat_section_config(self, db_session, app, service, user, grant_all_rbac):
        schema = {
            "name": "Repeats",
            "sections": [
                {"name": "Activities", "section_type": "repeat", "max_entries": 5, "items": []}
            ],
        }
        result = service.create_template(schema, user)
        section = FormSection.query.filter_by(version_id=result["version_id"]).first()
        assert section.section_type == "repeat"
        assert section.max_entries == 5

    def test_matrix_item_manual_rows(self, db_session, app, service, user, grant_all_rbac):
        schema = {
            "name": "Matrices",
            "sections": [
                {"name": "S", "items": [
                    {
                        "item_type": "matrix",
                        "label": "Staff by region",
                        "matrix_config": {
                            "row_mode": "manual",
                            "rows": ["North", "South"],
                            "columns": [{"name": "Staff", "type": "number"}],
                        },
                    }
                ]}
            ],
        }
        result = service.create_template(schema, user)
        item = FormItem.query.filter_by(version_id=result["version_id"]).first()
        mc = item.config["matrix_config"]
        assert mc["row_mode"] == "manual"
        assert mc["rows"] == [{"text": "North"}, {"text": "South"}]
        # Legacy "number" is normalized to the explicit "number_whole" type.
        assert mc["columns"] == [{"name": "Staff", "type": "number_whole"}]
        assert mc["sticky_column_headers"] is False

    def test_matrix_runtime_column_flags_are_kept(
        self, db_session, app, service, user, grant_all_rbac
    ):
        schema = {
            "name": "Matrix flags",
            "sections": [
                {"name": "S", "items": [
                    {
                        "item_type": "matrix",
                        "label": "Activation table",
                        "matrix_config": {
                            "row_mode": "manual",
                            "rows": ["Yes"],
                            "columns": [
                                {"name": "yes", "type": "tick", "exclusive_group": "yes_no"},
                                {"name": "cost", "type": "number_decimal", "include_in_row_total": False},
                                {"name": "pct", "type": "number_decimal", "total_must_equal": 100},
                            ],
                        },
                    }
                ]}
            ],
        }
        result = service.create_template(schema, user)
        item = FormItem.query.filter_by(version_id=result["version_id"]).first()
        cols = {col["name"]: col for col in item.config["matrix_config"]["columns"]}
        assert cols["yes"]["exclusive_group"] == "yes_no"
        assert cols["cost"]["include_in_row_total"] is False
        assert cols["pct"]["total_must_equal"] == 100

    def test_matrix_column_name_translations_preserved(
        self, db_session, app, service, user, grant_all_rbac
    ):
        schema = {
            "name": "Matrix labels",
            "sections": [
                {"name": "S", "items": [
                    {
                        "item_type": "matrix",
                        "label": "PNS staff contributions",
                        "matrix_config": {
                            "row_mode": "list_library",
                            "lookup_list_id": "national_society",
                            "list_display_column": "name",
                            "rows": [],
                            "columns": [
                                {
                                    "name": "intl_delegates_hns",
                                    "type": "number",
                                    "name_translations": {
                                        "en": "# of international delegates integrated with the HNS",
                                    },
                                },
                                {
                                    "name": "intl_delegates_ifrc",
                                    "type": "number",
                                    "label": "Delegates with IFRC",
                                },
                            ],
                            "show_row_totals": False,
                            "show_column_totals": False,
                        },
                    }
                ]}
            ],
        }
        result = service.create_template(schema, user)
        item = FormItem.query.filter_by(version_id=result["version_id"]).first()
        cols = item.config["matrix_config"]["columns"]
        assert cols[0]["name_translations"]["en"].startswith("# of international")
        assert cols[1]["name_translations"]["en"] == "Delegates with IFRC"

    def test_matrix_requires_columns(self, db_session, app, service, user, grant_all_rbac):
        schema = {
            "name": "Bad Matrix",
            "sections": [
                {"name": "S", "items": [
                    {"item_type": "matrix", "label": "M",
                     "matrix_config": {"row_mode": "manual", "rows": ["A"]}}
                ]}
            ],
        }
        with pytest.raises(FormTemplateAIError, match="at least one column"):
            service.create_template(schema, user)

# ---------------------------------------------------------------------------
# apply_edits
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestApplyEdits:
    def test_add_section_to_draft_only_template(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = _draft_template(db_session)
        result = service.apply_edits(
            template.id,
            [{"op": "add_section", "section": {
                "name": "WASH", "items": [
                    {"item_type": "question", "question_type": "number", "label": "Wells built"}
                ]}}],
            user,
        )
        assert result["version_status"] == "draft"
        assert any("WASH" in c for c in result["changes"])
        section = FormSection.query.filter_by(
            version_id=result["version_id"], name="WASH"
        ).first()
        assert section is not None
        assert FormItem.query.filter_by(section_id=section.id).count() == 1

    def test_editing_published_template_creates_draft_and_keeps_published_intact(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = create_test_template(db_session)  # published v1
        published_id = template.published_version_id
        section = create_test_section(db_session, template, name="Existing")
        create_test_item(
            db_session, section, template, item_type="question", label="Q1", type="text"
        )

        result = service.apply_edits(
            template.id,
            [{"op": "add_section", "section": {"name": "New AI Section", "items": []}}],
            user,
        )

        # A draft was created; the published version was not modified.
        assert result["version_id"] != published_id
        draft = db_session.get(FormTemplateVersion, result["version_id"])
        assert draft.status == "draft"
        db_session.refresh(template)
        assert template.published_version_id == published_id
        published_sections = {
            s.name for s in FormSection.query.filter_by(version_id=published_id).all()
        }
        assert "New AI Section" not in published_sections
        draft_sections = {
            s.name for s in FormSection.query.filter_by(version_id=draft.id).all()
        }
        assert "New AI Section" in draft_sections

    def test_add_item_with_published_section_id_maps_to_draft(
        self, db_session, app, service, user, grant_all_rbac
    ):
        """AI often reads published section ids, then edit creates a draft with new ids."""
        template = create_test_template(db_session)
        published_id = template.published_version_id
        section = create_test_section(db_session, template, name="Funding")
        create_test_item(
            db_session, section, template, item_type="question", label="Existing Q", type="text"
        )
        read = service.get_full_structure(template.id, user)
        assert read["version_id"] == published_id
        published_section_id = read["sections"][0]["id"]

        result = service.apply_edits(
            template.id,
            [{
                "op": "add_item",
                "section_id": published_section_id,
                "item": {
                    "item_type": "matrix",
                    "label": "PNS staff contributions",
                    "matrix_config": {
                        "row_mode": "list_library",
                        "lookup_list_id": "national_society",
                        "list_display_column": "name",
                        "rows": [],
                        "columns": [
                            {
                                "name": "intl_delegates_hns",
                                "type": "number",
                                "name_translations": {
                                    "en": "# of international delegates integrated with the HNS",
                                },
                            },
                        ],
                        "show_row_totals": False,
                        "show_column_totals": False,
                    },
                },
            }],
            user,
        )

        assert result["version_id"] != published_id
        draft_section = FormSection.query.filter_by(
            version_id=result["version_id"], name="Funding"
        ).first()
        assert draft_section is not None
        matrix = FormItem.query.filter_by(
            section_id=draft_section.id, label="PNS staff contributions"
        ).first()
        assert matrix is not None
        cols = matrix.config["matrix_config"]["columns"]
        assert cols[0]["name_translations"]["en"].startswith("# of international")

    def test_update_item_with_published_section_id_maps_to_draft(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = create_test_template(db_session)
        published_id = template.published_version_id
        section = create_test_section(db_session, template, name="Funding")
        item = create_test_item(
            db_session, section, template, item_type="question", label="Old label", type="text"
        )
        read = service.get_full_structure(template.id, user)
        published_item_id = read["sections"][0]["items"][0]["id"]

        result = service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": published_item_id, "label": "New label"}],
            user,
        )

        draft_item = FormItem.query.filter_by(
            version_id=result["version_id"], label="New label"
        ).first()
        assert draft_item is not None
        assert draft_item.id != item.id

    def test_update_item_required_flag_and_label(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        item = create_test_item(
            db_session, section, template, item_type="question", label="Old", type="text"
        )

        result = service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": item.id, "label": "New label", "is_required": True}],
            user,
        )

        db_session.refresh(item)
        assert item.label == "New label"
        assert item.config["is_required"] is True
        assert any("New label" in c for c in result["changes"])

    def test_update_item_layout_column_width_and_break_after(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        item = create_test_item(
            db_session, section, template, item_type="question", label="Field", type="text"
        )
        assert item.layout_column_width == 12
        assert item.layout_break_after is False

        result = service.apply_edits(
            template.id,
            [{
                "op": "update_item",
                "item_id": item.id,
                "layout_column_width": 4,
                "layout_break_after": True,
            }],
            user,
        )

        db_session.refresh(item)
        assert item.layout_column_width == 4
        assert item.layout_break_after is True
        assert any("layout_column_width" in c for c in result["changes"])
        assert any("layout_break_after" in c for c in result["changes"])

    def test_update_item_clears_stale_options_when_leaving_choice_type(
        self, db_session, app, service, user, grant_all_rbac
    ):
        """Regression: changing question_type away from single_choice/
        multiple_choice without also supplying new options must not leave the
        old options_json/options_translations behind as stale, hidden data."""
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        item = create_test_item(
            db_session, section, template, item_type="question", type="single_choice",
            label="Sector", options_json=["Health", "WASH"],
            options_translations=[{"option_text": "Health", "translations": {"fr": "Santé"}}],
        )

        result = service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": item.id, "question_type": "text"}],
            user,
        )

        db_session.refresh(item)
        assert item.type == "text"
        assert item.options_json is None
        assert item.options_translations is None
        assert any("cleared stale options" in c for c in result["changes"])

    def test_update_item_clears_stale_lookup_list_when_leaving_choice_type(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        item = create_test_item(
            db_session, section, template, item_type="question", type="single_choice",
            label="Country", lookup_list_id="country_map", list_display_column="name",
        )

        service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": item.id, "question_type": "number"}],
            user,
        )

        db_session.refresh(item)
        assert item.lookup_list_id is None
        assert item.list_display_column is None

    def test_update_item_keeps_options_when_staying_a_choice_type(
        self, db_session, app, service, user, grant_all_rbac
    ):
        """Switching single_choice <-> multiple_choice must not wipe options."""
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        item = create_test_item(
            db_session, section, template, item_type="question", type="single_choice",
            label="Sector", options_json=["Health", "WASH"],
        )

        service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": item.id, "question_type": "multiple_choice"}],
            user,
        )

        db_session.refresh(item)
        assert item.type == "multiple_choice"
        assert item.options_json == ["Health", "WASH"]

    def test_update_item_ignored_new_options_dont_resurrect_after_type_change(
        self, db_session, app, service, user, grant_all_rbac
    ):
        """When the op *also* supplies new options alongside a switch to a
        non-choice type, _apply_question_options ignores those (existing
        behavior — options don't apply to e.g. 'text'), and the stale old
        options must still end up cleared, not left behind."""
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        item = create_test_item(
            db_session, section, template, item_type="question", type="single_choice",
            label="Sector", options_json=["Health", "WASH"],
        )

        service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": item.id, "question_type": "text", "options": ["A", "B"]}],
            user,
        )

        db_session.refresh(item)
        assert item.type == "text"
        assert item.options_json is None

    def test_remove_item_without_data_deletes_row(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        item = create_test_item(
            db_session, section, template, item_type="question", label="Doomed", type="text"
        )
        item_id = item.id

        service.apply_edits(
            template.id, [{"op": "remove_item", "item_id": item_id}], user
        )
        assert db_session.get(FormItem, item_id) is None

    def test_unknown_operation_rejected(self, db_session, app, service, user, grant_all_rbac):
        template = _draft_template(db_session)
        with pytest.raises(FormTemplateAIError, match="unknown op"):
            service.apply_edits(template.id, [{"op": "publish_template"}], user)

    def test_operations_must_be_non_empty(self, db_session, app, service, user, grant_all_rbac):
        template = _draft_template(db_session)
        with pytest.raises(FormTemplateAIError, match="non-empty list"):
            service.apply_edits(template.id, [], user)

    def test_requires_edit_permission(self, db_session, app, service, user):
        template = _draft_template(db_session)
        with patch(f"{AUTHZ}.has_rbac_permission", return_value=False):
            with pytest.raises(FormTemplateAIError, match="admin.templates.edit"):
                service.apply_edits(
                    template.id, [{"op": "add_section", "section": {"name": "X"}}], user
                )

    def test_requires_template_access(self, db_session, app, service, user):
        template = _draft_template(db_session)
        with patch(f"{AUTHZ}.has_rbac_permission", return_value=True), \
             patch(f"{AUTHZ}.check_template_access", return_value=False):
            with pytest.raises(FormTemplateAIError, match="access"):
                service.apply_edits(
                    template.id, [{"op": "add_section", "section": {"name": "X"}}], user
                )

    def test_template_not_found(self, db_session, app, service, user, grant_all_rbac):
        with pytest.raises(FormTemplateAIError, match="not found"):
            service.apply_edits(99999999, [{"op": "add_section", "section": {"name": "X"}}], user)

    def test_refs_resolve_across_operations(
        self, db_session, app, service, user, grant_all_rbac
    ):
        """A section/item created in one op can be referenced by later ops in the same call."""
        template = _draft_template(db_session)
        result = service.apply_edits(
            template.id,
            [
                {"op": "add_section", "section": {"ref": "s1", "name": "Sec", "items": [
                    {"ref": "q_yes", "item_type": "question", "question_type": "yesno",
                     "label": "Has activities?"},
                ]}},
                {"op": "add_item", "section_ref": "s1", "item": {
                    "ref": "q_detail", "item_type": "question", "question_type": "text",
                    "label": "Describe activities",
                }},
                {"op": "set_relevance", "item_ref": "q_detail", "rule": {
                    "logic": "AND",
                    "conditions": [{"item": "q_yes", "condition_type": "is_yes"}],
                }},
            ],
            user,
        )

        detail_id = result["refs"]["q_detail"]["id"]
        yes_id = result["refs"]["q_yes"]["id"]
        detail = db_session.get(FormItem, detail_id)
        rule = json.loads(detail.relevance_condition)
        assert rule["logic"] == "AND"
        assert rule["conditions"] == [
            {"item_id": str(yes_id), "condition_type": "is_yes", "value": ""}
        ]


# ---------------------------------------------------------------------------
# Skip logic / validation rules (phase 2)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestRules:
    @pytest.fixture
    def template_with_items(self, db_session, app):
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version)
        number_a = create_test_item(
            db_session, section, template, item_type="question",
            label="People reached", type="number", order=1,
        )
        number_b = create_test_item(
            db_session, section, template, item_type="question",
            label="People targeted", type="number", order=2,
        )
        yesno = create_test_item(
            db_session, section, template, item_type="question",
            label="Active?", type="yesno", order=3,
        )
        return template, section, number_a, number_b, yesno

    def test_invalid_condition_type_for_target_rejected(
        self, db_session, app, service, user, grant_all_rbac, template_with_items
    ):
        template, _section, _a, _b, yesno = template_with_items
        with pytest.raises(FormTemplateAIError, match="not valid"):
            service.apply_edits(
                template.id,
                [{"op": "set_relevance", "item_id": yesno.id, "rule": {
                    "conditions": [{"item": yesno.id, "condition_type": "contains", "value": "x"}],
                }}],
                user,
            )

    def test_validation_rule_requires_message(
        self, db_session, app, service, user, grant_all_rbac, template_with_items
    ):
        template, _section, number_a, number_b, _y = template_with_items
        with pytest.raises(FormTemplateAIError, match="validation_message"):
            service.apply_edits(
                template.id,
                [{"op": "set_validation", "item_id": number_a.id, "rule": {
                    "conditions": [{
                        "item": number_a.id,
                        "condition_type": "less_than_or_equal_to",
                        "value_item": number_b.id,
                    }],
                }}],
                user,
            )

    def test_field_to_field_validation_with_message(
        self, db_session, app, service, user, grant_all_rbac, template_with_items
    ):
        template, _section, number_a, number_b, _y = template_with_items
        service.apply_edits(
            template.id,
            [{"op": "set_validation", "item_id": number_a.id,
              "message": "People reached must not exceed people targeted.",
              "rule": {
                  "conditions": [{
                      "item": number_a.id,
                      "condition_type": "less_than_or_equal_to",
                      "value_item": number_b.id,
                  }],
              }}],
            user,
        )
        db_session.refresh(number_a)
        rule = json.loads(number_a.validation_condition)
        assert rule["conditions"][0]["value_field_id"] == number_b.id
        assert "value" not in rule["conditions"][0]
        assert number_a.validation_message == "People reached must not exceed people targeted."

    def test_clearing_relevance(self, db_session, app, service, user, grant_all_rbac, template_with_items):
        template, _section, number_a, _b, yesno = template_with_items
        number_a.relevance_condition = json.dumps(
            {"logic": "AND", "conditions": [
                {"item_id": str(yesno.id), "condition_type": "is_yes", "value": ""}
            ]}
        )
        db_session.commit()

        result = service.apply_edits(
            template.id,
            [{"op": "set_relevance", "item_id": number_a.id, "rule": None}],
            user,
        )
        db_session.refresh(number_a)
        assert number_a.relevance_condition is None
        assert any("Cleared skip logic" in c for c in result["changes"])

    def test_rule_value_required_for_valued_conditions(
        self, db_session, app, service, user, grant_all_rbac, template_with_items
    ):
        template, _section, number_a, _b, _y = template_with_items
        with pytest.raises(FormTemplateAIError, match="requires a 'value'"):
            service.apply_edits(
                template.id,
                [{"op": "set_relevance", "item_id": number_a.id, "rule": {
                    "conditions": [{"item": number_a.id, "condition_type": "greater_than"}],
                }}],
                user,
            )


# ---------------------------------------------------------------------------
# get_full_structure
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestGetFullStructure:
    def test_returns_sections_and_items(self, db_session, app, service, user, grant_all_rbac):
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version, name="Sec A")
        create_test_item(
            db_session, section, template, item_type="question",
            label="Q1", type="text", order=1,
        )

        result = service.get_full_structure(template.id, user)

        assert result["template_id"] == template.id
        assert result["version_status"] == "draft"
        assert len(result["sections"]) == 1
        assert result["sections"][0]["name"] == "Sec A"
        assert result["sections"][0]["items"][0]["label"] == "Q1"
        assert result["sections"][0]["items"][0]["question_type"] == "text"

    def test_prefers_draft_over_published(self, db_session, app, service, user, grant_all_rbac):
        template = create_test_template(db_session)  # published
        draft = FormTemplateVersion(
            template_id=template.id, version_number=2, status="draft", name="Draft v2"
        )
        db_session.add(draft)
        db_session.commit()

        result = service.get_full_structure(template.id, user)
        assert result["version_id"] == draft.id
        assert result["version_status"] == "draft"

    def test_requires_view_permission(self, db_session, app, service, user):
        template = _draft_template(db_session)
        with patch(f"{AUTHZ}.has_rbac_permission", return_value=False):
            with pytest.raises(FormTemplateAIError, match="admin.templates.view"):
                service.get_full_structure(template.id, user)


# ---------------------------------------------------------------------------
# translate_template (phase 3)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestTranslateTemplate:
    def test_rejects_unsupported_language(self, db_session, app, service, user, grant_all_rbac):
        app.config["SUPPORTED_LANGUAGES"] = ["en", "fr"]
        template = _draft_template(db_session)
        with pytest.raises(FormTemplateAIError, match="not enabled"):
            service.translate_template(template.id, ["de"], user)

    def test_requires_non_english_target(self, db_session, app, service, user, grant_all_rbac):
        app.config["SUPPORTED_LANGUAGES"] = ["en", "fr"]
        template = _draft_template(db_session)
        with pytest.raises(FormTemplateAIError, match="non-English"):
            service.translate_template(template.id, ["en"], user)

    def test_translates_labels_and_section_names(
        self, db_session, app, service, user, grant_all_rbac
    ):
        app.config["SUPPORTED_LANGUAGES"] = ["en", "fr"]
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version, name="Health")
        item = create_test_item(
            db_session, section, template, item_type="question",
            label="Programme name", type="text",
        )

        class FakeTranslator:
            def translate_batch(self, texts, target, source="en"):
                return [f"[fr] {t}" for t in texts]

        with patch(
            "app.services.translation.auto_translator.get_auto_translator",
            return_value=FakeTranslator(),
        ):
            result = service.translate_template(template.id, ["fr"], user)

        assert result["translated"] > 0
        assert result["failed"] == 0
        assert result["warnings"] == []
        db_session.refresh(item)
        db_session.refresh(section)
        assert item.label_translations["fr"] == "[fr] Programme name"
        assert section.name_translations["fr"] == "[fr] Health"

    def test_untranslated_scope_skips_existing(
        self, db_session, app, service, user, grant_all_rbac
    ):
        app.config["SUPPORTED_LANGUAGES"] = ["en", "fr"]
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version, name="Health")
        section.name_translations = {"fr": "Santé (manual)"}
        db_session.commit()

        class FakeTranslator:
            def translate_batch(self, texts, target, source="en"):
                return [f"[fr] {t}" for t in texts]

        with patch(
            "app.services.translation.auto_translator.get_auto_translator",
            return_value=FakeTranslator(),
        ):
            result = service.translate_template(template.id, ["fr"], user, scope="untranslated")

        db_session.refresh(section)
        assert section.name_translations["fr"] == "Santé (manual)"
        assert result["skipped_existing"] >= 1

    def test_translates_manual_choice_options(
        self, db_session, app, service, user, grant_all_rbac
    ):
        app.config["SUPPORTED_LANGUAGES"] = ["en", "fr"]
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version, name="Health")
        item = create_test_item(
            db_session, section, template, item_type="question", type="single_choice",
            label="Sector", options_json=["Health", "WASH"],
        )

        class FakeTranslator:
            def translate_batch(self, texts, target, source="en"):
                return [f"[fr] {t}" for t in texts]

        with patch(
            "app.services.translation.auto_translator.get_auto_translator",
            return_value=FakeTranslator(),
        ):
            result = service.translate_template(template.id, ["fr"], user)

        assert result["failed"] == 0
        db_session.refresh(item)
        by_text = {e["option_text"]: e["translations"] for e in item.options_translations}
        assert by_text["Health"]["fr"] == "[fr] Health"
        assert by_text["WASH"]["fr"] == "[fr] WASH"

    def test_batches_translation_calls_per_language_not_per_string(
        self, db_session, app, service, user, grant_all_rbac
    ):
        """Regression: translate_template used to call the translator once per
        (string, language) pair — a template with many items/sections made one
        network round-trip per string. It must now issue exactly one
        translate_batch() call per target language for the whole template."""
        app.config["SUPPORTED_LANGUAGES"] = ["en", "fr", "es"]
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version, name="Health")
        for i in range(5):
            create_test_item(
                db_session, section, template, item_type="question", type="text",
                label=f"Question {i}",
            )

        calls = []

        class FakeTranslator:
            def translate_batch(self, texts, target, source="en"):
                calls.append((target, list(texts)))
                return [f"[{target}] {t}" for t in texts]

        with patch(
            "app.services.translation.auto_translator.get_auto_translator",
            return_value=FakeTranslator(),
        ):
            result = service.translate_template(template.id, ["fr", "es"], user)

        assert result["failed"] == 0
        # Exactly one batch call per target language, regardless of item count.
        assert len(calls) == 2
        from config.config import Config as _Config

        expected_targets = {_Config.LANGUAGE_MODEL_KEY.get(c) or c for c in ("fr", "es")}
        assert {c[0] for c in calls} == expected_targets
        for _target, texts in calls:
            # template name + description + section name + 5 item labels, deduped.
            assert len(texts) == 8

    def test_item_limit_truncation_adds_warning(
        self, db_session, app, service, user, grant_all_rbac
    ):
        app.config["SUPPORTED_LANGUAGES"] = ["en", "fr"]
        app.config["AI_FORM_TEMPLATE_TRANSLATE_MAX_ITEMS"] = 2
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version, name="Health")
        for i in range(4):
            create_test_item(
                db_session, section, template, item_type="question", type="text",
                label=f"Question {i}",
            )

        class FakeTranslator:
            def translate_batch(self, texts, target, source="en"):
                return [f"[fr] {t}" for t in texts]

        with patch(
            "app.services.translation.auto_translator.get_auto_translator",
            return_value=FakeTranslator(),
        ):
            result = service.translate_template(template.id, ["fr"], user)

        assert any("Only the first 2 of 4" in w for w in result["warnings"])


# ---------------------------------------------------------------------------
# discard_draft (phase 7)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestDiscardDraft:
    def test_discards_draft_keeps_published(self, db_session, app, service, user, grant_all_rbac):
        template = create_test_template(db_session)  # published v1
        published_id = template.published_version_id
        draft = FormTemplateVersion(
            template_id=template.id, version_number=2, status="draft", name="Draft v2"
        )
        db_session.add(draft)
        db_session.flush()
        section = FormSection(
            template_id=template.id, version_id=draft.id, name="Draft Sec", order=1
        )
        db_session.add(section)
        db_session.commit()
        draft_id = draft.id

        result = service.discard_draft(template.id, user)

        assert result["discarded_version_id"] == draft_id
        assert db_session.get(FormTemplateVersion, draft_id) is None
        assert FormSection.query.filter_by(version_id=draft_id).count() == 0
        db_session.refresh(template)
        assert template.published_version_id == published_id

    def test_refuses_to_discard_only_version(self, db_session, app, service, user, grant_all_rbac):
        template = _draft_template(db_session)
        with pytest.raises(FormTemplateAIError, match="only version"):
            service.discard_draft(template.id, user)

    def test_no_draft_to_discard(self, db_session, app, service, user, grant_all_rbac):
        template = create_test_template(db_session)  # published only
        with pytest.raises(FormTemplateAIError, match="no draft"):
            service.discard_draft(template.id, user)


@pytest.mark.unit
class TestIndicatorLinkBinding:
    """item_type is the data type; the standard-indicator link and its text binding are optional."""

    def _create(self, service, user, items):
        return service.create_template(
            {"name": "Link form", "sections": [{"name": "Main", "items": items}]}, user
        )

    def _items(self, result):
        return (
            FormItem.query.filter_by(version_id=result["version_id"], archived=False)
            .order_by(FormItem.order)
            .all()
        )

    def test_a_linked_field_named_like_the_bank_row_is_bound_to_it(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        result = self._create(service, user, [{
            "item_type": "question", "question_type": "number", "label": bank.name,
            "label_translations": {"fr": "Personnes"}, "indicator_bank_id": bank.id,
        }])

        item = self._items(result)[0]
        assert item.indicator_bank_id == bank.id
        assert item.config["use_indicator_name"] is True
        # No definition was given, so the bank definition is shown too.
        assert item.config["use_indicator_definition"] is True
        # Bound text is translated through the bank row, not stored on the item.
        assert not item.label_translations

    def test_custom_label_and_definition_stay_custom(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        result = self._create(service, user, [{
            "item_type": "question", "question_type": "number", "label": "Our own wording",
            "definition": "Our own help", "indicator_bank_id": bank.id,
        }])

        item = self._items(result)[0]
        assert item.indicator_bank_id == bank.id
        assert item.config["use_indicator_name"] is False
        assert item.config["use_indicator_definition"] is False
        assert item.label == "Our own wording"
        assert item.definition == "Our own help"

    def test_a_missing_label_is_filled_from_the_bank_and_bound(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        result = self._create(service, user, [{
            "item_type": "number", "label": "x", "indicator_bank_id": bank.id,
            "use_indicator_name": True,
        }])

        item = self._items(result)[0]
        assert item.label == bank.name
        assert item.config["use_indicator_name"] is True

    def test_a_bank_row_of_another_measurement_type_is_not_linked(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)  # number
        result = self._create(service, user, [{
            "item_type": "question", "question_type": "yesno", "label": "Flag",
            "indicator_bank_id": bank.id,
        }])

        assert self._items(result)[0].indicator_bank_id is None
        assert any("not linked" in w for w in result["warnings"])

    def test_documents_and_matrices_can_carry_the_link_without_a_unit(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        result = self._create(service, user, [{
            "item_type": "document_field", "label": "Evidence", "indicator_bank_id": bank.id,
        }])

        item = self._items(result)[0]
        assert item.indicator_bank_id == bank.id
        assert not item.unit

    def test_disaggregation_is_reset_to_total_for_a_unit_that_cannot_be_split(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        bank.unit = "CHF"
        db_session.flush()
        result = self._create(service, user, [{
            "item_type": "question", "question_type": "number", "label": "Budget",
            "indicator_bank_id": bank.id, "allowed_disaggregation_options": ["total", "sex_age"],
        }])

        item = self._items(result)[0]
        assert item.config["allowed_disaggregation_options"] == ["total"]
        assert any("reset to total" in w for w in result["warnings"])

    def test_custom_text_on_a_bound_item_turns_the_binding_off(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        template = _draft_template(db_session)
        section = create_test_section(db_session, template)
        item = create_test_item(
            db_session, section, template, item_type="number", label=bank.name, type="number"
        )
        item.indicator_bank_id = bank.id
        item.config = {"use_indicator_name": True, "use_indicator_definition": True}
        db_session.flush()

        service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": item.id, "label": "Reworded", "definition": "Custom"}],
            user,
        )

        db_session.refresh(item)
        assert item.label == "Reworded"
        assert item.definition == "Custom"
        assert item.config["use_indicator_name"] is False
        assert item.config["use_indicator_definition"] is False

    def test_update_can_link_a_data_type_row_and_bind_its_name(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        template = _draft_template(db_session)
        section = create_test_section(db_session, template)
        item = create_test_item(
            db_session, section, template, item_type="number", label=bank.name, type="number"
        )

        service.apply_edits(
            template.id,
            [{"op": "update_item", "item_id": item.id, "indicator_bank_id": bank.id}],
            user,
        )

        db_session.refresh(item)
        assert item.indicator_bank_id == bank.id
        assert item.item_type == "number"  # linking never rewrites the data type
        assert item.config["use_indicator_name"] is True

    def test_serialized_item_exposes_the_link_and_its_binding(
        self, db_session, app, service, user, grant_all_rbac
    ):
        bank = _make_indicator_bank(db_session)
        result = self._create(service, user, [{
            "item_type": "question", "question_type": "number", "label": bank.name,
            "indicator_bank_id": bank.id,
        }])

        data = service._serialize_item(self._items(result)[0])

        assert data["question_type"] == "number"
        assert data["indicator_bank_id"] == bank.id
        assert data["use_indicator_name"] is True


# ---------------------------------------------------------------------------
# Native builder features (sum conditions, entry titles, notice, restore)
# ---------------------------------------------------------------------------


def _native_feature_schema():
    return {
        "name": "Native builder features",
        "entry_notice_text": "Read the guidance before you start.",
        "entry_notice_url": "https://example.org/guide",
        "entry_notice_link_label": "Open guidance",
        "entry_notice_dismissible": True,
        "sections": [
            {
                "ref": "s_overall",
                "name": "Overall",
                "items": [
                    {
                        "ref": "q_gate",
                        "item_type": "question",
                        "question_type": "yesno",
                        "label": "Any activations?",
                    },
                    {
                        "ref": "q_total",
                        "item_type": "question",
                        "question_type": "number",
                        "label": "People reached",
                        "validation": {
                            "logic": "OR",
                            "conditions": [
                                {"item": "q_gate", "condition_type": "is_no"},
                                {"item": "q_gate", "condition_type": "is_empty"},
                                {
                                    "item": "q_total",
                                    "condition_type": "equals_sum_of",
                                    "value_items": ["q_direct", "q_indirect"],
                                },
                            ],
                        },
                        "validation_message": "Direct and indirect reach must add up.",
                    },
                    {
                        "ref": "q_direct",
                        "item_type": "question",
                        "question_type": "number",
                        "label": "Direct reach",
                    },
                    {
                        "ref": "q_indirect",
                        "item_type": "question",
                        "question_type": "number",
                        "label": "Indirect reach",
                        "entry_display_label": "Indirect",
                    },
                ],
            },
            {
                "ref": "s_acts",
                "name": "Activations",
                "section_type": "repeat",
                "max_entries": 10,
                "entry_label_item_id": "q_act_name",
                "show_entries_in_navigation": True,
                "items": [
                    {
                        "ref": "q_act_name",
                        "item_type": "question",
                        "question_type": "text",
                        "label": "Activation name",
                    }
                ],
            },
        ],
    }


@pytest.mark.unit
class TestNativeBuilderFeatures:
    def test_create_resolves_sum_condition_and_entry_label_refs(
        self, db_session, app, service, user, grant_all_rbac
    ):
        result = service.create_template(_native_feature_schema(), user)
        version = db_session.get(FormTemplateVersion, result["version_id"])
        assert version.entry_notice_text == "Read the guidance before you start."
        assert version.entry_notice_url == "https://example.org/guide"
        assert version.entry_notice_dismissible is True

        items = {
            item.label: item
            for item in FormItem.query.filter_by(version_id=version.id, archived=False)
        }
        sections = {
            section.name: section
            for section in FormSection.query.filter_by(version_id=version.id, archived=False)
        }
        total = items["People reached"]
        gate = items["Any activations?"]
        acts = sections["Activations"]
        name_item = items["Activation name"]

        assert items["Indirect reach"].config["entry_display_label"] == "Indirect"
        rule = json.loads(total.validation_condition)
        assert rule["conditions"][0]["item_id"] == str(gate.id)
        assert rule["conditions"][-1]["value_item_ids"] == [
            items["Direct reach"].id,
            items["Indirect reach"].id,
        ]
        assert acts.config["entry_label_item_id"] == name_item.id
        assert acts.config["show_entries_in_navigation"] is True

        structure = service.get_full_structure(result["template_id"], user)
        assert structure["entry_notice_text"] == "Read the guidance before you start."
        overall = next(s for s in structure["sections"] if s["name"] == "Overall")
        serialized_total = next(i for i in overall["items"] if i["label"] == "People reached")
        assert json.loads(serialized_total["validation_condition"]) == rule
        acts_data = next(s for s in structure["sections"] if s["name"] == "Activations")
        assert acts_data["entry_label_item_id"] == name_item.id

    def test_edit_updates_features_and_keeps_unknown_config(
        self, db_session, app, service, user, grant_all_rbac
    ):
        result = service.create_template(_native_feature_schema(), user)
        version_id = result["version_id"]
        direct = FormItem.query.filter_by(version_id=version_id, label="Direct reach").first()
        direct.config = dict(direct.config or {})
        direct.config["marc"] = {"keep": True}
        db_session.commit()

        total = FormItem.query.filter_by(version_id=version_id, label="People reached").first()
        acts = FormSection.query.filter_by(version_id=version_id, name="Activations").first()

        service.apply_edits(
            result["template_id"],
            [
                {
                    "op": "update_item",
                    "item_id": direct.id,
                    "label": "Activation reach",
                    "exclude_from_completion_rate": True,
                },
                {
                    "op": "update_item",
                    "item_id": total.id,
                    "validation": {
                        "logic": "AND",
                        "conditions": [
                            {"item": total.id, "condition_type": "equals_sum_of", "value_items": [direct.id]}
                        ],
                    },
                },
                {
                    "op": "update_section",
                    "section_id": acts.id,
                    "hide_section_header": True,
                },
                {
                    "op": "update_template_settings",
                    "entry_notice_text": "Updated notice",
                    "entry_notice_dismissible": False,
                },
            ],
            user,
        )

        db_session.refresh(direct)
        db_session.refresh(total)
        db_session.refresh(acts)
        version = db_session.get(FormTemplateVersion, version_id)
        assert direct.label == "Activation reach"
        assert direct.config["marc"] == {"keep": True}
        assert direct.config["exclude_from_completion_rate"] is True
        assert json.loads(total.validation_condition)["conditions"] == [
            {"item_id": str(total.id), "condition_type": "equals_sum_of", "value_item_ids": [direct.id]}
        ]
        assert acts.config["hide_section_header"] is True
        assert version.entry_notice_text == "Updated notice"
        assert version.entry_notice_dismissible is False

    def test_restore_remaps_sum_condition_ids(
        self, db_session, app, service, user, grant_all_rbac
    ):
        result = service.create_template(_native_feature_schema(), user)
        snapshot = service.get_full_structure(result["template_id"], user)
        old_direct_id = next(
            item["id"]
            for section in snapshot["sections"]
            for item in section["items"]
            if item["label"] == "Direct reach"
        )

        service.apply_edits(
            result["template_id"],
            [{"op": "update_template_settings", "name": "Changed"}],
            user,
        )
        service.restore_draft_structure(result["template_id"], snapshot, user)

        restored = service.get_full_structure(result["template_id"], user)
        direct = next(
            item
            for section in restored["sections"]
            for item in section["items"]
            if item["label"] == "Direct reach"
        )
        total = next(
            item
            for section in restored["sections"]
            for item in section["items"]
            if item["label"] == "People reached"
        )
        acts = next(s for s in restored["sections"] if s["name"] == "Activations")
        name_item = next(i for i in acts["items"] if i["label"] == "Activation name")
        assert direct["id"] != old_direct_id
        condition = json.loads(total["validation_condition"])["conditions"][-1]
        assert condition["item_id"] == str(total["id"])
        assert direct["id"] in condition["value_item_ids"]
        assert acts["entry_label_item_id"] == name_item["id"]
        assert restored["entry_notice_text"] == "Read the guidance before you start."

    def test_plain_existing_template_still_serializes(
        self, db_session, app, service, user, grant_all_rbac
    ):
        template = _draft_template(db_session)
        version = template.versions.first()
        section = create_test_section(db_session, template, version=version, name="Legacy")
        create_test_item(
            db_session, section, template, item_type="question",
            label="Legacy question", type="text", order=1,
        )

        structure = service.get_full_structure(template.id, user)
        assert structure["sections"][0]["name"] == "Legacy"
        assert structure["sections"][0]["items"][0]["label"] == "Legacy question"
        assert "validation_condition" not in structure["sections"][0]["items"][0] or not structure["sections"][0]["items"][0]["validation_condition"]
        assert structure["entry_notice_text"] in (None, "")
        assert structure["entry_notice_dismissible"] is True

    def test_create_image_item(self, db_session, app, service, user, grant_all_rbac):
        result = service.create_template(
            {
                "name": "Image form",
                "sections": [
                    {
                        "name": "S",
                        "items": [
                            {
                                "item_type": "image",
                                "label": "Logo",
                                "description": "Organisation logo",
                            }
                        ],
                    }
                ],
            },
            user,
        )
        item = FormItem.query.filter_by(version_id=result["version_id"]).first()
        assert item.item_type == "image"
        assert item.description == "Organisation logo"
        assert item.config["image"]["alignment"] == "center"
