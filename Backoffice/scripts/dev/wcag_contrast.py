"""WCAG 2.x contrast helper for the brand palette (FE-9).

Run ``python scripts/dev/wcag_contrast.py`` to print the ratios the palette in
``assets/tailwind.config.js`` / ``app/static/css/theme.css`` is expected to satisfy.
"""
from __future__ import annotations


def _channel(c: int) -> float:
    s = c / 255.0
    return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


# (label, foreground, background, minimum ratio). AA: 4.5 normal text, 3.0 large text/UI.
PALETTE_CHECKS = (
    ("primary-600 button, white text", "#ffffff", "#0f766e", 4.5),
    ("primary-700 hover, white text", "#ffffff", "#115e59", 4.5),
    ("success-600 button, white text", "#ffffff", "#15803d", 4.5),
    ("success-700 hover, white text", "#ffffff", "#166534", 4.5),
    ("text-gray-400 (remapped gray-500) on white", "#6b7280", "#ffffff", 4.5),
    ("text-gray-400 (remapped) on gray-50", "#6b7280", "#f9fafb", 4.5),
    ("text-gray-500 on white", "#6b7280", "#ffffff", 4.5),
    ("primary-600 text on white", "#0f766e", "#ffffff", 4.5),
    ("success-600 text on white", "#15803d", "#ffffff", 4.5),
)

LEGACY_FAILURES = (
    ("old blue/teal-600, white text", "#ffffff", "#0d9488"),
    ("old green-600, white text", "#ffffff", "#16a34a"),
    ("old text-gray-400 on white", "#9ca3af", "#ffffff"),
)


def main() -> int:
    ok = True
    for label, fg, bg, minimum in PALETTE_CHECKS:
        ratio = contrast_ratio(fg, bg)
        status = "PASS" if ratio >= minimum else "FAIL"
        ok = ok and ratio >= minimum
        print(f"{status}  {ratio:5.2f}:1  (min {minimum})  {label}")
    print("-- previous palette (for reference) --")
    for label, fg, bg in LEGACY_FAILURES:
        print(f"      {contrast_ratio(fg, bg):5.2f}:1  {label}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
