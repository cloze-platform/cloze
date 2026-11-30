"""Which system prompts a researcher may use.

The prompt picker (GET /api/system_prompts) lists them; every place that saves
a system_prompt_id checks against the same list, so a researcher can't attach
another researcher's private prompt (or one the admin hasn't allowed them) by
sending its id. Prompt ids are sequential, so they are easy to guess.
"""
import json

from ..extensions import db
from ..models import AuditLog, ProviderFeatureFlags, SystemPrompt

NOT_YOURS = "That system prompt isn't one you can use."


def prompts_for_provider(provider_id):
    """The prompts a researcher can choose: shared prompts (no owner) and
    their own. The admin can narrow the shared ones with allowed_prompts: a
    list (possibly empty) of the shared prompts allowed. NULL means the admin
    hasn't narrowed them, whether or not the researcher has a flags row (a
    researcher's own first Settings save creates one)."""
    prompts = SystemPrompt.query.filter(
        SystemPrompt.visible.is_(True),
        db.or_(SystemPrompt.created_by.is_(None), SystemPrompt.created_by == provider_id),
    ).all()
    flags = ProviderFeatureFlags.query.filter_by(provider_id=provider_id).first()
    if flags is None or flags.allowed_prompts is None:
        return prompts
    try:
        allowed = set(json.loads(flags.allowed_prompts))
    except (TypeError, ValueError):
        allowed = set()   # unreadable: the narrowest reading
    return [p for p in prompts if p.id in allowed or p.created_by == provider_id]


def checked_prompt_id(user, value, current=None):
    """value as a system prompt id this user may use, or None for no prompt.
    current (the id already saved) stays allowed, so an older choice the
    admin has since narrowed doesn't block saving other changes; so does the
    admin's default prompt for this researcher. Admins may use any prompt.
    Raises ValueError with a message safe to show."""
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(NOT_YOURS)
    try:
        prompt_id = int(value)
    except ValueError:
        raise ValueError(NOT_YOURS) from None
    if current is not None and prompt_id == current:
        return prompt_id
    if user.is_admin():
        if db.session.get(SystemPrompt, prompt_id) is None:
            raise ValueError(NOT_YOURS)
        return prompt_id
    flags = ProviderFeatureFlags.query.filter_by(provider_id=user.id).first()
    if flags and flags.default_system_prompt_id == prompt_id:
        return prompt_id
    if prompt_id not in {p.id for p in prompts_for_provider(user.id)}:
        raise ValueError(NOT_YOURS)
    return prompt_id


def backfill_turned_off_prompts():
    """Prompts turned off before they could be hidden or deleted (visible
    False, no hidden or deleted time) were deleted: that's what Delete did.
    Mark them so, with who and when from their audit entry where there is
    one. Returns how many were marked."""
    import time
    marked = 0
    for prompt in SystemPrompt.query.filter(SystemPrompt.visible.is_(False), SystemPrompt.hidden_at.is_(None),
                                            SystemPrompt.deleted_at.is_(None)):
        entry = (AuditLog.query.filter_by(action='prompt_deleted', target_type='system_prompt', target_id=prompt.id)
                 .order_by(AuditLog.created_at.desc()).first())
        prompt.deleted_at = entry.created_at if entry else time.time()
        prompt.deleted_by = entry.actor_id if entry else None
        marked += 1
    db.session.commit()
    return marked
