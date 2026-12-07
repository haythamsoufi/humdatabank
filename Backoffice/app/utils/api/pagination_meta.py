# -*- coding: utf-8 -*-
"""The one pagination metadata block shared by mobile list routes and ``/api/v1/indicator-bank``.

DB-free on purpose (``api_pagination`` imports models); import this from any surface.
"""
from __future__ import annotations


def page_meta(total, page, per_page) -> dict:
    """``{'total', 'page', 'per_page', 'total_pages'}`` for a paged list."""
    total = int(total or 0)
    return {
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': -(-total // per_page) if per_page else 0,
    }
