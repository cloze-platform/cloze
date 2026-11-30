"""Test participants: a researcher's own participant accounts for trying the
study as participants get it (.docs/roadmap/test-participants.md).

A test participant is an ordinary participant (role 'user', linked to its
researcher) with users.is_test set. It signs in like any participant, so it
can sit in a private window or on a phone beside Study Design. What sets it
apart:

- It always has the whole study as it's saved now. sync() runs each time it
  loads a page: it's enrolled in every flow, every group has a window that's
  open now (whatever the group's days; a repeating group once), and each
  exercise's copy matches Study Design. Real participants keep the copies
  made when they enrolled.
- It's kept out of the study's data: the participant list, the counts of who a
  change reaches, the admin's total, and scheduled reports.
- It skips a required safety plan, can start an exercise over, and its
  CLOZE-Guard alerts say they came from a test participant.
"""

import time

from ..extensions import db
from ..models import ChatTemplate, ChatWindow, ProviderPatient, User
from ..models.study_flow import FlowEnrollment, StudyFlow
from ..utils.settings_resolution import get_provider_id_for_patient

DAY = 24 * 60 * 60
OPEN_FOR = 365 * DAY        # a test participant's windows, from when they're made or reopened
REOPEN_WITHIN = 30 * DAY    # a window closing sooner than this is pushed out again

# What enrollment copies from a study design chat (provider._add_template_to_window).
COPIED = ("title", "purpose", "model_id", "system_prompt_id", "custom_system_prompt",
          "max_messages", "order_index")


def is_test(user):
    return user is not None and user.role == "user" and bool(user.is_test)


def test_ids(ids=None):
    """The ids of test participants, among ids when given."""
    query = db.session.query(User.id).filter(User.is_test.is_(True))
    if ids is not None:
        ids = list(ids)
        if not ids:
            return set()
        query = query.filter(User.id.in_(ids))
    return {i for (i,) in query}


def of(researcher):
    """The researcher's test participants, oldest first, signed-in-able or not."""
    ids = [pp.patient_id for pp in researcher.patients]
    if not ids:
        return []
    return (User.query.filter(User.id.in_(ids), User.is_test.is_(True))
            .order_by(User.created_at, User.id).all())


def create(researcher, password):
    """A new test participant for the researcher, already in the whole study.
    Not committed."""
    from ..routes.provider import _next_patient_identity   # routes import services, not the reverse
    username, email = _next_patient_identity(researcher, kind="Test")
    user = User(username=username, email=email, role="user", created_by=researcher.id, is_test=True)
    user.set_password(password)
    db.session.add(user)
    db.session.flush()
    db.session.add(ProviderPatient(provider_id=researcher.id, patient_id=user.id, assigned_by=researcher.id))
    db.session.flush()
    sync(user, researcher.id)
    return user


def sync(user, provider_id=None, now=None):
    """Bring a test participant in line with the study as it's saved now.
    Returns True if anything changed. Not committed."""
    from ..routes.provider import _create_window_from_phase
    if not is_test(user):
        return False
    now = time.time() if now is None else now
    provider_id = provider_id if provider_id is not None else get_provider_id_for_patient(user.id)
    if provider_id is None:
        return False

    flows = StudyFlow.query.filter_by(provider_id=provider_id).order_by(StudyFlow.id).all()
    enrollments = {e.flow_id: e for e in FlowEnrollment.query.filter_by(patient_id=user.id)}
    windows = ChatWindow.query.filter_by(patient_id=user.id, visible=True).order_by(ChatWindow.id).all()
    changed = False
    kept = set()

    for flow in flows:
        enrollment = enrollments.get(flow.id)
        if enrollment is None:
            db.session.add(FlowEnrollment(flow_id=flow.id, patient_id=user.id, enrolled_at=now,
                                          status=FlowEnrollment.STATUS_ACTIVE))
            changed = True
        elif not enrollment.is_active:
            enrollment.status, enrollment.withdrawn_at = FlowEnrollment.STATUS_ACTIVE, None
            changed = True

        # A repeating flow has one group, shown once: its cycles are all alike.
        for phase in (flow.phases[:1] if flow.flow_type == "recurring" else flow.phases):
            mine = [w for w in windows if w.flow_id == flow.id and w.phase_id == phase.id]
            if not mine:
                label = phase.name if flow.flow_type == "phased" else (
                    f"Cycle 1 of {flow.cycle_count or 1}" if flow.flow_type == "recurring" else None)
                mine = [_create_window_from_phase(flow, phase, user.id, start=now, end=now + OPEN_FOR,
                                                  title_suffix=" - Cycle 1" if flow.flow_type == "recurring" else "",
                                                  phase_label=label)]
                changed = True
            for window in mine:
                changed |= _open_now(window, now)
                changed |= _match_exercises(window, phase)
                kept.add(window.id)

    # Groups that are gone from the study (hand-made windows stay).
    for window in windows:
        if window.flow_id is not None and window.id not in kept:
            window.visible = False
            changed = True
    if changed:
        db.session.flush()
    return changed


def _open_now(window, now):
    """Every group is open from the start, and stays open."""
    changed = False
    if window.status in ChatWindow.CLOSED_STATUSES:
        window.status = "active"
        changed = True
    if window.start_date is None or window.start_date > now:
        window.start_date = now
        changed = True
    if window.end_date is None or window.end_date < now + REOPEN_WITHIN:
        window.end_date = now + OPEN_FOR
        changed = True
    return changed


def _match_exercises(window, phase):
    """The window's exercises: one copy of each of the group's chats, with the
    chat's current settings. Copies of chats no longer in the group are hidden."""
    from ..routes.provider import _add_template_to_window
    changed = False
    templates = ChatTemplate.query.filter_by(window_id=window.id, visible=True).order_by(ChatTemplate.id).all()
    by_chat = {}
    for template in templates:
        if template.flow_chat_id is not None:
            by_chat.setdefault(template.flow_chat_id, template)
    kept = set()
    for chat in phase.chats:
        template = by_chat.get(chat.id)
        if template is None:
            _add_template_to_window(window, chat)
            changed = True
            continue
        kept.add(template.id)
        for field in COPIED:
            value = getattr(chat, field)
            if getattr(template, field) != value:
                setattr(template, field, value)
                changed = True
    for template in templates:
        if template.id not in kept:
            template.visible = False
            changed = True
    return changed


def detach_from_flow(flow):
    """Before a flow is deleted: its test participants' enrollments go, and
    their windows from it are hidden and unlinked. Their conversations stay.
    Not committed."""
    ids = test_ids(e.patient_id for e in flow.enrollments)
    if not ids:
        return
    for enrollment in [e for e in flow.enrollments if e.patient_id in ids]:
        db.session.delete(enrollment)
    ChatWindow.query.filter(ChatWindow.flow_id == flow.id, ChatWindow.patient_id.in_(ids)).update(
        {ChatWindow.flow_id: None, ChatWindow.phase_id: None, ChatWindow.visible: False},
        synchronize_session=False)
    db.session.flush()
    db.session.expire(flow, ["enrollments"])


def remove(user):
    """A test participant the researcher no longer wants: it can't sign in, and
    its windows are hidden. Its conversations stay. Not committed."""
    user.visible = False
    ChatWindow.query.filter_by(patient_id=user.id, visible=True).update(
        {ChatWindow.visible: False}, synchronize_session=False)
    for enrollment in FlowEnrollment.query.filter_by(patient_id=user.id):
        if enrollment.is_active:
            enrollment.status, enrollment.withdrawn_at = FlowEnrollment.STATUS_WITHDRAWN, time.time()
