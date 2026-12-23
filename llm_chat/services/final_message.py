"""An exercise's final message: words the research team picks from the message
its AI ends with (FlowChat.final_phrase). When a reply the model wrote has
them, the conversation ends as completed (services/conversation_end.py).

The phrase is read live, so it works in conversations already under way. A
conversation keeps the instructions it started with, though: if those don't
have the current phrase, the phrase it started with
(services/exercise_versions.py) counts too.

Only the wording has to match: capitals, Markdown, the style of quotes and
dashes, spacing, and punctuation around the phrase don't matter.
"""
import re
import unicodedata

from prompts.composer import compose_sections

from ..extensions import db
from ..models import ChatTemplate, ChatWindow, Conversation, ExerciseVersion, Message
from . import conversation_end
from .prompt_layers import layers_for

# Long enough that an ordinary reply doesn't have it by chance.
MIN_LENGTH, MAX_LENGTH = 12, 200

LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
# Markdown's marks, and characters that don't show.
MARKS = re.compile("[*_`~#>\\\\\u200b\u200c\u200d\u2060\ufeff]")
SAME = str.maketrans({**dict.fromkeys("‘’‛′", "'"), **dict.fromkeys("“”„″", '"'), **dict.fromkeys("‐‑‒–—―−", "-")})


def plain(text):
    """text as it's compared."""
    text = unicodedata.normalize("NFKC", LINK.sub(r"\1", text or ""))
    return " ".join(MARKS.sub("", text).translate(SAME).split()).casefold()


def wording(phrase):
    """A phrase as it's compared, without the punctuation around it."""
    return plain(phrase).strip(" .,;:!?'\"()-")


def contains(text, phrase):
    wanted = wording(phrase)
    return bool(wanted) and wanted in plain(text)


def checked(value):
    """A phrase from a request, or None when it's empty. ValueError with a
    message safe to show."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("The final message must be text.")
    value = " ".join(value.split())
    if not value:
        return None
    if len(value) > MAX_LENGTH:
        raise ValueError(f"The final message can be at most {MAX_LENGTH} characters. Use one sentence from it.")
    if len(wording(value)) < MIN_LENGTH:
        raise ValueError(f"The final message needs at least {MIN_LENGTH} characters, "
                         "so an ordinary reply doesn't end the chat.")
    return value


def apply_chat_fields(chat, data):
    """A study-design exercise's phrase, from a request."""
    if "final_phrase" in data:
        chat.final_phrase = checked(data["final_phrase"])


def phrases_for(conversation, template):
    """The phrases that end this conversation: [] when its exercise has none."""
    chat = template.flow_chat if template is not None else None
    current = chat.final_phrase if chat is not None else None
    if not current:
        return []
    if conversation.version_id and not contains(conversation.system_prompt_content, current):
        version = db.session.get(ExerciseVersion, conversation.version_id)
        started_with = version.data().get("final_phrase") if version is not None else None
        if started_with and started_with != current:
            return [current, started_with]
    return [current]


def finishes(reply, phrases):
    """Whether this reply is the exercise's final message."""
    return any(contains(reply, phrase) for phrase in phrases)


def already_sent(flow_chat, phrase):
    """[(conversation, when)] for the exercise's open conversations in which
    the AI has already sent this message."""
    found = {}
    rows = (db.session.query(Conversation, Message.content, Message.timestamp)
            .join(ChatTemplate, Conversation.template_id == ChatTemplate.id)
            .join(ChatWindow, Conversation.window_id == ChatWindow.id)
            .join(Message, Message.conversation_id == Conversation.id)
            .filter(ChatTemplate.flow_chat_id == flow_chat.id, ChatTemplate.visible.is_(True),
                    ChatWindow.visible.is_(True), Conversation.ended_at.is_(None), Message.role == "assistant")
            .order_by(Message.id))
    for conversation, content, sent_at in rows:
        if conversation.id not in found and contains(content, phrase):
            found[conversation.id] = (conversation, sent_at)
    return list(found.values())


def finish_past(flow_chat):
    """End the conversations that already have the exercise's final message,
    at the time it was sent. Returns how many. Not committed."""
    if not flow_chat.final_phrase:
        return 0
    return sum(conversation_end.end(conversation, Conversation.COMPLETED, at=sent_at)
               for conversation, sent_at in already_sent(flow_chat, flow_chat.final_phrase))


def in_instructions(phrase, sections):
    """Whether the instructions (compose_sections) have the phrase. If they
    don't, the AI may never say it."""
    return any(contains(section.text, phrase) for section in sections)


def missing_from_instructions(flow_chat, provider_id):
    """Whether the exercise has a phrase that its saved instructions don't."""
    if not flow_chat.final_phrase:
        return False
    sections = compose_sections(**layers_for(provider_id, system_prompt=flow_chat.system_prompt,
                                             custom_text=flow_chat.custom_system_prompt))
    return not in_instructions(flow_chat.final_phrase, sections)
