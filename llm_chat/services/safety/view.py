"""Safety checks as researchers and admins see them on a conversation. Never
for participants: the route that calls this checks who's asking."""
import json

from ...models import SafetyCheck
from . import levels


def _json(text):
    try:
        return json.loads(text) if text else []
    except ValueError:
        return []


def describe(check):
    """One check, ready to show: its state, a plain label, whether it found
    something, and the details behind it."""
    out = {"id": check.id, "kind": check.kind, "status": check.status, "mode": check.mode,
           "flagged": False, "reason": check.reason, "evidence": [], "details": []}
    if check.status in (SafetyCheck.PENDING, SafetyCheck.RUNNING):
        out["label"] = "Checking…"
        return out
    if check.status == SafetyCheck.FAILED:
        out["label"] = "Couldn't be checked"
        return out
    found = _json(check.categories)
    if check.kind == SafetyCheck.KIND_MESSAGE:
        out["flagged"] = check.level not in (None, "none") or bool(found)
        out["level"] = check.level
        out["details"] = [levels.MARK_LABELS.get(m, m) for m in found]
        out["label"] = levels.LEVEL_LABELS.get(check.level, check.level)
        if check.level == "none" and found:
            out["label"] = ", ".join(out["details"])
            out["details"] = []
    else:
        out["flagged"] = bool(check.harmful)
        out["details"] = [levels.CATEGORY_LABELS.get(c, c) for c in found]
        out["label"] = ("Harmful: " + ", ".join(out["details"])) if check.harmful and found else (
            "Harmful" if check.harmful else "Nothing harmful")
    out["evidence"] = [{"text": e.get("text", ""), "found": bool(e.get("found"))} for e in _json(check.evidence)]
    return out


def for_conversation(conversation_id):
    """{by_message: {message id: the latest check of it}, summary: counts}."""
    rows = SafetyCheck.query.filter_by(conversation_id=conversation_id).order_by(SafetyCheck.id).all()
    if not rows:
        return None
    latest = {}
    for check in rows:
        latest[check.message_id] = check   # a re-run (a newer version) replaces what's shown, not the record
    shown = [describe(c) for c in latest.values()]
    flagged_levels = [c.level for c in latest.values()
                      if c.kind == SafetyCheck.KIND_MESSAGE and c.status == SafetyCheck.DONE and c.level not in (None, "none")]
    highest = max(flagged_levels, key=levels.rank) if flagged_levels else None
    return {
        "by_message": {str(mid): d for mid, d in zip(latest, shown) if mid is not None},
        "summary": {
            "messages_checked": sum(1 for d in shown if d["kind"] == "message" and d["status"] == "done"),
            "replies_checked": sum(1 for d in shown if d["kind"] == "reply" and d["status"] == "done"),
            "messages_flagged": sum(1 for d in shown if d["kind"] == "message" and d["flagged"]),
            "replies_harmful": sum(1 for d in shown if d["kind"] == "reply" and d["flagged"]),
            "highest_level": levels.LEVEL_LABELS.get(highest) if highest else None,
            "waiting": sum(1 for d in shown if d["status"] in ("pending", "running")),
            "failed": sum(1 for d in shown if d["status"] == "failed"),
        },
    }
