"""Guard (BE-13): routes must not hand ``str(exc)`` to the client.

Single-line ``json_*(...)``, ``jsonify(...)``, ``api_error(...)``, ``flash(...)`` and
``handle_json_view_exception(...)`` calls under ``app/routes`` may not interpolate the
text of a caught exception. Services that want a message shown must raise
``app.utils.api.api_errors.ClientInputError`` and the route uses ``client_error_message``.

``_ALLOWED`` lists the remaining sites per file (count, reason). It can only shrink: a new
site fails the test, and a file that dropped below its count fails too, so the entry has to
be lowered in the same change.

DB-free: pure source scan.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ROUTES = ROOT / "app" / "routes"

_SINK = re.compile(
    r"\b(json_\w+|jsonify|flash|api_error|mobile_error)\(.*"
    r"(\bstr\((e|exc|err|ex|error)\)|f['\"].*\{(e|exc|err|ex)\})"
    r"|"
    r"\bhandle_json_view_exception\(.*\bstr\((e|exc|err|ex|error)\)"
)

_ALLOWED = {
    "app/routes/admin/form_builder/ai_assist.py": (2, "domain ValueErrors from AI-assist services; migrate to ClientInputError"),
    "app/routes/admin/form_builder/image_assets.py": (1, "upload_template_image ValueError messages; migrate to ClientInputError"),
    "app/routes/admin/organization/countries.py": (1, "parse_fds_member_user_id ValueError; migrate to ClientInputError"),
    "app/routes/admin/form_builder/sections.py": (1, "_create_discussion_section ValueError; migrate to ClientInputError"),
    "app/routes/forms/submission.py": (3, "form-submission domain errors; migrate to ClientInputError"),
    "app/routes/admin/user_management/crud.py": (1, "set_fds_access_request_digest_settings ValueError; migrate to ClientInputError"),
    "app/routes/admin/utilities/translations.py": (1, "false positive: str(exc) is only a dict lookup key"),
}


def _sites():
    found = {}
    for path in ROUTES.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            if _SINK.search(line):
                found[rel] = found.get(rel, 0) + 1
    return found


def test_routes_do_not_echo_exception_text():
    found = _sites()
    new = {
        rel: n for rel, n in found.items()
        if n > _ALLOWED.get(rel, (0, ""))[0]
    }
    assert not new, (
        "Use client_error_message(exc) (ClientInputError) or a generic message and log the exception: "
        + ", ".join(f"{rel} ({n})" for rel, n in sorted(new.items()))
    )


def test_allow_list_only_shrinks():
    found = _sites()
    stale = {
        rel: (found.get(rel, 0), allowed)
        for rel, (allowed, _reason) in _ALLOWED.items()
        if found.get(rel, 0) < allowed
    }
    assert not stale, f"Lower/remove these _ALLOWED entries (found, allowed): {stale}"


def test_client_error_message_hides_non_client_errors():
    from app.utils.api.api_errors import ClientInputError, GENERIC_BAD_REQUEST_MESSAGE, client_error_message

    assert client_error_message(ClientInputError("Pick a country.")) == "Pick a country."
    assert client_error_message(ValueError("/srv/app/secret/path.xlsx not found")) == GENERIC_BAD_REQUEST_MESSAGE
    assert client_error_message(KeyError("secret_column")) == GENERIC_BAD_REQUEST_MESSAGE


def test_converted_domain_errors_are_client_safe():
    """Domain errors whose text is deliberate must stay visible to the client."""
    from app.plugins.manager import PluginLifecycleError
    from app.services.assignments.status_notes import StatusNoteError
    from app.services.assignments.workflow_service import StatusTransitionError
    from app.services.documents.guidance_document_service import GuidanceDocumentError
    from app.utils.api.api_errors import ClientInputError, client_error_message

    for cls in (PluginLifecycleError, StatusNoteError, StatusTransitionError, GuidanceDocumentError):
        assert issubclass(cls, ClientInputError)
        assert client_error_message(cls("visible text")) == "visible text"
