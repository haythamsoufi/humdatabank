"""API-14: the FDRS mobile GO-document lists are bounded and paged. DB-free (model + GO fetch patched)."""
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from plugins.fdrs import mobile

FETCH_ONE = "plugins.fdrs.services.go_operation_documents.fetch_go_operation_documents"
FETCH_ALL = "plugins.fdrs.services.go_operation_documents.fetch_go_documents_by_iso3"


@pytest.fixture
def app():
    return Flask(__name__)


def _docs(n):
    return [{"title": f"Doc {i}", "url": f"https://go.ifrc.org/{i}", "year": 2024} for i in range(n)]


def _json(response):
    resp, status = response
    return resp.get_json(), status


@pytest.fixture
def one_country():
    country = MagicMock(iso2="KE", iso3="KEN")
    model = MagicMock()
    model.query.filter.return_value.first.return_value = country
    with patch("app.models.Country", model), patch.object(mobile, "db", MagicMock()):
        yield model


class TestCountryGoDocuments:
    def _call(self, app, query, documents, available=True):
        with app.test_request_context("/x", query_string=query), \
                patch(FETCH_ONE, return_value=(documents, available)):
            return _json(mobile.country_go_documents("ken"))

    def test_existing_keys_and_default_page_are_unchanged(self, app, one_country):
        body, status = self._call(app, None, _docs(3))
        assert status == 200
        assert body["data"]["documents"] == _docs(3) and body["data"]["available"] is True
        assert body["meta"] == {"total": 3, "page": 1, "per_page": mobile.GO_COUNTRY_DEFAULT_PER_PAGE, "total_pages": 1}

    def test_pages_are_sliced_with_total_pages(self, app, one_country):
        body, _ = self._call(app, {"per_page": "10", "page": "3"}, _docs(25))
        assert [d["title"] for d in body["data"]["documents"]] == [f"Doc {i}" for i in range(20, 25)]
        assert body["meta"] == {"total": 25, "page": 3, "per_page": 10, "total_pages": 3}

    def test_page_past_the_end_is_empty_not_an_error(self, app, one_country):
        body, status = self._call(app, {"per_page": "10", "page": "9"}, _docs(25))
        assert status == 200 and body["data"]["documents"] == []

    def test_per_page_has_a_hard_maximum(self, app, one_country):
        body, _ = self._call(app, {"per_page": "100000"}, _docs(mobile.GO_COUNTRY_MAX_PER_PAGE + 40))
        assert len(body["data"]["documents"]) == mobile.GO_COUNTRY_MAX_PER_PAGE
        assert body["meta"]["per_page"] == mobile.GO_COUNTRY_MAX_PER_PAGE
        assert body["meta"]["total_pages"] == 2

    @pytest.mark.parametrize("query", [{"per_page": "abc", "page": "x"}, {"per_page": "-5", "page": "0"}, {"per_page": "0"}])
    def test_garbage_paging_falls_back_to_defaults(self, app, one_country, query):
        body, status = self._call(app, query, _docs(5))
        assert status == 200 and len(body["data"]["documents"]) == 5
        assert (body["meta"]["page"], body["meta"]["per_page"]) == (1, mobile.GO_COUNTRY_DEFAULT_PER_PAGE)

    def test_go_unavailable_keeps_flag_and_empty_meta(self, app, one_country):
        body, _ = self._call(app, None, [], available=False)
        assert body["data"] == {"documents": [], "available": False}
        assert body["meta"]["total"] == 0 and body["meta"]["total_pages"] == 0

    def test_invalid_iso3_is_still_a_400_before_any_work(self, app):
        with app.test_request_context("/x"), patch(FETCH_ONE) as fetch:
            _body, status = _json(mobile.country_go_documents("12"))
        assert status == 400
        fetch.assert_not_called()


class TestAllGoDocuments:
    @pytest.fixture
    def countries(self):
        rows = [("K%d" % (i % 10), "A%s%s" % (chr(65 + i // 26), chr(65 + i % 26))) for i in range(60)]
        model = MagicMock()
        model.query.with_entities.return_value.all.return_value = rows
        with patch("app.models.Country", model):
            yield [iso3 for _iso2, iso3 in rows]

    def _call(self, app, query, grouped, available=True):
        with app.test_request_context("/x", query_string=query), \
                patch(FETCH_ALL, return_value=(grouped, available)):
            return _json(mobile.go_documents_all())

    def test_default_returns_every_country_under_the_same_keys(self, app, countries):
        body, status = self._call(app, None, {countries[0]: _docs(2)})
        assert status == 200
        by_country = body["data"]["by_country"]
        assert sorted(by_country) == sorted(countries)
        assert by_country[countries[0]] == {"documents": _docs(2), "available": True}
        assert by_country[countries[1]] == {"documents": [], "available": True}
        assert body["meta"] == {"total": 60, "page": 1, "per_page": mobile.GO_ALL_DEFAULT_COUNTRIES_PER_PAGE, "total_pages": 1}

    def test_countries_are_paged_in_stable_iso3_order(self, app, countries):
        ordered = sorted(countries)
        first, _ = self._call(app, {"per_page": "25", "page": "1"}, {})
        last, _ = self._call(app, {"per_page": "25", "page": "3"}, {})
        assert list(first["data"]["by_country"]) == ordered[:25]
        assert list(last["data"]["by_country"]) == ordered[50:]
        assert last["meta"] == {"total": 60, "page": 3, "per_page": 25, "total_pages": 3}

    def test_countries_per_page_has_a_hard_maximum(self, app, countries):
        body, _ = self._call(app, {"per_page": "99999"}, {})
        assert body["meta"]["per_page"] == mobile.GO_ALL_MAX_COUNTRIES_PER_PAGE

    def test_one_countrys_documents_are_capped_and_the_true_count_reported(self, app, countries):
        big = _docs(mobile.GO_MAX_DOCUMENTS_PER_COUNTRY + 7)
        body, _ = self._call(app, None, {countries[0]: big, countries[1]: _docs(1)})
        entry = body["data"]["by_country"][countries[0]]
        assert len(entry["documents"]) == mobile.GO_MAX_DOCUMENTS_PER_COUNTRY
        assert entry["document_total"] == len(big)
        assert "document_total" not in body["data"]["by_country"][countries[1]]

    def test_go_unavailable_marks_every_country_unavailable(self, app, countries):
        body, _ = self._call(app, {"per_page": "5"}, {}, available=False)
        assert all(v == {"documents": [], "available": False} for v in body["data"]["by_country"].values())
        assert len(body["data"]["by_country"]) == 5

    def test_garbage_paging_falls_back_to_defaults(self, app, countries):
        body, status = self._call(app, {"page": "-1", "per_page": "zzz"}, {})
        assert status == 200
        assert (body["meta"]["page"], body["meta"]["per_page"]) == (1, mobile.GO_ALL_DEFAULT_COUNTRIES_PER_PAGE)


def test_limits_are_sane_and_defaults_do_not_exceed_maxima():
    assert 0 < mobile.GO_COUNTRY_DEFAULT_PER_PAGE <= mobile.GO_COUNTRY_MAX_PER_PAGE
    assert 0 < mobile.GO_ALL_DEFAULT_COUNTRIES_PER_PAGE <= mobile.GO_ALL_MAX_COUNTRIES_PER_PAGE
