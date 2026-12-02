"""Move the answers of the old action point repeat sections into the two tables of the follow-up section.

Run once on environments whose quarterly reports were filled or imported before the follow-up section became two
tables (``flask nsd-convert-action-points``). Reports that already have an answer in the table are left alone.
"""
from typing import Dict

from app import db
from app.models import FormData, FormItem, FormSection, RepeatGroupData, RepeatGroupInstance

from plugins.nsd_projects.importer.apply import matrix_rows

OLD_TO_NEW = (
    ("Last quarter action points (optional)", "Last quarter action points",
     {"Action point": "Action Points", "Follow up / comments": "Follow up/comments"}),
    ("Next quarter action points (optional)", "Next quarter action points",
     {"Action point": "Action Points", "By whom (names)": "By whom (Names)", "By when": "By when"}),
)


def convert(dry_run: bool = False) -> Dict[str, int]:
    stats = {"sections": 0, "reports": 0}
    for old_name, new_label, columns in OLD_TO_NEW:
        for section in FormSection.query.filter(db.func.lower(FormSection.name) == old_name.lower()).all():
            target = FormItem.query.filter_by(version_id=section.version_id, label=new_label, archived=False).first()
            if target is None:
                continue
            stats["sections"] += 1
            labels = {i.id: i.label for i in FormItem.query.filter_by(section_id=section.id).all()}
            instances = (RepeatGroupInstance.query.filter_by(section_id=section.id)
                         .order_by(RepeatGroupInstance.assignment_entity_status_id, RepeatGroupInstance.instance_number).all())
            rows_by_report: Dict[int, list] = {}
            for inst in instances:
                row = {}
                for d in RepeatGroupData.query.filter_by(repeat_instance_id=inst.id).all():
                    column = columns.get(labels.get(d.form_item_id))
                    value = (d.value or "").strip() if getattr(d, "value", None) else ""
                    if column and value:
                        row[column] = value
                if row:
                    rows_by_report.setdefault(inst.assignment_entity_status_id, []).append(row)
            for aes_id, rows in rows_by_report.items():
                answer = FormData.query.filter_by(assignment_entity_status_id=aes_id, form_item_id=target.id).first()
                if answer is not None and answer.disagg_data:
                    continue
                if answer is None:
                    answer = FormData(assignment_entity_status_id=aes_id, form_item_id=target.id)
                    db.session.add(answer)
                answer.value = None
                answer.numeric_value = None
                answer.disagg_data = matrix_rows(rows)
                answer.disagg_type = "matrix"
                stats["reports"] += 1
    if dry_run:
        db.session.rollback()
    else:
        db.session.commit()
    return stats
