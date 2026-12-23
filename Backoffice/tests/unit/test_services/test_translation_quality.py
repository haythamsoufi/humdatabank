"""Tests for catalog, glossary forcing, cache keys, and mining extractors."""

from app.services.translation.catalog_service import classify_catalog_msgids, msgid_hash
from app.services.translation.glossary_forcing import (
    enforce_glossary_terms,
    protect_glossary_terms,
    restore_glossary_tokens,
)
from app.services.translation.glossary_llm import (
    classify_against_glossary,
    dedupe_source_terms,
    ground_pairs,
    term_is_attested,
    usable_glossary_term,
)
from app.services.translation.glossary_mining import _extract_acronyms
from app.services.translation.gold_eval import chr_f, gold_set_ready, simple_term_hit_rate
from app.services.translation.result_cache import source_hash


def test_msgid_hash_matches_audit_style():
    assert len(msgid_hash("Focal Point")) == 16
    assert msgid_hash("Focal Point") == msgid_hash("Focal Point")
    assert msgid_hash("a") != msgid_hash("b")


def test_glossary_forces_focal_point_french():
    terms = [("Focal Point", "point focal")]
    protected, token_map, hits = protect_glossary_terms(
        "Assign a Focal Point to the country", "fr", terms=terms
    )
    assert hits >= 1
    assert "Focal Point" not in protected
    restored = restore_glossary_tokens(protected, token_map)
    assert "point focal" in restored.lower()
    assert "point central" not in restored.lower()


def test_enforce_glossary_keeps_arabic_word_order():
    terms = [
        ("Focal Point", "نقطة اتصال"),
        ("Focal Points", "نقاط اتصال"),
    ]
    unofficial = {
        "Focal Point": "نقطة محورية",
        "Focal Points": "النقاط المحورية",
    }

    out = enforce_glossary_terms(
        "%(org)s focal point names",
        "%(org)s أسماء النقاط المحورية",
        "ar",
        unofficial.get,
        terms=terms,
    )
    assert out == "%(org)s أسماء نقاط الاتصال"
    assert "نقطة اتصال أسماء" not in out


def test_enforce_glossary_swaps_unofficial_french():
    out = enforce_glossary_terms(
        "Assign a Focal Point to the country",
        "Assigner un point central au pays",
        "fr",
        lambda term: "point central" if term == "Focal Point" else None,
        terms=[("Focal Point", "point focal")],
    )
    assert "point focal" in out.lower()
    assert "point central" not in out.lower()


def test_enforce_glossary_needs_unofficial_from_engine_not_code_aliases():
    out = enforce_glossary_terms(
        "%(org)s focal point names",
        "%(org)s أسماء النقاط المحورية",
        "ar",
        lambda term: "نقطة اتصال" if term == "Focal Point" else "نقاط اتصال",
        terms=[("Focal Point", "نقطة اتصال"), ("Focal Points", "نقاط اتصال")],
    )
    assert out == "%(org)s أسماء النقاط المحورية"


def test_enforce_glossary_matches_english_plural_source():
    def mt(term):
        if term == "Focal Points":
            return "points centraux"
        if term == "Focal Point":
            return "point central"
        return None

    out = enforce_glossary_terms(
        "Assign Focal Points to the country",
        "Assigner des points centraux au pays",
        "fr",
        mt,
        terms=[("Focal Point", "point focal")],
    )
    assert "point focal" in out.lower()
    assert "points centraux" not in out.lower()


def test_enforce_glossary_arabic_number_from_singular_isolated_mt():
    """Isolated 'Focal Point' is singular; in-sentence MT is often plural + definite."""
    out = enforce_glossary_terms(
        "%(org)s focal point names",
        "%(org)s أسماء النقاط المحورية",
        "ar",
        lambda term: "نقطة محورية" if term == "Focal Point" else None,
        terms=[("Focal Point", "نقاط الاتصال")],
    )
    assert out == "%(org)s أسماء نقاط الاتصال"
    assert "المحورية" not in out


def test_enforce_glossary_leaves_unrelated_text():
    out = enforce_glossary_terms(
        "Hello world",
        "Bonjour le monde",
        "fr",
        lambda _term: None,
        terms=[("Focal Point", "point focal")],
    )
    assert out == "Bonjour le monde"


def test_glossary_does_not_touch_unrelated_text():
    protected, token_map, hits = protect_glossary_terms(
        "Hello world", "fr", terms=[("Focal Point", "point focal")]
    )
    assert hits == 0
    assert protected == "Hello world"
    assert token_map == {}


def test_acronym_extractor_joins_on_cva():
    hits = _extract_acronyms("Cash and Voucher Assistance (CVA) is used widely.")
    assert any(h["acronym"] == "CVA" for h in hits)
    assert any("Cash and Voucher Assistance" in h["expansion"] for h in hits)


def test_acronym_extractor_rejects_page_noise_and_stopwords():
    assert _extract_acronyms("[Page 2] International Federation") == []
    assert _extract_acronyms("Something (THE) is not an acronym.") == []
    assert _extract_acronyms("Change\nNisswen\nEngedal (IFRC)") == []


def test_llm_term_helpers_reject_noise():
    assert usable_glossary_term("[Page 2] Red Cross") is None
    assert usable_glossary_term("National Societies") == "National Societies"
    assert term_is_attested("Sociétés nationales", "Grâce à nos Sociétés nationales, le réseau agit.")
    assert not term_is_attested("sociétés inventées", "Grâce à nos Sociétés nationales, le réseau agit.")


def test_llm_ground_pairs_keeps_attested_and_drops_hallucinations():
    excerpts = {
        "National Societies": "Grâce à nos Sociétés nationales, le réseau agit.",
        "Strategy 2030": "[page 5] La Stratégie 2030 porte sur les changements.",
    }
    kept = ground_pairs(
        [
            {
                "source_term": "National Societies",
                "target_term": "Sociétés nationales",
                "target_evidence": "nos Sociétés nationales",
                "confidence": 0.8,
            },
            {
                "source_term": "Strategy 2030",
                "target_term": "une traduction inventée",
                "target_evidence": "inventée",
                "confidence": 0.9,
            },
            {
                "source_term": "Red Cross",
                "target_term": "x" * 300,
                "target_evidence": "x" * 300,
            },
        ],
        excerpts,
        target_lang="fr",
    )
    assert [(p["source_term"], p["target_term"]) for p in kept] == [
        ("National Societies", "Sociétés nationales")
    ]


def test_classify_against_glossary_same_conflict_and_new():
    glossary = {("national societies", "fr"): "Sociétés nationales"}
    assert classify_against_glossary("National Societies", "Sociétés nationales", "fr", glossary) == "same"
    assert classify_against_glossary("National Societies", "sociétés nationales", "fr", glossary) == "same"
    assert classify_against_glossary("National Societies", "sociétés nationales de la Croix-Rouge", "fr", glossary) == "conflict"
    assert classify_against_glossary("Cash and Voucher Assistance", "assistance en espèces", "fr", glossary) == "new"


def test_llm_dedupe_source_terms():
    rows = dedupe_source_terms(
        [
            {"term": "National Societies", "evidence": "Our 192 National Societies work locally."},
            {"term": "national societies", "evidence": "National Societies are members."},
            {"term": "[Page 1] Strategy", "evidence": "Strategy"},
        ]
    )
    assert [r["term"] for r in rows] == ["National Societies"]


def test_source_hash_stable():
    assert source_hash("abc") == source_hash("abc")
    assert source_hash("abc") != source_hash("abcd")


def test_result_cache_engine_is_generation_versioned():
    from app.services.translation.result_cache import RESULT_CACHE_GENERATION, _engine_key

    assert _engine_key("nllb") == f"nllb:{RESULT_CACHE_GENERATION}"
    assert _engine_key("nllb") != "nllb"


def test_get_cached_many_batches_lookup_and_prefers_engine_match(db_session):
    from app.services.translation.result_cache import get_cached_many, put_cached

    put_cached("Hello", "en", "fr", "ifrc", "Bonjour")
    put_cached("Hello", "en", "fr", "google", "Salut")  # other-engine fallback row
    put_cached("Goodbye", "en", "fr", "ifrc", "Au revoir")

    hits = get_cached_many(["Hello", "Goodbye", "Missing"], "en", "fr", "ifrc")

    assert hits == {"Hello": "Bonjour", "Goodbye": "Au revoir"}
    assert "Missing" not in hits


def test_get_cached_many_falls_back_to_any_engine(db_session):
    from app.services.translation.result_cache import get_cached_many, put_cached

    put_cached("Hello", "en", "fr", "google", "Salut")

    assert get_cached_many(["Hello"], "en", "fr", "ifrc") == {"Hello": "Salut"}


def test_get_cached_many_empty_input_short_circuits(db_session):
    from app.services.translation.result_cache import get_cached_many

    assert get_cached_many([], "en", "fr", "ifrc") == {}
    assert get_cached_many([None, ""], "en", "fr", "ifrc") == {}


def test_put_cached_many_inserts_and_reads_back(db_session):
    from app.models.translation_quality import TranslationResultCache
    from app.services.translation.result_cache import get_cached_many, put_cached_many

    put_cached_many(
        [("Hello", "Bonjour"), ("Goodbye", "Au revoir")],
        "en", "fr", "ifrc",
    )

    assert TranslationResultCache.query.count() == 2
    assert get_cached_many(["Hello", "Goodbye"], "en", "fr", "ifrc") == {
        "Hello": "Bonjour",
        "Goodbye": "Au revoir",
    }


def test_put_cached_many_dedupes_repeated_text_without_integrity_error(db_session):
    """A batch may contain the same source text twice; that must not violate the
    (source_hash, source_lang, target_lang, engine) unique constraint."""
    from app.models.translation_quality import TranslationResultCache

    from app.services.translation.result_cache import put_cached_many

    put_cached_many(
        [("Hello", "Bonjour"), ("Hello", "Bonjour"), ("Goodbye", "Au revoir")],
        "en", "fr", "ifrc",
    )

    assert TranslationResultCache.query.count() == 2


def test_put_cached_many_updates_existing_row(db_session):
    from app.services.translation.result_cache import get_cached_many, put_cached, put_cached_many

    put_cached("Hello", "en", "fr", "ifrc", "Bonjour (old)")
    put_cached_many([("Hello", "Bonjour (new)")], "en", "fr", "ifrc")

    assert get_cached_many(["Hello"], "en", "fr", "ifrc") == {"Hello": "Bonjour (new)"}


def test_term_hit_rate():
    assert simple_term_hit_rate("le point focal", "le point focal national", ["point focal"]) == 1.0
    assert simple_term_hit_rate("le point central", "le point focal national", ["point focal"]) == 0.0


def test_gold_set_not_ready_when_empty():
    assert gold_set_ready({"segments": []}) is False


def test_gold_fixture_exists_and_is_not_ready():
    from pathlib import Path

    from app.services.translation.gold_eval import DEFAULT_FIXTURE, load_gold_set

    assert DEFAULT_FIXTURE.exists() or (
        Path(__file__).resolve().parents[2] / "fixtures" / "translation_gold_set.json"
    ).exists()
    payload = load_gold_set()
    assert payload.get("segments")
    assert gold_set_ready(payload) is False


def test_website_french_locale_is_valid_json():
    from app.services.translation.catalog_hygiene import website_locale_status

    status = website_locale_status()
    assert status.get("fr") == "ok"


def test_dead_locales_are_pruned():
    from app.services.translation.catalog_hygiene import dead_locale_paths

    assert dead_locale_paths() == []


def test_filelock_status_reports_available_in_ci_and_dev():
    from app.services.translation.catalog_hygiene import filelock_status

    status = filelock_status()
    assert status["available"] is True


def test_hygiene_report_includes_filelock_protection():
    from app.services.translation.catalog_hygiene import hygiene_report

    report = hygiene_report()
    assert "filelock_protection" in report
    assert report["filelock_protection"]["available"] is True


def test_obsolete_duplicate_of_live_pot_string_is_not_removed():
    active, removed = classify_catalog_msgids(
        ["Focal Point", "Save"],
        ["Focal Point", "Save", "Focal Point"],
    )
    assert active == {"Focal Point", "Save"}
    assert removed == set()


def test_msgid_missing_from_pot_is_removed():
    active, removed = classify_catalog_msgids(["Save"], ["Save", "Old label"])
    assert "Save" in active
    assert removed == {"Old label"}


def test_msgid_missing_from_pot_but_still_in_source_is_not_removed():
    active, removed = classify_catalog_msgids(
        ["Save"],
        ["Save", "About 1 hour", "Old label"],
        ["Save", "About 1 hour"],
    )
    assert "About 1 hour" in active
    assert removed == {"Old label"}


def test_purge_removed_deletes_db_and_live_po_leftovers(db_session, monkeypatch, tmp_path):
    import polib

    from app.models.translation_quality import TranslationString
    from app.services.translation import catalog_service as catalog_mod
    from app.services.translation.catalog_service import msgid_hash, purge_removed_strings

    monkeypatch.setattr(catalog_mod, "load_pot_msgids", lambda: ({"Save"}, {}))
    monkeypatch.setattr(catalog_mod, "_catalog_locales", lambda: ["fr"])
    monkeypatch.setattr(
        "app.services.translation.catalog_source.load_source_msgids",
        lambda **_kwargs: {"Save"},
    )

    po_path = tmp_path / "messages.po"
    po = polib.POFile()
    po.append(polib.POEntry(msgid="Save", msgstr="Enregistrer"))
    po.append(polib.POEntry(msgid="Old label", msgstr="Ancien"))
    po.save(str(po_path))
    monkeypatch.setattr(
        "app.utils.i18n.translation_paths._translations_po_path",
        lambda _lang: str(po_path),
    )

    db_session.add(
        TranslationString(
            locale="fr",
            msgid="Old label",
            msgid_hash=msgid_hash("Old label"),
            msgstr="Ancien",
        )
    )
    db_session.add(
        TranslationString(
            locale="fr",
            msgid="Save",
            msgid_hash=msgid_hash("Save"),
            msgstr="Enregistrer",
        )
    )
    db_session.commit()

    result = purge_removed_strings()
    assert result["file_errors"] == []
    assert result["db_rows"] == 1
    assert result["entries_removed"] == 1
    assert TranslationString.query.filter_by(msgid="Old label").count() == 0
    assert TranslationString.query.filter_by(msgid="Save").count() == 1
    assert [entry.msgid for entry in polib.pofile(str(po_path))] == ["Save"]


def test_purge_removed_keeps_source_string_missing_from_pot(db_session, monkeypatch, tmp_path):
    import polib

    from app.models.translation_quality import TranslationString
    from app.services.translation import catalog_service as catalog_mod
    from app.services.translation.catalog_service import msgid_hash, purge_removed_strings

    monkeypatch.setattr(catalog_mod, "load_pot_msgids", lambda: ({"Save"}, {}))
    monkeypatch.setattr(catalog_mod, "_catalog_locales", lambda: ["fr"])
    monkeypatch.setattr(
        "app.services.translation.catalog_source.load_source_msgids",
        lambda **_kwargs: {"Save", "About 1 hour"},
    )

    po_path = tmp_path / "messages.po"
    po = polib.POFile()
    po.append(polib.POEntry(msgid="Save", msgstr="Enregistrer"))
    po.append(polib.POEntry(msgid="About 1 hour", msgstr="Environ 1 heure"))
    po.save(str(po_path))
    monkeypatch.setattr(
        "app.utils.i18n.translation_paths._translations_po_path",
        lambda _lang: str(po_path),
    )
    db_session.add(
        TranslationString(
            locale="fr",
            msgid="About 1 hour",
            msgid_hash=msgid_hash("About 1 hour"),
            msgstr="Environ 1 heure",
        )
    )
    db_session.commit()

    result = purge_removed_strings()
    assert result["db_rows"] == 0
    assert result["entries_removed"] == 0
    assert TranslationString.query.filter_by(msgid="About 1 hour").count() == 1
    assert "About 1 hour" in [entry.msgid for entry in polib.pofile(str(po_path))]


def test_purge_removed_refuses_when_source_scan_fails(db_session, monkeypatch, tmp_path):
    from app.models.translation_quality import TranslationString
    from app.services.translation import catalog_service as catalog_mod
    from app.services.translation.catalog_service import msgid_hash, purge_removed_strings

    monkeypatch.setattr(catalog_mod, "load_pot_msgids", lambda: ({"Save"}, {}))
    monkeypatch.setattr(catalog_mod, "_catalog_locales", lambda: ["fr"])
    monkeypatch.setattr(
        "app.services.translation.catalog_source.load_source_msgids",
        lambda **_kwargs: None,
    )
    db_session.add(
        TranslationString(
            locale="fr",
            msgid="Old label",
            msgid_hash=msgid_hash("Old label"),
            msgstr="Ancien",
        )
    )
    db_session.commit()

    result = purge_removed_strings()
    assert result["db_rows"] == 0
    assert TranslationString.query.filter_by(msgid="Old label").count() == 1


def test_purge_removed_single_skips_active_pot_msgid(db_session, monkeypatch, tmp_path):
    import polib

    from app.models.translation_quality import TranslationString
    from app.services.translation import catalog_service as catalog_mod
    from app.services.translation.catalog_service import msgid_hash, purge_removed_strings

    monkeypatch.setattr(catalog_mod, "load_pot_msgids", lambda: ({"Save"}, {}))
    monkeypatch.setattr(catalog_mod, "_catalog_locales", lambda: ["fr"])
    monkeypatch.setattr(
        "app.services.translation.catalog_source.load_source_msgids",
        lambda **_kwargs: {"Save"},
    )
    po_path = tmp_path / "messages.po"
    po = polib.POFile()
    po.append(polib.POEntry(msgid="Save", msgstr="Enregistrer"))
    po.save(str(po_path))
    monkeypatch.setattr(
        "app.utils.i18n.translation_paths._translations_po_path",
        lambda _lang: str(po_path),
    )
    db_session.add(
        TranslationString(
            locale="fr",
            msgid="Save",
            msgid_hash=msgid_hash("Save"),
            msgstr="Enregistrer",
        )
    )
    db_session.commit()

    result = purge_removed_strings(msgid="Save")
    assert result["db_rows"] == 0
    assert result["entries_removed"] == 0
    assert TranslationString.query.filter_by(msgid="Save").count() == 1


def test_chr_f_prefers_closer_hypothesis():
    assert chr_f("le point focal", "le point focal") > chr_f("le point central", "le point focal")


def test_glossary_term_repo_create_list_update_and_deactivate(db_session):
    from app.services.translation.glossary_terms import (
        GlossaryTermError,
        list_glossary_terms,
        update_glossary_term,
        upsert_glossary_term,
    )

    created = upsert_glossary_term(
        source_term="Focal Point",
        target_term="نقطة اتصال",
        target_lang="ar",
        tier="must",
    )
    assert created["source_term"] == "Focal Point"
    assert created["target_term"] == "نقطة اتصال"
    assert created["is_active"] is True

    listed = list_glossary_terms(target_lang="ar", search="Focal")
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == created["id"]

    updated = update_glossary_term(created["id"], target_term="نقاط اتصال", is_active=False)
    assert updated["target_term"] == "نقاط اتصال"
    assert updated["is_active"] is False
    assert list_glossary_terms(target_lang="ar")["total"] == 0
    assert list_glossary_terms(target_lang="ar", include_inactive=True)["total"] == 1

    try:
        upsert_glossary_term(source_term="", target_term="x", target_lang="fr")
        assert False, "expected invalid source"
    except GlossaryTermError as exc:
        assert str(exc) == "invalid_source"


def test_quality_dashboard_excludes_english_and_seeds_target_locales(db_session, app):
    from app.models.translation_quality import TranslationString
    from app.services.translation.catalog_service import (
        PROVENANCE_HUMAN,
        msgid_hash,
    )
    from app.services.translation.quality_metrics import quality_dashboard_payload

    db_session.add(
        TranslationString(
            locale="en",
            msgid="Hello",
            msgid_hash=msgid_hash("Hello"),
            msgstr="Hello",
            provenance=PROVENANCE_HUMAN,
            status="approved",
        )
    )
    db_session.add(
        TranslationString(
            locale="fr",
            msgid="Hello",
            msgid_hash=msgid_hash("Hello"),
            msgstr="Bonjour",
            provenance=PROVENANCE_HUMAN,
            status="approved",
        )
    )
    db_session.commit()

    with app.app_context():
        payload = quality_dashboard_payload()

    assert "en" not in payload["locales"]
    assert payload["locales"]["fr"]["total"] == 1
    assert payload["locales"]["fr"]["human_approved"] == 1
    assert payload["locales"]["fr"]["translated"] == 1
    assert payload["catalog_imported"] is True
    assert payload["human_approved_share_pct"] == 100.0
