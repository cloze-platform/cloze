"""Exercise versions: everything one exercise copy shows and sets, at one
moment (.docs/roadmap/study-records.md, section 3).

A version is built by the same services that render the exercise page
(greeting_for, cast_for_template, guide_for_template, need_help.for_chat,
safety_info), so what's recorded is what's shown. It's stored once per
distinct content, keyed by its sha256. Two kinds of moment use it:

- at_start(): when a conversation starts. Its instructions part is the
  instructions the conversation starts with, minus the participant's own
  sections (their safety plan), which are named but not copied. Saved on
  conversations.version_id.
- for_page(): when the exercise page is shown. What a participant sees can
  change during a conversation (greeting, characters, guide, Need help? are
  read live), but its instructions can't, so the page's version carries the
  conversation's instructions part. The page sends its version with each
  message (messages.version_id).

Media are referred to by their /media/<public_id> addresses, never by a
storage URL. Nothing here is the participant's own text.
"""
import json

from prompts.composer import PARTICIPANT, SEPARATOR

from ..extensions import db
from ..models import ExerciseVersion
from ..models.settings import WRITING_INDICATORS
from ..utils.settings_resolution import Settings, get_provider_id_for_patient
from . import need_help
from .conversation_end import turn_limit
from .generation import capture, record
from .greeting import greeting_for
from .guides import guide_for_template
from .safety_info import DEFAULT_AGREEMENT, safety_info
from .speakers import cast_for_template, speaker_views

FORMAT = 1


def instructions_part(sections):
    """The instructions as composed, without the participant's own sections:
    their sha256 (the text kept in generation_bodies) and the labels of the
    sections left out."""
    shared = [s for s in sections if s.source != PARTICIPANT]
    text = SEPARATOR.join(s.text for s in shared)
    return {"sha256": record.store_body(text),
            "participant_sections": [s.label for s in sections if s.source == PARTICIPANT]}


def snapshot(template, participant, provider_id=None, instructions=None, writing=None):
    """What the exercise copy shows and sets now, as a JSON-ready dict.
    writing: the page's writing animation, when the caller has it."""
    if provider_id is None:
        provider_id = get_provider_id_for_patient(participant.id)
    chat = template.flow_chat
    model = template.model
    cast, main = cast_for_template(template, participant, provider_id)
    views = speaker_views(cast, participant) if cast else {}
    guide, opens, to_model = guide_for_template(template, participant, provider_id)
    if writing is None:   # as the page decides it (routes/participant.writing_indicator)
        writing = Settings(provider_id).get("writing_indicator")
        writing = writing if writing in WRITING_INDICATORS else WRITING_INDICATORS[0]
    greeting = greeting_for(template.id, participant, provider_id)
    return {
        "format": FORMAT,
        "exercise": chat.id if chat is not None else None,
        "copy": template.id if chat is None else None,
        "title": template.title,
        "purpose": template.purpose,
        "model": ({"id": model.id, "name": model.name, "provider": model.provider,
                   "identifier": model.model_identifier} if model is not None else None),
        "length": turn_limit(template, provider_id),
        "greeting": {"text": greeting["text"], "image": greeting["image_url"], "alt": greeting["alt"]},
        "cast": [{**views[s.id], "id": s.id} for s in cast],
        "main_speaker": main.id if main is not None else None,
        "guide": ({"id": guide.id, "title": guide.title, "body": guide.body_md, "opens_on_start": opens,
                   "to_model": to_model} if guide is not None else None),
        "need_help": need_help.for_chat(template, participant, guide is not None, provider_id),
        "safety": safety_info(provider_id),
        "agreement": DEFAULT_AGREEMENT,
        "writing_indicator": writing,
        "instructions": instructions,
        # Only when set, so exercises without one keep the versions they have.
        **({"final_phrase": chat.final_phrase} if chat is not None and chat.final_phrase else {}),
    }


def save(template, content):
    """The ExerciseVersion for content, made (and committed) only if it's new:
    most calls find it, write nothing and leave the session as it was."""
    data = capture.canonical(content)
    sha = capture.sha256(data)
    found = ExerciseVersion.query.filter_by(sha256=sha).first()
    if found is not None:
        return found
    record.insert_once(ExerciseVersion, {
        "sha256": sha, "content": data.decode("utf-8"), "flow_chat_id": template.flow_chat_id,
        "template_id": None if template.flow_chat_id else template.id})
    db.session.commit()
    return ExerciseVersion.query.filter_by(sha256=sha).one()


def opening(template, participant):
    """(the instructions a conversation starts with, the version it starts
    with), for a conversation about to start with this copy."""
    sections = template.get_system_prompt_sections()
    return SEPARATOR.join(section.text for section in sections), at_start(template, participant, sections)


def at_start(template, participant, sections):
    """The version a conversation starts with; sections are the instructions
    it starts with (ChatTemplate.get_system_prompt_sections). The
    participant's own researcher decides what's shown, as on the page."""
    return save(template, snapshot(template, participant, None, instructions_part(sections)))


def for_page(template, participant, conversation, provider_id=None, writing=None):
    """The version an exercise page shows: what's on it now, with the
    instructions its conversation started with (None if it started before
    0.9.0, when they weren't recorded this way)."""
    started = db.session.get(ExerciseVersion, conversation.version_id) if conversation.version_id else None
    instructions = started.data().get("instructions") if started is not None else None
    return save(template, snapshot(template, participant, provider_id, instructions, writing))


def checked(version_id, template, conversation):
    """The id of the version a page reported, if it's one this
    conversation's page could have shown: a version of this exercise copy,
    with the instructions the conversation started with. Else None."""
    if not isinstance(version_id, int) or isinstance(version_id, bool) or template is None:
        return None
    version = db.session.get(ExerciseVersion, version_id)
    if version is None:
        return None
    if template.flow_chat_id is not None:
        if version.flow_chat_id != template.flow_chat_id:
            return None
    elif version.template_id != template.id:
        return None
    started = db.session.get(ExerciseVersion, conversation.version_id) if conversation.version_id else None
    instructions = started.data().get("instructions") if started is not None else None
    return version.id if version.data().get("instructions") == instructions else None
