"""Who a change reaches: the counts and the words the researcher sees before
saving, for an exercise (FlowChat), a group (FlowPhase) or the whole study.

Each rule is today's behavior (study-design-phase-1.md, "Who a change
reaches"):
- an exercise's title, instructions, model, length and order are copied to
  each participant; a change reaches the copies nobody has started, at once,
  and conversations already started keep what they started with
  (services/exercise_copies.py);
- a group's days are worked out when a participant is enrolled, so a change
  reaches only participants enrolled after it's saved;
- greeting, characters, Need help?, which guide, the Home message and the
  study pages are read live, at the next page load;
- a group's name, description and order are read live, at once;
- an exercise's final message works from the AI's next reply, and finishes
  the conversations that already have it (services/final_message.py);
- what the AI is told (study instructions, persona, monitoring disclosure,
  the guide for the AI) is fixed when a conversation starts;
- deleting hides the exercise or group from participants at once;
- showing or hiding it reaches participants at the next page load, and
  exercises they've already started stay with them.
The wording comes from here only, never from the page.
"""
import time

from sqlalchemy import exists

from ..extensions import db
from ..models import ChatTemplate, ChatWindow, Conversation, Message
from . import exercise_copies, final_message, test_participants

ENROLLMENT, UNSTARTED, PAGE_LOAD, AT_ONCE, GUIDE_AI, NEW_CONVERSATIONS, DELETE, SHOW, HIDE, FINAL_MESSAGE = (
    "enrollment", "unstarted", "page_load", "at_once", "guide_ai", "new_conversations", "delete", "show", "hide",
    "final_message")
ORDER = [DELETE, SHOW, HIDE, UNSTARTED, ENROLLMENT, FINAL_MESSAGE, PAGE_LOAD, AT_ONCE, GUIDE_AI, NEW_CONVERSATIONS]

CHAT_FIELDS = {
    **dict.fromkeys(exercise_copies.COPIED, UNSTARTED),
    **dict.fromkeys(("greeting_text", "greeting_asset_id", "speaker_ids", "main_speaker_id",
                     "need_help_mode", "need_help", "guide_id", "guide_opens_on_start"), PAGE_LOAD),
    # guide_text: the guide's own text, edited from this exercise.
    **dict.fromkeys(("guide_to_model", "guide_text"), GUIDE_AI),
    "final_phrase": FINAL_MESSAGE,
    "delete": DELETE, "show": SHOW, "hide": HIDE,
}
PHASE_FIELDS = {
    **dict.fromkeys(("name", "description", "order_index"), AT_ONCE),
    **dict.fromkeys(("start_day", "end_day", "cadence_days", "cycle_count"), ENROLLMENT),
    "delete": DELETE, "show": SHOW, "hide": HIDE,
}
STUDY_FIELDS = {**dict.fromkeys(("study_instructions", "persona", "monitoring_disclosure"), NEW_CONVERSATIONS),
                # The study's greeting, Need help? defaults and writing animation
                # are read live, and so are the Home message, the study pages
                # (study_pages: adding, editing, showing, hiding, ordering or
                # deleting one) and what the study turns on (study_features).
                **dict.fromkeys(("greeting_text", "greeting_asset_id", "need_help", "writing_indicator",
                                 "study_message", "study_pages", "require_safety_plan",
                                 "allow_patient_anti_patterns", "notebook_enabled"), PAGE_LOAD)}
# A character and a guide are shared by every exercise that uses them.
SPEAKER_FIELDS = dict.fromkeys(("name", "role", "picture_asset_id"), PAGE_LOAD)
GUIDE_FIELDS = dict.fromkeys(("title", "body_md"), GUIDE_AI)


def _count(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _verb(n, one, many):
    return one if n == 1 else many


def _wording(rule, people, under_way, copies=(0, 0)):
    """(reaches, detail or None) for one rule, with the counts. copies:
    (participants with a copy they haven't started, participants who've
    started it), for UNSTARTED."""
    who = _count(people, "participant")
    going = _count(under_way, "conversation")
    if rule == UNSTARTED:
        waiting, begun = copies
        return (f"Everyone who hasn't started it ({_count(waiting, 'participant')}), the next time a page loads, "
                "and everyone you add later." if waiting else "Everyone you add later.",
                f"The {_count(begun, 'participant')} who {_verb(begun, 'has', 'have')} started it "
                f"{_verb(begun, 'keeps', 'keep')} what they started with." if begun else None)
    if rule == ENROLLMENT:
        return ("Participants enrolled after you save.",
                f"The {who} already enrolled {_verb(people, 'keeps', 'keep')} what they were enrolled with." if people else None)
    if rule == PAGE_LOAD:
        return f"Everyone who has it ({who}), the next time a page loads.", None
    if rule == FINAL_MESSAGE:
        return f"Everyone who has it ({who}), from the AI's next reply.", None
    if rule == AT_ONCE:
        return f"Everyone in this group ({who}), at once.", None
    if rule == GUIDE_AI:
        return (f"The guide panel: everyone who has it ({who}), at once. "
                "The AI: conversations that start after you save.",
                f"The {going} under way {_verb(under_way, 'keeps', 'keep')} the version {_verb(under_way, 'it', 'they')} started with." if under_way else None)
    if rule == SHOW:
        return f"Shown to everyone who has it ({who}), the next time a page loads.", None
    if rule == HIDE:
        return (f"Hidden from everyone who has it ({who}), the next time a page loads.",
                "Exercises they've already started stay with them. Your test participants still see it.")
    if rule == NEW_CONVERSATIONS:
        return (f"Every participant ({who}), in conversations that start after you save.",
                f"The {going} under way {_verb(under_way, 'keeps', 'keep')} the instructions {_verb(under_way, 'it', 'they')} started with." if under_way else None)
    return (f"Everyone who has it ({who}): it's hidden from them at once.",
            (f"The {going} under way {_verb(under_way, 'stops at its', 'stop at their')} next message. " if under_way else "")
            + "Their conversations stay in your data.")


def _counts(windows_query, template_ids=None, now=None):
    """(participants, conversations under way) for participants' visible
    windows, optionally only their chats from template_ids. Under way: not
    ended, with at least one message, in a window that's open now."""
    now = time.time() if now is None else now
    windows = {w.id: w for w in windows_query.filter(ChatWindow.visible.is_(True))}
    # Test participants always have the study as it's saved: a change doesn't
    # "reach" them the way it reaches participants (services/test_participants.py).
    tests = test_participants.test_ids({w.patient_id for w in windows.values()})
    if tests:
        windows = {i: w for i, w in windows.items() if w.patient_id not in tests}
    if template_ids is not None:
        rows = (db.session.query(ChatTemplate.window_id)
                .filter(ChatTemplate.id.in_(template_ids), ChatTemplate.visible.is_(True)).all())
        windows = {wid: windows[wid] for (wid,) in rows if wid in windows}
    people = len({w.patient_id for w in windows.values()})
    if not windows:
        return people, 0
    conversations = Conversation.query.filter(
        Conversation.window_id.in_(list(windows)), Conversation.ended_at.is_(None),
        exists().where(Message.conversation_id == Conversation.id))
    if template_ids is not None:
        conversations = conversations.filter(Conversation.template_id.in_(template_ids))
    under_way = sum(1 for c in conversations if windows[c.window_id].compute_status(now) == ChatWindow.OPEN)
    return people, under_way


def _report(fields, rules, counts, copies=None):
    """copies: a function giving the counts for UNSTARTED, called only when
    a field follows that rule."""
    unknown = [f for f in fields if f not in rules]
    if unknown:
        raise ValueError(f"Unknown field: {', '.join(unknown)}.")
    people, under_way = counts
    changes = []
    for rule in ORDER:
        mine = [f for f in fields if rules[f] == rule]
        if mine:
            reaches, detail = _wording(rule, people, under_way, copies() if rule == UNSTARTED else (0, 0))
            changes.append({"fields": mine, "rule": rule, "reaches": reaches, "detail": detail})
    return {"participants": people, "under_way": under_way, "changes": changes}


def _chats_counts(flow_chat_ids):
    template_ids = ([t.id for t in ChatTemplate.query.filter(ChatTemplate.flow_chat_id.in_(flow_chat_ids))]
                    if flow_chat_ids else [])
    return _counts(ChatWindow.query, template_ids) if template_ids else (0, 0)


def chat_counts(flow_chat):
    """(participants who have the exercise, its conversations under way)."""
    return _chats_counts([flow_chat.id])


def phase_counts(phase):
    """(participants who have the group, its conversations under way)."""
    return _counts(ChatWindow.query.filter_by(phase_id=phase.id))


def _finishing(flow_chat, phrase):
    """What saving this final message does to the conversations that already
    have it, or None when none do."""
    people = [c.user_id for c, _ in final_message.already_sent(flow_chat, phrase)]
    tests = test_participants.test_ids(set(people))
    trying = sum(1 for user_id in people if user_id in tests)
    going = len(people) - trying
    if not people:
        return None
    if going:
        also = f", and so {_verb(trying, 'does', 'do')} {_count(trying, 'test conversation')}" if trying else ""
        have = f"{_count(going, 'conversation')} under way already {_verb(going, 'has', 'have')} this message{also}."
    else:
        have = f"{_count(trying, 'test conversation')} already {_verb(trying, 'has', 'have')} this message."
    it = _verb(len(people), "It finishes", "They finish")
    return f"{have} {it} when you save, which can't be undone."


def for_chat(flow_chat, fields, final_phrase=None):
    """Who changing these fields of a study-design exercise reaches.
    final_phrase: the final message about to be saved, checked, to count the
    conversations that already have it."""
    # Test participants are left out, as in _counts (there are only a few).
    report = _report(fields, CHAT_FIELDS, _chats_counts([flow_chat.id]),
                     lambda: exercise_copies.counts(flow_chat, exclude=test_participants.test_ids()))
    for change in report["changes"]:
        if change["rule"] == FINAL_MESSAGE:
            if final_phrase:
                change["detail"] = _finishing(flow_chat, final_phrase)
            else:
                change["reaches"] = "Everyone who has it. Conversations no longer finish on their own."
    return report


def for_shared(kind, flow_chat_ids, fields):
    """Who changing a character ("speaker") or guide ("guide") reaches:
    everyone who has any of the exercises that use it."""
    rules = SPEAKER_FIELDS if kind == "speaker" else GUIDE_FIELDS
    return _report(fields, rules, _chats_counts(flow_chat_ids))


def for_phase(phase, fields):
    """Who changing these fields of a group reaches."""
    return _report(fields, PHASE_FIELDS, _counts(ChatWindow.query.filter_by(phase_id=phase.id)))


def for_study(provider_id, fields):
    """Who changing these study-wide settings reaches."""
    return _report(fields, STUDY_FIELDS, _counts(ChatWindow.query.filter_by(provider_id=provider_id)))
