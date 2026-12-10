"""Tables of the NSD plugin. Prefix ``nsd_``. The project registry itself is core (``app.models.projects``)."""

from __future__ import annotations

from app.extensions import db
from app.utils.common.datetime_helpers import utcnow


class NsdDeadlineMark(db.Model):
    """One mark on the Deadlines tab: the chase email (``mail``) or the follow-up (``followup``) of one report.

    ``sent_on`` is the day the email went out, as entered by the NSD admin; ``marked_by``/``marked_at`` record who
    entered it and when. Removing the mark deletes the row (the activity log keeps the request).
    """

    __tablename__ = "nsd_deadline_mark"

    id = db.Column(db.Integer, primary_key=True)
    assignment_entity_status_id = db.Column(
        db.Integer, db.ForeignKey("assignment_entity_status.id", ondelete="CASCADE"), nullable=False
    )
    kind = db.Column(db.String(16), nullable=False)
    sent_on = db.Column(db.Date, nullable=False)
    marked_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    marked_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.UniqueConstraint("assignment_entity_status_id", "kind", name="uq_nsd_deadline_mark_report_kind"),
    )


class NsdImportOwnership(db.Model):
    """What the master import last wrote for one report cycle (an ``AssignedForm``).

    A later import overwrites due date, active flag or audience only while the Databank value still matches this
    row. An admin edit is kept. One row per cycle, so concurrent imports do not share a JSON document.
    """

    __tablename__ = "nsd_import_ownership"

    id = db.Column(db.Integer, primary_key=True)
    assigned_form_id = db.Column(
        db.Integer, db.ForeignKey("assigned_form.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    due_value = db.Column(db.String(10), nullable=True)
    active_value = db.Column(db.Boolean, nullable=True)
    audience_value = db.Column(db.JSON, nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
