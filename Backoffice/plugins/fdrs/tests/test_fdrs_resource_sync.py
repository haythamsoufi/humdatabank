"""Planning tests for the FDRS global resource sync."""
from plugins.fdrs.services.fdrs_resource_sync import (
    FdrsResourceDoc,
    StoredTranslation,
    build_plan,
    dedupe_documents,
    group_documents,
    normalize_filename,
    publication_date_for_catalog_year,
)


def _doc(document_type, name, url, language="en", year=None):
    return FdrsResourceDoc(
        document_type=document_type,
        year=year,
        language=language,
        name=name,
        description="",
        url=url,
        thumbnail="",
    )


def test_catalog_year_zero_is_not_a_publication_date():
    assert publication_date_for_catalog_year(2024).isoformat() == "2024-01-01"
    assert publication_date_for_catalog_year(0) is None
    assert publication_date_for_catalog_year(None) is None
    assert publication_date_for_catalog_year("2022").isoformat() == "2022-01-01"


def test_filename_match_ignores_case_and_underscores():
    assert normalize_filename("FDRS User Guide 2024_EN.pdf") == normalize_filename(
        "fdrs user guide 2024 en.pdf"
    )


def test_duplicate_file_suffix_and_repeated_youtube_are_dropped():
    docs = [
        _doc("DocumentGuide", "Technical Note On Counting People Reached.pdf", "https://data-api.ifrc.org/documents/noiso/Technical Note On Counting People Reached.pdf"),
        _doc("DocumentGuide", "Technical Note On Counting People Reached_1.pdf", "https://data-api.ifrc.org/documents/noiso/Technical Note On Counting People Reached_1.pdf"),
        _doc("FrontendVideo", "FDRS - User Guide", "https://youtu.be/s8gWS22wpro"),
        _doc("VideoGuide", "FDRS - User Guide", "https://www.youtube.com/watch?v=s8gWS22wpro"),
    ]
    kept, skipped = dedupe_documents(docs)
    names = {doc.name for doc in kept}
    assert "Technical Note On Counting People Reached.pdf" in names
    assert "Technical Note On Counting People Reached_1.pdf" not in names
    assert len([doc for doc in kept if doc.is_video]) == 1
    assert kept[[doc.is_video for doc in kept].index(True)].document_type == "FrontendVideo"
    assert len(skipped) == 2


def test_everyone_counts_languages_share_one_resource_even_when_filenames_differ():
    docs = [
        _doc("EveryoneCounts", "Everyone Counts_Special Edition Mid-Term Review of Strategy 2030_English.pdf", "https://data-api.ifrc.org/a.pdf", "en", 2024),
        _doc("EveryoneCounts", "EveryoneCounts2024_AR_LR.pdf", "https://data-api.ifrc.org/b.pdf", "ar", 2024),
        _doc("EveryoneCounts", "Everyone Counts Report 2019 EN.pdf", "https://data-api.ifrc.org/c.pdf", "en", 2019),
    ]
    groups = group_documents(docs)
    by_year = {group.year: group for group in groups}
    assert set(by_year) == {2019, 2024}
    assert {doc.language for doc in by_year[2024].docs} == {"en", "ar"}
    assert by_year[2024].title.startswith("Everyone Counts")


def test_plan_keeps_existing_files_and_lists_databank_only_copies():
    docs = [
        _doc("Analysis", "COVID-19, 16 month overview.pdf", "https://data-api.ifrc.org/covid.pdf", year=2021),
        _doc("EveryoneCounts", "Everyone_counts_2014_EN.pdf", "https://data-api.ifrc.org/2014.pdf", year=2014),
    ]
    stored = [
        StoredTranslation(3, "COVID-19, 16 month overview", "publication", "COVID-19", "en", "COVID-19, 16 month overview.pdf", ""),
        StoredTranslation(3, "COVID-19, 16 month overview", "publication", "COVID-19", "hu", "COVID-19_16_hu.pdf", ""),
    ]
    plan = build_plan(docs, stored)
    statuses = {(row["name"], row["status"]) for row in plan["files"]}
    assert ("COVID-19, 16 month overview.pdf", "in_databank") in statuses
    assert ("Everyone_counts_2014_EN.pdf", "missing") in statuses
    assert plan["create_resources"] == 1
    assert plan["attach_to_existing"] == 0
    assert plan["verify_resources"] == 2
    assert plan["only_databank_files"][0]["language"] == "hu"
    assert plan["only_databank_files"][0]["resource_id"] == 3
    stored_group = next(action for action in plan["sync"] if action["resource_id"] == 3)
    assert stored_group["files"][0]["url"] == "https://data-api.ifrc.org/covid.pdf"
    assert {action["resource_id"] for action in plan["sync"]} == {3, None}


def test_video_placeholder_stays_on_the_original_resource():
    """A YouTube link updates the publication that still has the placeholder address.

    The extra copy created when those addresses did not match is retired.
    """
    docs = [
        _doc("FrontendVideo", "FDRS - User Guide", "https://youtu.be/s8gWS22wpro", "en"),
        _doc("FrontendVideo", "FDRS - User Guide ES", "https://youtu.be/6woMcxf7S4Q", "es"),
        _doc("VideoGuide", "FDRS - User Guide FR", "https://youtu.be/abcdefghijk", "fr"),
        _doc("FrontendVideo", "FDRS - User Guide AR", "https://youtu.be/bbbbbbbbbbb", "ar"),
    ]
    stored = [
        StoredTranslation(8, "FDRS User Guide", "publication", "Frontend Video", "en", "", "https://data-api.ifrc.org/documents/noiso/FDRS - User Guide"),
        StoredTranslation(8, "FDRS User Guide", "publication", "Frontend Video", "es", "", "https://data-api.ifrc.org/documents/noiso/FDRS - User Guide ES"),
        StoredTranslation(8, "FDRS User Guide", "publication", "Frontend Video", "fr", "", "https://data-api.ifrc.org/documents/noiso/FDRS - User Guide FR"),
        StoredTranslation(21, "FDRS User Guide", "publication", "Frontend Video", "en", "", "https://youtu.be/s8gWS22wpro"),
        StoredTranslation(21, "FDRS User Guide", "publication", "Frontend Video", "ar", "", "https://youtu.be/bbbbbbbbbbb"),
    ]
    plan = build_plan(docs, stored)
    action = next(row for row in plan["sync"] if row["resource_id"] == 8)
    assert action["title"] == "FDRS - User Guide"
    assert plan["create_resources"] == 0
    assert plan["retire_resource_ids"] == [21]
    assert {row["language"] for row in action["files"]} == {"en", "es", "fr", "ar"}
    assert all(row["resource_id"] != 21 for row in plan["only_databank_files"])


def test_playlist_watch_link_does_not_match_the_same_video_without_a_list():
    from plugins.fdrs.services.fdrs_resource_sync import canonical_url

    video = canonical_url("https://youtu.be/s8gWS22wpro")
    playlist = canonical_url(
        "https://www.youtube.com/watch?v=s8gWS22wpro&list=PLf2g_NkFyyv6_tXhWfA71vHfW7ZS8LFpz"
    )
    assert video == "youtube:s8gWS22wpro"
    assert playlist == "youtube:s8gWS22wpro:PLf2g_NkFyyv6_tXhWfA71vHfW7ZS8LFpz"
    assert video != playlist


def test_parse_catalog_skips_thumbnail_documents():
    from plugins.fdrs.services.fdrs_resource_sync import parse_catalog

    docs = parse_catalog([
        {
            "document_type": "Thumbnail",
            "name": "EveryoneCounts2026_EN_thumb.png",
            "url": "https://data-api.ifrc.org/t.png",
            "LangCode": "en",
            "year": 2026,
        },
        {
            "document_type": "Analysis",
            "name": "Quality of Data Methodology and Documentation.pdf",
            "url": "https://data-api.ifrc.org/q.pdf",
            "LangCode": "en",
        },
    ])
    assert [doc.name for doc in docs] == ["Quality of Data Methodology and Documentation.pdf"]


def test_global_catalog_comes_from_document_admin_only(monkeypatch):
    from plugins.fdrs.scripts_path import ensure_fdrs_scripts_in_path
    from plugins.fdrs.services import fdrs_resource_sync as sync

    ensure_fdrs_scripts_in_path()
    seen = []

    def _fetch(base_url, api_key, *, timeout=180):
        seen.append(base_url)
        return [
            {"document_type": "EveryoneCounts", "name": "EC 2024.pdf", "url": "https://data-api.ifrc.org/a.pdf", "LangCode": "en", "year": 2024, "thumbnail": ""},
            {"document_type": "Annual Report", "name": "AR.pdf", "url": "https://data-api.ifrc.org/b.pdf", "LangCode": "en", "year": 2024, "thumbnail": ""},
        ]

    monkeypatch.setattr("fdrs_documents_sync.fetch_fdrs_documents_api", _fetch)
    rows = sync.fetch_global_catalog("https://data-api.ifrc.org", "key")
    docs = sync.parse_catalog(rows)
    assert seen == ["https://data-api.ifrc.org"]
    assert [doc.name for doc in docs] == ["EC 2024.pdf"]
