"""Participants' copies of an exercise.

A participant gets a copy (ChatTemplate) of each Study Design exercise
(FlowChat) when they're enrolled, or when the exercise is added. The copy
holds the exercise's title, purpose, model, instructions, length and order
(COPIED). The greeting, characters, guide and Need help? aren't copied: they
are read live from the exercise.

Once a participant starts an exercise, its conversation keeps what it started
with. A copy nobody has started follows the exercise: saving the exercise
updates it (.docs/roadmap/study-records.md, section 1). Copies in a group that
has closed stay as they were offered.
"""
import time

from ..extensions import db
from ..models import ChatTemplate, ChatWindow, Conversation

COPIED = ("title", "purpose", "model_id", "system_prompt_id", "custom_system_prompt",
          "max_messages", "order_index")


def values(flow_chat):
    """What a copy of the exercise holds."""
    return {field: getattr(flow_chat, field) for field in COPIED}


def add(window, flow_chat):
    """A new copy of the exercise in a participant's window. Not committed."""
    template = ChatTemplate(window_id=window.id, flow_chat_id=flow_chat.id, **values(flow_chat))
    db.session.add(template)
    return template


def update(template, flow_chat):
    """Bring one copy in line with its exercise; True if anything changed."""
    stale = {f: v for f, v in values(flow_chat).items() if getattr(template, f) != v}
    for field, value in stale.items():
        setattr(template, field, value)
    return bool(stale)


def _copies(flow_chat_id):
    """(copy, window) for the exercise's visible copies in visible windows."""
    return (db.session.query(ChatTemplate, ChatWindow)
            .join(ChatWindow, ChatTemplate.window_id == ChatWindow.id)
            .filter(ChatTemplate.flow_chat_id == flow_chat_id, ChatTemplate.visible.is_(True),
                    ChatWindow.visible.is_(True))
            .all())


def started_ids(template_ids):
    """The ids among template_ids that have a conversation: started, whether
    or not anything was sent, finished or started over."""
    template_ids = list(template_ids)
    if not template_ids:
        return set()
    return {i for (i,) in db.session.query(Conversation.template_id)
            .filter(Conversation.template_id.in_(template_ids)).distinct()}


def _split(copies, now):
    """(unstarted copies in groups that haven't closed, started copies)."""
    started = started_ids(t.id for t, _ in copies)
    waiting = [(t, w) for t, w in copies
               if t.id not in started and w.compute_status(now) not in ChatWindow.CLOSED_STATUSES]
    return waiting, [(t, w) for t, w in copies if t.id in started]


def unstarted(flow_chat, now=None):
    """The exercise's copies that nobody has started, in groups that haven't
    closed."""
    waiting, _ = _split(_copies(flow_chat.id), time.time() if now is None else now)
    return [t for t, _ in waiting]


def follow(flow_chat, now=None):
    """Bring the exercise's unstarted copies in line with it. Returns how many
    changed. Not committed."""
    return sum(update(template, flow_chat) for template in unstarted(flow_chat, now))


def counts(flow_chat, exclude=(), now=None):
    """(participants with a copy they haven't started, participants who've
    started one), leaving out the participant ids in exclude. Someone in a
    repeating group can be both: one cycle done, the next not begun."""
    copies = [(t, w) for t, w in _copies(flow_chat.id) if w.patient_id not in exclude]
    waiting, begun = _split(copies, time.time() if now is None else now)
    return len({w.patient_id for _, w in waiting}), len({w.patient_id for _, w in begun})
