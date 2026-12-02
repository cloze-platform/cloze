"""The researcher's study as one outline, for the Study Design screen.

A study is the researcher's account. Its flows stay underneath, but the
screen shows groups (FlowPhase), each with when it's available, and their
exercises (FlowChat). Flows are plumbing: a "from the start" group lives in
the account's always-available flow, a "days N to M" group in its dated
(phased) flow, and each repeating group is a recurring flow of its own.

Participants join the study as a whole: they're enrolled in each of the
account's flows that can take them.
"""
import io
import json
import secrets
import time

from flask import Blueprint, abort, jsonify, request, send_file
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import ChatWindow, FlowChat, FlowEnrollment, FlowPhase, Model, StudyFlow, User
from ..services import reach, readiness, study_export, test_participants
from ..utils.decorators import role_required
from ..utils.passwords import validate_password
from .provider import (_enroll_in_flow, _log_provider_action, _phase_days, _phase_text, _whole_number,
                       _withdraw_from_flow, add_phase, can_enroll, hidden_value, named_by_flow, MAX_CYCLES,
                       MAX_DAYS)

study_bp = Blueprint("study", __name__)

START, DAYS, REPEAT = "start", "days", "repeat"
DATED_FLOW_NAME = "Dated groups"


def _flows():
    return StudyFlow.query.filter_by(provider_id=current_user.id).order_by(StudyFlow.id).all()


def timing(flow, phase):
    """{kind, start_day, end_day, cadence_days, cycle_count} for a group."""
    if flow.flow_type == "recurring":
        return {"kind": REPEAT, "cadence_days": flow.cadence_days or 7, "cycle_count": flow.cycle_count or 1}
    if flow.flow_type == "phased" and (phase.start_day or phase.end_day):
        return {"kind": DAYS, "start_day": phase.start_day or 0, "end_day": phase.end_day}
    return {"kind": START}


def when(t):
    """When a group is available, in plain words."""
    if t["kind"] == REPEAT:
        times = "once" if t["cycle_count"] == 1 else f"{t['cycle_count']} times"
        return f"every {t['cadence_days']} days, {times}"
    if t["kind"] == DAYS:
        start, end = t["start_day"], t["end_day"]
        if end is None:
            return f"from day {start}"
        return f"until day {end}" if start == 0 else f"days {start}–{end}"
    return "from the start"


def _problems(chat, allowed):
    codes = readiness.problems(current_user.id, chat.model, chat, allowed)
    return [{"code": c, "message": readiness.MESSAGES[c], "blocking": c in readiness.BLOCKING} for c in codes]


def _group(flow, phase, allowed):
    t = timing(flow, phase)
    people, under_way = reach.phase_counts(phase)
    exercises = []
    for chat in sorted(phase.chats, key=lambda c: (c.order_index or 0, c.id)):
        has, going = reach.chat_counts(chat)
        exercises.append({**chat.to_dict(), "problems": _problems(chat, allowed),
                          "participants": has, "under_way": going})
    return {
        "id": phase.id, "flow_id": flow.id, "flow_type": flow.flow_type,
        # The name participants see: a one-group flow goes by the flow's name.
        "name": flow.name if named_by_flow(flow) else phase.name,
        "description": phase.description, "order_index": phase.order_index,
        "timing": t, "when": when(t), "participants": people, "under_way": under_way,
        "hidden": bool(phase.hidden),
        "can_move": flow.flow_type != "recurring" and len(flow.phases) > 1,
        "exercises": exercises,
    }


def usable_models(allowed):
    """The models this account may choose: turned on, and allowed. (Not
    whether each answers right now: that changes with every outage.)"""
    return [m for m in Model.query.filter_by(visible=True).order_by(Model.name, Model.id)
            if allowed is None or m.id in allowed]


def default_model_id(flows, allowed):
    """The model a new exercise starts with: the study's most recent
    exercise's, when it's still usable, else the first model the account
    may use."""
    usable = usable_models(allowed)
    ids = {m.id for m in usable}
    chats = [c for f in flows for p in f.phases for c in p.chats]
    for chat in sorted(chats, key=lambda c: c.id, reverse=True):
        if chat.model_id in ids:
            return chat.model_id
    return usable[0].id if usable else None


@study_bp.route("/api/provider/study", methods=["GET"])
@role_required("provider")
def get_study():
    """The study's outline: every group in order, with when it's available,
    and its exercises, each with whether it's ready and who has it."""
    flows = _flows()
    allowed = readiness.allowed_model_ids(current_user.id)
    groups = [_group(flow, phase, allowed) for flow in flows for phase in flow.phases]
    return jsonify({"groups": groups, "default_model_id": default_model_id(flows, allowed),
                    "models": [{"id": m.id, "name": m.name} for m in usable_models(allowed)]})


def _flow_for(kind, name, data):
    """The flow a new group of this kind goes in (see the module docstring),
    created when there isn't one yet."""
    if kind == REPEAT:
        flow = StudyFlow(provider_id=current_user.id, name=name, flow_type="recurring",
                         cadence_days=_whole_number(data, "cadence_days", 1, MAX_DAYS) or 7,
                         cycle_count=_whole_number(data, "cycle_count", 1, MAX_CYCLES) or 1)
    else:
        flow_type = "always" if kind == START else "phased"
        existing = next((f for f in _flows() if f.flow_type == flow_type), None)
        if existing is not None:
            return existing
        flow = StudyFlow(provider_id=current_user.id, flow_type=flow_type,
                         name=name if kind == START else DATED_FLOW_NAME)
    db.session.add(flow)
    db.session.flush()
    _log_provider_action("flow_created", "study_flow", flow.id, {"name": flow.name, "type": flow.flow_type})
    return flow


@study_bp.route("/api/provider/study/groups", methods=["POST"])
@role_required("provider")
def create_group():
    """Add a group: {name, description?, timing: {kind: start|days|repeat,
    start_day, end_day, cadence_days, cycle_count}, hidden?}. Study Design
    sends hidden: true, so a new group is hidden until the team shows it."""
    data = request.json or {}
    t = data.get("timing") if isinstance(data.get("timing"), dict) else {}
    kind = t.get("kind")
    if kind not in (START, DAYS, REPEAT):
        return jsonify({"error": "Choose when the group is available."}), 400
    try:
        name = _phase_text(data, "name", FlowPhase.NAME_LIMIT, required=True)
        description = _phase_text(data, "description", FlowPhase.DESCRIPTION_LIMIT)
        hidden = hidden_value(data)
        flow = _flow_for(kind, name, t)
        if kind == DAYS:
            start_day, end_day = _phase_days(flow, {"start_day": t.get("start_day", 0), "end_day": t.get("end_day")},
                                             0, None)
        else:
            start_day, end_day = 0, None
    except ValueError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 400

    only = flow.phases[0] if len(flow.phases) == 1 else None
    if only is not None and not only.chats and (kind == REPEAT or only.name == FlowPhase.DEFAULT_ALWAYS_NAME):
        # A new flow's own first group, or the account's untouched default
        # one: this group takes its place.
        only.name, only.description, only.start_day, only.end_day = name, description, start_day, end_day
        only.hidden = hidden
        flow.name = name if named_by_flow(flow) else flow.name
        phase = only
    elif kind == REPEAT:
        phase = add_phase(flow, name, description, hidden=hidden)
    else:
        phase = add_phase(flow, name, description, start_day, end_day, hidden=hidden)
    db.session.commit()
    return jsonify(_group(flow, phase, readiness.allowed_model_ids(current_user.id))), 201


# ── Participants ───────────────────────────────────────────────

def _researchers_participants():
    """The researcher's participants, without their test participants."""
    ids = [pp.patient_id for pp in current_user.patients]
    return (User.query.filter(User.id.in_(ids), User.is_test.isnot(True)).order_by(User.username).all()
            if ids else [])


@study_bp.route("/api/provider/study/participants", methods=["GET"])
@role_required("provider")
def study_participants():
    """Each of the researcher's participants: whether they're in the study,
    and the groups they have, with each one's status."""
    flows = _flows()
    names = {p.id: (f.name if named_by_flow(f) else p.name) for f in flows for p in f.phases}
    hidden = {p.id for f in flows for p in f.phases if p.hidden}
    active = {(e.flow_id, e.patient_id) for e in FlowEnrollment.query.filter(
        FlowEnrollment.flow_id.in_([f.id for f in flows]), FlowEnrollment.active_filter())} if flows else set()
    result = []
    for user in _researchers_participants():
        windows = (ChatWindow.query.filter(ChatWindow.patient_id == user.id, ChatWindow.visible.is_(True),
                                           ChatWindow.phase_id.in_(list(names)))
                   .order_by(ChatWindow.start_date).all() if names else [])
        groups = [{"group_id": w.phase_id, "name": names[w.phase_id], "label": w.phase_label,
                   "status": w.compute_status(), "opens": w.start_date, "closes": w.end_date,
                   "hidden": w.phase_id in hidden} for w in windows]
        missing = [f.name for f in flows if (f.id, user.id) not in active and can_enroll(f)]
        result.append({"id": user.id, "username": user.username,
                       "in_study": any((f.id, user.id) in active for f in flows),
                       "groups": groups, "not_in": missing,
                       "left_out": ({"reason": user.exclusion_reason, "at": user.excluded_at}
                                    if user.excluded_at is not None else None)})
    return jsonify({"participants": result})


# ── The study export (services/study_export.py) ────────────────

@study_bp.route("/api/provider/study/export", methods=["GET"])
@role_required("provider")
def export_study():
    """A ZIP of the study's data, built now and not kept. Logged."""
    # ?requests=all: every call's request, rebuilt (a much larger file).
    zipped, summary = study_export.build(current_user, all_requests=request.args.get("requests") == "all")
    _log_provider_action("study_exported", "user", current_user.id, summary)
    db.session.commit()   # the log, and any participant's new export id
    stamp = time.strftime("%Y-%m-%d", time.gmtime())
    # Streamed from a temporary file, deleted when the response closes it.
    return send_file(zipped, mimetype="application/zip", as_attachment=True,
                     download_name=f"cloze-study-{stamp}.zip", max_age=0)


@study_bp.route("/api/provider/study/participants/<int:patient_id>/transcripts", methods=["GET"])
@role_required("provider")
def export_transcripts(patient_id):
    """One participant's conversations, for their own request (#12): JSON,
    without the instructions. Logged."""
    user = db.session.get(User, patient_id)
    if user is None or user.role != "user" or not current_user.can_access_patient(patient_id):
        abort(404)
    data = study_export.participant_transcripts(current_user, user)
    _log_provider_action("participant_transcripts_exported", "user", user.id,
                         {"conversations": data["export"]["conversation_count"],
                          "messages": data["export"]["total_messages"]})
    db.session.commit()
    stamp = time.strftime("%Y-%m-%d", time.gmtime())
    body = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    return send_file(io.BytesIO(body), mimetype="application/json", as_attachment=True,
                     download_name=f"cloze-transcripts-{user.username}-{stamp}.json", max_age=0)


# ── Leaving an account out of the study's data ─────────────────
# A demo account, say. It changes nothing the account sees; the study export
# lists it, with the reason, and leaves out what it wrote. Test participants
# are always left out (services/test_participants.py).

REASON_LIMIT = 300


def _own_participant(patient_id):
    user = db.session.get(User, patient_id)
    if (user is None or user.role != "user" or user.is_test_participant
            or not current_user.can_access_patient(patient_id)):
        abort(404)
    return user


@study_bp.route("/api/provider/study/participants/<int:patient_id>/leave-out", methods=["PUT"])
@role_required("provider")
def leave_out(patient_id):
    """{reason}: leave the participant out of the study's data."""
    user = _own_participant(patient_id)
    reason = (request.json or {}).get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return jsonify({"error": "Say why they're left out."}), 400
    reason = reason.strip()
    if len(reason) > REASON_LIMIT:
        return jsonify({"error": f"The reason can be up to {REASON_LIMIT} characters."}), 400
    before = user.exclusion_reason if user.excluded_at is not None else None
    user.excluded_at, user.excluded_by, user.exclusion_reason = time.time(), current_user.id, reason
    _log_provider_action("participant_left_out", "user", user.id, {"changes": {"reason": [before, reason]}})
    db.session.commit()
    return jsonify({"left_out": {"reason": reason, "at": user.excluded_at}})


@study_bp.route("/api/provider/study/participants/<int:patient_id>/leave-out", methods=["DELETE"])
@role_required("provider")
def include_again(patient_id):
    """Put a participant left out back in the study's data."""
    user = _own_participant(patient_id)
    if user.excluded_at is None:
        return jsonify({"error": "They're already in the study's data."}), 409
    _log_provider_action("participant_included", "user", user.id,
                         {"changes": {"reason": [user.exclusion_reason, None]}})
    user.excluded_at = user.excluded_by = user.exclusion_reason = None
    db.session.commit()
    return jsonify({"left_out": None})


@study_bp.route("/api/provider/study/enroll", methods=["POST"])
@role_required("provider")
def enroll_in_study():
    """{patient_ids}: enroll the researcher's participants in each of the
    study's flows that can take them, skipping flows they're already in."""
    ids = (request.json or {}).get("patient_ids")
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(i, int) or isinstance(i, bool) for i in ids)):
        return jsonify({"error": "patient_ids must list participants."}), 400
    if any(not current_user.can_access_patient(i) for i in ids):
        abort(404)
    enrolled = {}
    for flow in _flows():
        if can_enroll(flow):
            for pid in _enroll_in_flow(flow, ids):
                enrolled[pid] = enrolled.get(pid, 0) + 1
    db.session.commit()
    return jsonify({"status": "success", "enrolled": sorted(enrolled)})


@study_bp.route("/api/provider/study/enroll/<int:patient_id>", methods=["DELETE"])
@role_required("provider")
def withdraw_from_study(patient_id):
    """Withdraw a participant from every flow of the study. Their history
    stays (see provider.unenroll_patient)."""
    if not current_user.can_access_patient(patient_id):
        abort(404)
    hidden = [_withdraw_from_flow(flow, patient_id) for flow in _flows()]
    if all(h is None for h in hidden):
        return jsonify({"error": "This participant isn't in the study."}), 404
    db.session.commit()
    return jsonify({"status": "success", "windows_hidden": sum(h or 0 for h in hidden)})


# ── Test participants (services/test_participants.py) ──────────

def _test_participant(user):
    return {"id": user.id, "username": user.username, "created_at": user.created_at}


@study_bp.route("/api/provider/study/test-participants", methods=["GET"])
@role_required("provider")
def list_test_participants():
    """The researcher's test participants that can still sign in."""
    return jsonify({"test_participants": [_test_participant(u) for u in test_participants.of(current_user)
                                          if u.visible]})


@study_bp.route("/api/provider/study/test-participants", methods=["POST"])
@role_required("provider")
def add_test_participant():
    """{password?}: a new test participant, already in the whole study. The
    password is the researcher's, or made here; it's returned this once."""
    password = ((request.json or {}).get("password") or "").strip()
    if password:
        error = validate_password(password)
        if error:
            return jsonify({"error": error}), 400
    else:
        password = secrets.token_urlsafe(9)
    try:
        user = test_participants.create(current_user, password)
        _log_provider_action("test_participant_created", "user", user.id, {"username": user.username})
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Couldn't make the account's name. Please try again."}), 409
    return jsonify({**_test_participant(user), "password": password}), 201


@study_bp.route("/api/provider/study/test-participants/<int:user_id>", methods=["DELETE"])
@role_required("provider")
def remove_test_participant(user_id):
    """It can't sign in any more, and its groups are hidden. Its conversations stay."""
    user = db.session.get(User, user_id)
    if (user is None or not test_participants.is_test(user) or not user.visible
            or not current_user.can_access_patient(user_id)):
        abort(404)
    test_participants.remove(user)
    _log_provider_action("test_participant_removed", "user", user.id, {"username": user.username})
    db.session.commit()
    return jsonify({"status": "success"})
