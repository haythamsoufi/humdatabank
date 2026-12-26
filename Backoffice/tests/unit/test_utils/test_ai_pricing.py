"""
Unit tests for app.utils.ai.ai_pricing (centralized model pricing).
"""

import pytest


class TestAIPricing:
    """Tests for get_chat_pricing, get_embedding_pricing, estimate_chat_cost."""

    def test_get_chat_pricing_exact_model(self):
        """Exact model name returns correct per-token pricing."""
        from app.utils.ai.ai_pricing import get_chat_pricing

        p = get_chat_pricing("gpt-5-mini")
        assert "input" in p
        assert "output" in p
        assert 0 < p["input"] < 1
        assert 0 < p["output"] < 1

    def test_get_chat_pricing_fallback_pattern(self):
        """Unknown model falls back by pattern (e.g. gpt-5 -> gpt-5-mini)."""
        from app.utils.ai.ai_pricing import get_chat_pricing

        p = get_chat_pricing("gpt-5-some-variant")
        assert "input" in p
        assert "output" in p

    def test_estimate_chat_cost(self):
        """estimate_chat_cost returns non-negative USD."""
        from app.utils.ai.ai_pricing import estimate_chat_cost

        cost = estimate_chat_cost("gpt-5-mini", 1000, 500)
        assert isinstance(cost, (int, float))
        assert cost >= 0

    def test_get_embedding_pricing_exact_model(self):
        """Embedding model returns per-token cost."""
        from app.utils.ai.ai_pricing import get_embedding_pricing

        per_token = get_embedding_pricing("text-embedding-3-small")
        assert isinstance(per_token, (int, float))
        assert per_token >= 0

    def test_get_embedding_pricing_unknown_fallback(self):
        """Unknown embedding model falls back to default."""
        from app.utils.ai.ai_pricing import get_embedding_pricing

        per_token = get_embedding_pricing("unknown-model")
        assert per_token >= 0

    def test_chat_pricing_override_from_config(self):
        """AI_MODEL_PRICING config override is used when in app context."""
        from flask import Flask

        from app.utils.ai.ai_pricing import get_chat_pricing, _get_config_overrides

        # A local app keeps this test runnable in the DB-free guard suite (--noconftest).
        app = Flask(__name__)
        previous = app.config.get("AI_MODEL_PRICING")
        with app.app_context():
            app.config["AI_MODEL_PRICING"] = {
                "chat": {
                    "gpt-5-mini": {"input": 1.0, "output": 2.0},
                },
            }
            try:
                # Force re-read (module caches _ENABLED, not overrides)
                p = get_chat_pricing("gpt-5-mini")
                # Override is per 1M tokens, we return per-token
                assert p["input"] == 1.0 / 1_000_000
                assert p["output"] == 2.0 / 1_000_000
            finally:
                if previous is None:
                    app.config.pop("AI_MODEL_PRICING", None)
                else:
                    app.config["AI_MODEL_PRICING"] = previous


class TestAIPricingFailClosed:
    """AI-16: unknown models are never priced as the cheapest tier."""

    @pytest.fixture(autouse=True)
    def _reset_warned(self):
        from app.utils.ai import ai_pricing

        ai_pricing._WARNED_MODELS.clear()
        yield
        ai_pricing._WARNED_MODELS.clear()

    @pytest.mark.parametrize("model", ["gpt-5.1", "gpt-5.3-codex", "gpt-5-some-variant", "o9-ultra", "", None])
    def test_unknown_models_priced_at_or_above_flagship(self, model):
        from app.utils.ai.ai_pricing import CONSERVATIVE_UNKNOWN_CHAT_PRICING, get_chat_pricing

        p = get_chat_pricing(model)
        assert p["input"] >= CONSERVATIVE_UNKNOWN_CHAT_PRICING["input"] / 1_000_000
        assert p["output"] >= CONSERVATIVE_UNKNOWN_CHAT_PRICING["output"] / 1_000_000
        mini = get_chat_pricing("gpt-5-mini")
        assert p["input"] > mini["input"] and p["output"] > mini["output"]

    def test_unknown_pro_variant_uses_pro_rate(self):
        from app.utils.ai.ai_pricing import get_chat_pricing

        assert get_chat_pricing("gpt-5.9-pro") == get_chat_pricing("gpt-5.2-pro")

    def test_unknown_model_logs_warning_once(self, caplog):
        import logging

        from app.utils.ai.ai_pricing import get_chat_pricing

        with caplog.at_level(logging.WARNING, logger="app.utils.ai.ai_pricing"):
            get_chat_pricing("gpt-5.7")
            get_chat_pricing("gpt-5.7")
        warnings = [r for r in caplog.records if "unknown chat model" in r.getMessage()]
        assert len(warnings) == 1

    @pytest.mark.parametrize(
        "model,expected",
        [
            ("gpt-5-mini", 0.25),
            ("GPT-5-Mini", 0.25),
            ("gpt-6.1-terra", 1.00),
            ("gpt-5.2", 1.75),
            ("gpt-4o-2024-08-06", 2.50),
            ("gpt-4o-mini-2024-07-18", 0.15),
            ("gpt-4.1-mini", 0.40),
        ],
    )
    def test_known_models_and_snapshots_keep_exact_rate(self, model, expected, caplog):
        import logging

        from app.utils.ai.ai_pricing import get_chat_pricing

        with caplog.at_level(logging.WARNING, logger="app.utils.ai.ai_pricing"):
            p = get_chat_pricing(model)
        assert p["input"] == pytest.approx(expected / 1_000_000)
        assert not caplog.records

    def test_gpt41_mini_not_priced_as_4o_mini(self):
        from app.utils.ai.ai_pricing import get_chat_pricing

        assert get_chat_pricing("gpt-4.1-mini")["input"] > get_chat_pricing("gpt-4o-mini")["input"]

    def test_unknown_embedding_uses_highest_known_rate(self):
        from app.utils.ai.ai_pricing import DEFAULT_EMBEDDING_PRICING, get_embedding_pricing

        assert get_embedding_pricing("mystery-embed") == max(DEFAULT_EMBEDDING_PRICING.values()) / 1_000_000