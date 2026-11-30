"""A researcher's speakers: the characters their chats' replies can be split
between (see services/speakers.py). Each researcher sees and changes only
their own; anyone else's is "not found". Each one lists the exercises whose
cast has it (used_in), and one that's in use can't be deleted."""
import time

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user

from ..extensions import db
from ..models import FlowChat, FlowPhase, Speaker, StudyFlow
from ..services import reach
from ..services.speakers import apply_speaker_fields
from ..utils.decorators import role_required
from .provider import _log_provider_action, audit_changes, audit_values

speakers_bp = Blueprint("speakers", __name__)


def _own_speakers():
    return (Speaker.query.filter(Speaker.owner_id == current_user.id, Speaker.deleted_at.is_(None))
            .order_by(Speaker.order_index, Speaker.id))


def _own_speaker_or_404(speaker_id):
    speaker = db.session.get(Speaker, speaker_id)
    if speaker is None or speaker.owner_id != current_user.id or speaker.deleted_at is not None:
        abort(404)
    return speaker


def _used_in():
    """{speaker id: [{chat_id, title, flow}]}: the researcher's exercises whose
    cast has each speaker. Casts are JSON lists on FlowChat, so this reads the
    researcher's own exercises and looks inside."""
    rows = (db.session.query(FlowChat, StudyFlow.name)
            .join(FlowPhase, FlowChat.phase_id == FlowPhase.id)
            .join(StudyFlow, FlowPhase.flow_id == StudyFlow.id)
            .filter(StudyFlow.provider_id == current_user.id, FlowChat.speaker_ids.isnot(None))
            .order_by(StudyFlow.name, FlowChat.title).all())
    used = {}
    for chat, flow in rows:
        for speaker_id in dict.fromkeys(chat.cast_ids):
            used.setdefault(speaker_id, []).append({"chat_id": chat.id, "title": chat.title, "flow": flow})
    return used


def in_use_message(name, used):
    """Why something in use can't be deleted, naming the exercises."""
    titles = ", ".join(u["title"] for u in used)
    count = f"{len(used)} exercise{'s' if len(used) != 1 else ''}"
    return f"{name} is in {count}: {titles}. Remove it from {'them' if len(used) != 1 else 'that exercise'} first."


@speakers_bp.route("/api/provider/speakers", methods=["GET"])
@role_required("provider")
def list_speakers():
    used = _used_in()
    return jsonify({"speakers": [s.to_dict(used.get(s.id, [])) for s in _own_speakers()]})


@speakers_bp.route("/api/provider/speakers", methods=["POST"])
@role_required("provider")
def create_speaker():
    data = request.json or {}
    # No ORDER BY with an aggregate: Postgres refuses it (SQLite doesn't care).
    last = (db.session.query(db.func.max(Speaker.order_index))
            .filter(Speaker.owner_id == current_user.id, Speaker.deleted_at.is_(None)).scalar())
    speaker = Speaker(owner_id=current_user.id, order_index=(last if last is not None else -1) + 1)
    try:
        apply_speaker_fields(speaker, data, current_user)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db.session.add(speaker)
    db.session.flush()
    _log_provider_action("speaker_created", "speaker", speaker.id, {"name": speaker.name})
    db.session.commit()
    return jsonify(speaker.to_dict([])), 201


@speakers_bp.route("/api/provider/speakers/<int:speaker_id>", methods=["PUT"])
@role_required("provider")
def update_speaker(speaker_id):
    speaker = _own_speaker_or_404(speaker_id)
    before = audit_values(speaker, ('name', 'role', 'picture_asset_id'))
    try:
        apply_speaker_fields(speaker, request.json or {}, current_user)
    except ValueError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 400
    _log_provider_action("speaker_updated", "speaker", speaker.id,
                         {"name": speaker.name, "changes": audit_changes(before, speaker)})
    db.session.commit()
    return jsonify(speaker.to_dict(_used_in().get(speaker.id, [])))


@speakers_bp.route("/api/provider/speakers/<int:speaker_id>", methods=["DELETE"])
@role_required("provider")
def delete_speaker(speaker_id):
    """Remove a speaker that no exercise's cast has (409 naming them if one
    does). Replies already shown keep their text, which still has the name."""
    speaker = _own_speaker_or_404(speaker_id)
    used = _used_in().get(speaker.id)
    if used:
        return jsonify({"error": in_use_message(speaker.name, used), "used_in": used}), 409
    speaker.deleted_at = time.time()
    _log_provider_action("speaker_deleted", "speaker", speaker.id, {"name": speaker.name})
    db.session.commit()
    return jsonify({"status": "success"})


@speakers_bp.route("/api/provider/speaker-order", methods=["PUT"])
@role_required("provider")
def reorder_speakers():
    """{"speaker_ids": [...]}: every one of the researcher's speakers, once."""
    ids = (request.json or {}).get("speaker_ids")
    speakers = _own_speakers().all()
    if (not isinstance(ids, list) or any(not isinstance(i, int) or isinstance(i, bool) for i in ids)
            or sorted(ids) != sorted(s.id for s in speakers)):
        return jsonify({"error": "speaker_ids must list each of your speakers once."}), 400
    by_id = {s.id: s for s in speakers}
    for index, speaker_id in enumerate(ids):
        by_id[speaker_id].order_index = index
    db.session.commit()
    used = _used_in()
    return jsonify({"speakers": [s.to_dict(used.get(s.id, [])) for s in _own_speakers()]})


@speakers_bp.route("/api/provider/speakers/<int:speaker_id>/reach", methods=["GET"])
@role_required("provider")
def speaker_reach(speaker_id):
    """Who changing a character reaches: everyone who has any exercise whose
    cast has it (?fields=name,role,picture_asset_id)."""
    speaker = _own_speaker_or_404(speaker_id)
    used = _used_in().get(speaker.id, [])
    fields = [f for f in (x.strip() for x in request.args.get("fields", "").split(",")) if f]
    try:
        report = reach.for_shared("speaker", [u["chat_id"] for u in used], fields)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({**report, "used_in": used})
