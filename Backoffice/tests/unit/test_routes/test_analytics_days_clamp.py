"""BE-8: analytics ``?days=`` is clamped before reaching date arithmetic. DB-free."""
import importlib

import pytest
from flask import Flask


@pytest.mark.parametrize(
    "query,expected",
    [
        ({}, 30),
        ({"days": "7"}, 7),
        ({"days": "0"}, 1),
        ({"days": "-30"}, 1),
        ({"days": "99999999999"}, 3650),
        ({"days": "abc"}, 30),
        ({"days": ""}, 30),
    ],
)
def test_days_arg_is_clamped(query, expected):
    analytics = importlib.import_module("app.routes.admin.analytics")
    app = Flask(__name__)
    with app.test_request_context("/x", query_string=query):
        assert analytics._days_arg() == expected


def test_default_can_be_overridden():
    analytics = importlib.import_module("app.routes.admin.analytics")
    with Flask(__name__).test_request_context("/x"):
        assert analytics._days_arg(90) == 90


def test_no_unbounded_days_parsing_left():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[3] / "app" / "routes" / "admin" / "analytics.py").read_text(
        encoding="utf-8"
    )
    assert "request.args.get('days'" not in source.replace("clamp_int(request.args.get('days')", "")
    assert "int(request.args.get('days'" not in source
