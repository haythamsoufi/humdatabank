"""Google reCAPTCHA Enterprise token verification shared by the public suggestion/form endpoints
(moved from ``app.routes.api.indicator_bank_compat``; BE-7)."""

import requests
from flask import current_app


def verify_recaptcha_enterprise(token: str) -> bool:
    """Validate Google reCAPTCHA Enterprise token for suggestion submissions."""
    token = (token or "").strip()
    if not token:
        return False

    project = (current_app.config.get("RECAPTCHA_PROJECT_ID") or "").strip()
    api_key = (current_app.config.get("RECAPTCHA_API_KEY") or "").strip()
    site_key = (current_app.config.get("RECAPTCHA_SITE_KEY") or "").strip()
    expected_action = (current_app.config.get("RECAPTCHA_EXPECTED_ACTION") or "SendSuggestion").strip()
    threshold = float(current_app.config.get("RECAPTCHA_MIN_SCORE") or 0.5)

    if not project or not api_key:
        current_app.logger.warning(
            "reCAPTCHA validation skipped (RECAPTCHA_PROJECT_ID / RECAPTCHA_API_KEY not configured)"
        )
        return True

    url = (
        f"https://recaptchaenterprise.googleapis.com/v1/projects/{project}"
        f"/assessments?key={api_key}"
    )
    payload = {
        "event": {
            "token": token,
            "siteKey": site_key or None,
            "expectedAction": expected_action,
        }
    }
    try:
        resp = requests.post(url, json=payload, timeout=5)
        if not resp.ok:
            current_app.logger.warning("reCAPTCHA assessment HTTP %s: %s", resp.status_code, resp.text[:300])
            return False
        data = resp.json()
        token_props = data.get("tokenProperties") or {}
        if not token_props.get("valid"):
            return False
        if token_props.get("action") and token_props.get("action") != expected_action:
            return False
        score = (data.get("riskAnalysis") or {}).get("score", 0)
        return float(score) >= threshold
    except Exception as exc:
        current_app.logger.warning("reCAPTCHA validation failed: %s", exc)
        return False
