# Backoffice/app/routes/api/mobile/admin_org.py
"""Admin organization routes: NS branches, sub-branches, structure."""

from flask import request, current_app

from app.utils.mobile.mobile_auth import mobile_auth_required
from app.utils.mobile.mobile_responses import (
    mobile_ok, mobile_not_found, mobile_server_error, mobile_pagination_params, mobile_page_meta,
)
from app.routes.api.mobile import mobile_bp


# Org lists are paged so no call is unbounded (`page`/`per_page`; default 2000, max 5000).
ORG_LIST_DEFAULT_PER_PAGE = 2000
ORG_LIST_MAX_PER_PAGE = 5000


def _org_page():
    return mobile_pagination_params(
        request.args, default_per_page=ORG_LIST_DEFAULT_PER_PAGE, max_per_page=ORG_LIST_MAX_PER_PAGE,
    )


@mobile_bp.route('/admin/org/branches/<int:country_id>', methods=['GET'])
@mobile_auth_required(permission='admin.organization.manage')
def list_branches(country_id):
    """List NS branches for a country (admin only — consistent with /admin/org/structure)."""
    from app.models import NSBranch

    page, per_page = _org_page()
    query = NSBranch.query.filter_by(country_id=country_id)
    total = query.count()
    branches = query.order_by(NSBranch.name.asc()).offset((page - 1) * per_page).limit(per_page).all()
    return mobile_ok(
        data={
            'branches': [
                {'id': b.id, 'name': b.name, 'code': getattr(b, 'code', None)}
                for b in branches
            ],
        },
        meta=mobile_page_meta(total, page, per_page),
    )


@mobile_bp.route('/admin/org/subbranches/<int:branch_id>', methods=['GET'])
@mobile_auth_required(permission='admin.organization.manage')
def list_subbranches(branch_id):
    """List NS sub-branches for a branch (admin only — consistent with /admin/org/structure)."""
    from app.models import NSSubBranch

    page, per_page = _org_page()
    query = NSSubBranch.query.filter_by(branch_id=branch_id)
    total = query.count()
    subbranches = query.order_by(NSSubBranch.name.asc()).offset((page - 1) * per_page).limit(per_page).all()
    return mobile_ok(
        data={
            'subbranches': [
                {'id': s.id, 'name': s.name, 'code': getattr(s, 'code', None), 'branch_id': s.branch_id}
                for s in subbranches
            ],
        },
        meta=mobile_page_meta(total, page, per_page),
    )


@mobile_bp.route('/admin/org/structure', methods=['GET'])
@mobile_auth_required(permission='admin.organization.manage')
def org_structure():
    """Organization entities as flat lists per type (countries, branches, subbranches)."""
    from app.models import Country, NSBranch, NSSubBranch

    page, per_page = _org_page()
    offset = (page - 1) * per_page
    try:
        countries_q = Country.query.order_by(Country.name.asc()).limit(ORG_LIST_MAX_PER_PAGE).all()
        branches_total = NSBranch.query.count()
        subbranches_total = NSSubBranch.query.count()
        branches_q = NSBranch.query.order_by(NSBranch.name.asc()).offset(offset).limit(per_page).all()
        subbranches_q = NSSubBranch.query.order_by(NSSubBranch.name.asc()).offset(offset).limit(per_page).all()

        country_names = {c.id: c.name for c in countries_q}
        if branches_q:
            missing = {b.country_id for b in branches_q} - set(country_names)
            if missing:
                country_names.update({c.id: c.name for c in Country.query.filter(Country.id.in_(missing)).all()})

        countries = [
            {'id': c.id, 'name': c.name, 'code': getattr(c, 'iso3', None)}
            for c in countries_q
        ]
        branches = [
            {
                'id': b.id, 'name': b.name, 'code': getattr(b, 'code', None),
                'country_id': b.country_id,
                'country_name': country_names.get(b.country_id, ''),
            }
            for b in branches_q
        ]
        subbranches = [
            {
                'id': s.id, 'name': s.name, 'code': getattr(s, 'code', None),
                'branch_id': s.branch_id,
            }
            for s in subbranches_q
        ]

        return mobile_ok(
            data={
                'countries': countries,
                'branches': branches,
                'subbranches': subbranches,
                'active_tab': 'countries',
            },
            meta={
                'page': page,
                'per_page': per_page,
                'branches_total': branches_total,
                'subbranches_total': subbranches_total,
            },
        )
    except Exception as e:
        current_app.logger.error("org_structure: %s", e, exc_info=True)
        return mobile_server_error()
