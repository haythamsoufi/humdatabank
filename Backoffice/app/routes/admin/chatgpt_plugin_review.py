"""Temporary admin upload for the ChatGPT plugin review walkthrough."""

from flask import Blueprint, flash, redirect, render_template, request, url_for

from app.routes.admin.shared import admin_required, system_manager_required
from app.services.public.chatgpt_plugin_review import (
    local_review_demo_path,
    review_demo_in_storage,
    save_review_demo_upload,
)

bp = Blueprint("chatgpt_plugin_review", __name__, url_prefix="/admin")


@bp.route("/chatgpt-plugin/review-demo", methods=["GET", "POST"])
@admin_required
@system_manager_required
def review_demo_upload():
    """Upload the public review MP4 into durable storage."""
    if request.method == "POST":
        error = save_review_demo_upload(request.files.get("video"))
        if error:
            flash(error, "warning")
        else:
            flash("Review walkthrough saved to storage.", "success")
        return redirect(url_for("chatgpt_plugin_review.review_demo_upload"))

    stored = review_demo_in_storage()
    local_path = local_review_demo_path()
    return render_template(
        "admin/chatgpt_plugin_review_demo.html",
        stored=stored,
        local_available=local_path.is_file(),
        public_url=url_for("public.chatgpt_plugin_review_demo", _external=True),
    )
