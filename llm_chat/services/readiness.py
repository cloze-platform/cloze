"""Whether an exercise is ready for participants.

An exercise that isn't ready is marked in the researcher's outline with the
reason, and hidden from participants who haven't started it: it isn't
listed, and it can't be started. Conversations already under way stay with
the participant and carry on, except that a model an admin has switched off
(Model.visible) stops at the next message (routes/conversations.py).

What makes an exercise not ready:
- its model is hidden by the admin (Model.visible), or isn't one of the
  models the admin allows this researcher;
- its guide is set to open when the chat starts, or for the AI to read, but
  the guide is gone.
These are warnings only:
- a cast whose characters have all been deleted: the chat still works, its
  replies just show without characters;
- a final message that isn't in the exercise's instructions
  (services/final_message.py): the chat works, but may never finish.

A model's reachability (Model.is_available) isn't used: it changes with
every outage.

The research team can also hide an exercise, or a whole group, from
participants while they try it out (FlowChat.hidden, FlowPhase.hidden). It's
hidden the same way, except from test participants, who see everything so
the team can try it as participants will get it.
"""
import json

from ..extensions import db
from ..models import FlowPhase, Guide, ProviderFeatureFlags, Speaker
from . import final_message

MODEL_HIDDEN = "model_hidden"
MODEL_NOT_ALLOWED = "model_not_allowed"
GUIDE_MISSING = "guide_missing"
CAST_MISSING = "cast_missing"
FINAL_MESSAGE_MISSING = "final_message_missing"

BLOCKING = {MODEL_HIDDEN, MODEL_NOT_ALLOWED, GUIDE_MISSING}

MESSAGES = {
    MODEL_HIDDEN: "Its model has been turned off. Choose another model.",
    MODEL_NOT_ALLOWED: "Its model isn't one your account can use. Choose another model.",
    GUIDE_MISSING: "Its guide has been deleted. Choose another guide, or turn off the guide settings.",
    CAST_MISSING: "All of its characters have been deleted, so replies show without characters.",
    FINAL_MESSAGE_MISSING: "Its final message isn't in its instructions, so the AI may never send it and chats may "
                           "not finish. Check it on the AI tab.",
}


def allowed_model_ids(provider_id):
    """The model ids the admin allows this researcher, or None for any."""
    flags = ProviderFeatureFlags.query.filter_by(provider_id=provider_id).first() if provider_id else None
    if flags is None or not flags.allowed_models:
        return None
    allowed = json.loads(flags.allowed_models)
    return set(allowed) if allowed else None


def problems(provider_id, model, flow_chat=None, allowed=False):
    """The reasons an exercise isn't ready, in a fixed order: [] when it is.
    model is the one its conversations would use (a participant's copy holds
    its own, services/exercise_copies.py); flow_chat, when there is one, supplies
    the settings read live (guide, cast). Pass allowed (from
    allowed_model_ids) when checking many exercises for one researcher."""
    found = []
    if model is not None:
        if not model.visible:
            found.append(MODEL_HIDDEN)
        if allowed is False:
            allowed = allowed_model_ids(provider_id)
        if allowed is not None and model.id not in allowed:
            found.append(MODEL_NOT_ALLOWED)
    if flow_chat is not None:
        if flow_chat.guide_id and (flow_chat.guide_opens_on_start or flow_chat.guide_to_model):
            guide = db.session.get(Guide, flow_chat.guide_id)
            if guide is None or guide.deleted_at is not None or guide.owner_id != provider_id:
                found.append(GUIDE_MISSING)
        cast = flow_chat.cast_ids
        if cast and not Speaker.query.filter(Speaker.id.in_(cast), Speaker.owner_id == provider_id,
                                             Speaker.deleted_at.is_(None)).count():
            found.append(CAST_MISSING)
    return found


def chat_problems(flow_chat, allowed=False):
    """problems() for a study-design exercise, as the researcher's outline
    shows it: with its final message checked too."""
    provider_id = flow_chat.phase.flow.provider_id
    found = problems(provider_id, flow_chat.model, flow_chat, allowed)
    if final_message.missing_from_instructions(flow_chat, provider_id):
        found.append(FINAL_MESSAGE_MISSING)
    return found


def hidden_from_participants(template, provider_id, allowed=False):
    """Whether a participant's exercise that they haven't started is hidden:
    it has a problem that blocks it."""
    return bool(BLOCKING.intersection(problems(provider_id, template.model, template.flow_chat, allowed)))


def group_hidden(window, phases=None):
    """Whether the research team has hidden the group a participant's window
    was made from. phases ({id: FlowPhase}) saves a query per window."""
    if window is None or window.phase_id is None:
        return False
    phase = phases.get(window.phase_id) if phases is not None else db.session.get(FlowPhase, window.phase_id)
    return bool(phase is not None and phase.hidden)


def hidden_by_team(template, phases=None):
    """Whether the research team has hidden this exercise, or its group."""
    chat = template.flow_chat
    return bool(chat is not None and chat.hidden) or group_hidden(template.window, phases)


def hidden_from(user, template, provider_id, allowed=False):
    """Whether this participant, if they haven't started the exercise, doesn't
    see it: it isn't ready, or the team has hidden it and they aren't a test
    participant."""
    return (hidden_from_participants(template, provider_id, allowed)
            or (not user.is_test_participant and hidden_by_team(template)))
