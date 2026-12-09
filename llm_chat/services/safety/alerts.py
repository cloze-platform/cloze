"""Alerts from message checks, through CLOZE-Guard's path: an EscalationEvent
on the researcher's dashboard, and Guard's generic email to the study's
Guard list (notifications.send_guard_email: no participant data in it).

One open alert per conversation: a later flag in the same conversation adds
its check to the open alert. It emails again only if the level rises or a new
urgent mark (levels.ALERT_MARKS) appears. Then an acknowledged alert is new
again, so the dashboard features it (the acknowledgment stays in the audit log). A new alert opens once the old
one is resolved. No text is copied into the event, only ids, the level and
the marks."""
import json

from flask import current_app

from ...extensions import db
from ...models import Conversation, EscalationEvent, ProviderFeatureFlags, SafetyCheck, User
from . import levels

EVENT_TYPE = "safety_check"


def describe(level, marks=()):
    found = [levels.LEVEL_LABELS[level]] if levels.rank(level) > 0 else []
    found += [levels.MARK_LABELS[m] for m in levels.urgent(marks)]
    return f"Safety check: {', '.join(found)} (classifier, not yet validated)"


def _open_alert(check):
    open_events = (EscalationEvent.query
                   .filter(EscalationEvent.event_type == EVENT_TYPE, EscalationEvent.patient_id == check.user_id,
                           EscalationEvent.status != "resolved")
                   .order_by(EscalationEvent.id.desc()))
    for event in open_events:
        try:
            context = json.loads(event.context or "{}")
        except ValueError:
            continue
        if context.get("conversation_id") == check.conversation_id:
            return event, context
    return None, None


def raise_alert(check):
    """For a finished message check in a study that alerts, at or above its
    level: open an alert or add to the conversation's open one, in the
    caller's transaction. Returns (recipients, patient_id, test) to email once
    the caller has committed, or None."""
    if check.kind != SafetyCheck.KIND_MESSAGE or check.mode != SafetyCheck.MODE_ALERT or check.user_id is None:
        return None
    flags = ProviderFeatureFlags.query.filter_by(provider_id=check.provider_id).first() if check.provider_id else None
    marks = json.loads(check.categories or "[]")
    if not levels.alerts(check.level, flags.safety_alert_level if flags else None, marks):
        return None
    # Lock the conversation so two checks finishing at once open one alert.
    # NO KEY: new messages can still be saved to it.
    db.session.query(Conversation.id).filter_by(id=check.conversation_id).with_for_update(key_share=True).first()
    event, context = _open_alert(check)
    if event is not None:
        context.setdefault("check_ids", []).append(check.id)
        context.setdefault("message_ids", []).append(check.message_id)
        new_marks = set(levels.urgent(marks)) - set(context.get("marks", []))
        context["marks"] = sorted(set(context.get("marks", [])) | set(marks))
        higher = levels.rank(check.level) > levels.rank(context.get("level"))
        if higher:
            context["level"] = check.level
        rose = higher or bool(new_marks)
        if rose:
            event.severity = levels.severity(context["level"], context["marks"])
            event.description = describe(context["level"], context["marks"])
            # It is more serious than when someone saw it: back to new.
            event.status, event.acknowledged_by, event.acknowledged_at = "new", None, None
        event.context = json.dumps(context)
        check.escalation_event_id = event.id
        if not rose:
            return None
    else:
        event = EscalationEvent(
            event_type=EVENT_TYPE, severity=levels.severity(check.level, marks), patient_id=check.user_id,
            provider_id=check.provider_id, description=describe(check.level, marks),
            context=json.dumps({"conversation_id": check.conversation_id, "check_ids": [check.id],
                                "message_ids": [check.message_id], "level": check.level, "marks": marks}))
        db.session.add(event)
        db.session.flush()
        check.escalation_event_id = event.id
    recipients = flags.guard_notify_email if flags else None
    if not recipients:
        return None
    user = db.session.get(User, check.user_id)
    return recipients, check.user_id, bool(user and user.is_test_participant)


def send(recipients, patient_id, test):
    """Guard's email. Best-effort: a failure is logged and never stops the
    worker; the alert is on the dashboard either way."""
    try:
        from ..notifications import send_guard_email
        send_guard_email(recipients, patient_id=patient_id, test=test)
    except Exception:
        current_app.logger.exception("Safety check: email notification failed")
