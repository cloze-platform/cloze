"""A researcher's study pages (services/study_pages.py): add, edit, show or
hide, put in order and delete. Each researcher sees and changes only their
own; anyone else's is "not found". Every change is in the audit log with
its values before and after."""
import time

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user

from ..extensions import db
from ..models import StudyPage
from ..services.study_pages import apply_page_fields, own_pages
from ..utils.decorators import role_required
from .provider import _log_provider_action, audit_changes, audit_values

study_pages_bp = Blueprint("study_pages", __name__)

FIELDS = ('title', 'body_md', 'hidden')


def _own_page_or_404(page_id):
    page = db.session.get(StudyPage, page_id)
    if page is None or page.owner_id != current_user.id or page.deleted_at is not None:
        abort(404)
    return page


@study_pages_bp.route("/api/provider/study-pages", methods=["GET"])
@role_required("provider")
def list_pages():
    return jsonify({"pages": [p.to_dict() for p in own_pages(current_user.id)]})


@study_pages_bp.route("/api/provider/study-pages", methods=["POST"])
@role_required("provider")
def create_page():
    """A new page, last in the order. It starts hidden unless the request
    says otherwise, so it can be read with a test participant first."""
    pages = own_pages(current_user.id).all()
    if len(pages) >= StudyPage.PAGE_LIMIT:
        return jsonify({"error": f"A study can have up to {StudyPage.PAGE_LIMIT} pages."}), 400
    data = request.json or {}
    page = StudyPage(owner_id=current_user.id, body_md="", hidden=True,
                     position=max((p.position for p in pages), default=-1) + 1)
    try:
        apply_page_fields(page, data, current_user)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db.session.add(page)
    db.session.flush()
    _log_provider_action("study_page_created", "study_page", page.id,
                         {"title": page.title, "changes": audit_changes(dict.fromkeys(FIELDS), page)})
    db.session.commit()
    return jsonify(page.to_dict()), 201


@study_pages_bp.route("/api/provider/study-pages/<int:page_id>", methods=["PUT"])
@role_required("provider")
def update_page(page_id):
    page = _own_page_or_404(page_id)
    before = audit_values(page, FIELDS)
    try:
        apply_page_fields(page, request.json or {}, current_user)
    except ValueError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 400
    changes = audit_changes(before, page)
    if changes:
        _log_provider_action("study_page_updated", "study_page", page.id, {"title": page.title, "changes": changes})
    db.session.commit()
    return jsonify(page.to_dict())


@study_pages_bp.route("/api/provider/study-pages/<int:page_id>", methods=["DELETE"])
@role_required("provider")
def delete_page(page_id):
    """Participants stop seeing the page at their next page load. The text
    is kept."""
    page = _own_page_or_404(page_id)
    page.deleted_at = time.time()
    _log_provider_action("study_page_deleted", "study_page", page.id,
                         {"title": page.title, "changes": {"deleted": [False, True]}})
    db.session.commit()
    return jsonify({"status": "success"})


@study_pages_bp.route("/api/provider/study-pages/order", methods=["PUT"])
@role_required("provider")
def reorder_pages():
    """Put the pages in a new order: {"page_ids": [...]}, each of the
    researcher's pages exactly once."""
    pages = own_pages(current_user.id).all()
    ids = (request.json or {}).get("page_ids")
    if (not isinstance(ids, list) or any(not isinstance(i, int) or isinstance(i, bool) for i in ids)
            or sorted(ids) != sorted(p.id for p in pages)):
        return jsonify({"error": "page_ids must list each of your pages once."}), 400
    before = [p.id for p in pages]
    by_id = {p.id: p for p in pages}
    for index, page_id in enumerate(ids):
        by_id[page_id].position = index
    if ids != before:
        _log_provider_action("study_pages_reordered", "study_page", None, {"changes": {"order": [before, ids]}})
    db.session.commit()
    return jsonify({"pages": [p.to_dict() for p in own_pages(current_user.id)]})
