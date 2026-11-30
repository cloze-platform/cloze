"""Guides: checking what researchers write, finding a chat's guide, and (only
when the team turns it on) giving the model the guide's text, as part of the
prompt a conversation starts with.

A guide is the first researcher-written Markdown that participants see with
images, so it is checked twice: here, on save, every image must be a
/media/<public_id> from the researcher's own library, written inline
(![alt](src)) or as <img src>, since references and srcset aren't checked;
and in the browser, renderGuideMarkdown (static/js/shared.js), which is the
real boundary: it keeps only safe tags and drops any other image. Replies
keep their own, stricter, rendering.
"""
import re
from html.parser import HTMLParser

from sqlalchemy.exc import IntegrityError

from prompts.composer import GUIDE_HEADING, guide_text as _guide_text

from ..extensions import db
from ..media import access
from ..models import AdminSettings, Guide, MediaAsset
from ..utils.settings_resolution import get_provider_id_for_patient

IMAGE_LIMIT = 200
_MEDIA_SRC = re.compile(r'^/media/([0-9a-fA-F-]{36})(?:\?r=(?:display|thumb))?$')

# The heading the model's copy of a guide sits under (prompts/composer.py).
MODEL_HEADING = GUIDE_HEADING
GUIDE_TAG = "<exercise_guide>"

# The id of the first conversation that started with the guide in its stored
# prompt. Conversations before it were started when the guide was added at
# each reply instead, and keep getting it that way until they end.
STORED_FROM = "guide_in_stored_prompt_from"


class _HtmlImages(HTMLParser):
    """<img src> in HTML written into a guide, read the way a browser reads
    attributes (quotes, entities, a ">" inside an attribute, spaces)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sources = []
        self.srcset = False

    def handle_starttag(self, tag, attrs):
        if any(name == 'srcset' for name, _ in attrs):
            self.srcset = True
        if tag == 'img':
            self.sources.append(next(((value or '').strip() for name, value in attrs if name == 'src'), ''))

    handle_startendtag = handle_starttag


def _markdown_images(body):
    """(sources of ![alt](src) images, whether there are other images: ones
    written by reference, ![alt][label] or ![label]). Brackets inside the alt
    text are balanced, as Markdown does."""
    sources, by_reference, i = [], False, 0
    while True:
        start = body.find('![', i)
        if start < 0:
            return sources, by_reference
        i = start + 2
        depth, j = 1, i
        while j < len(body) and depth:
            c = body[j]
            if c == '\\':
                j += 2
                continue
            depth += {'[': 1, ']': -1}.get(c, 0)
            j += 1
        if depth:
            continue   # never closed: not an image
        if body.startswith('(', j):
            dest = body[j + 1:].lstrip()
            if dest.startswith('<'):
                dest = dest[1:]
            sources.append(re.split(r'[\s)>]', dest, maxsplit=1)[0])
        else:
            by_reference = True


def image_sources(body):
    """Every image source written in a guide, as Markdown or HTML."""
    body = body or ''
    html = _HtmlImages()
    html.feed(body)
    html.close()
    return _markdown_images(body)[0] + html.sources


def _check_image_forms(body):
    """Images only in the forms the check below can read. Raises ValueError."""
    if body.count('![') + body.lower().count('<img') > IMAGE_LIMIT:
        raise ValueError(f'A guide can have up to {IMAGE_LIMIT} images.')
    html = _HtmlImages()
    html.feed(body)
    html.close()
    if html.srcset or _markdown_images(body)[1]:
        raise ValueError('Write each image as ![description](/media/…), the way Insert image does.')


def _media_id(src):
    match = _MEDIA_SRC.match(src)
    return access.canonical_id(match.group(1)) if match else None


def apply_guide_fields(guide, data, researcher):
    """Copy title and body_md onto a Guide. Every image must be in the
    researcher's library; one already in the guide may stay after it has
    left the library (places already using an image keep it). Raises
    ValueError with a message safe to show."""
    if 'title' in data or guide.id is None:
        title = data.get('title')
        if not isinstance(title, str) or not title.strip():
            raise ValueError('Give the guide a title.')
        if len(title.strip()) > Guide.TITLE_LIMIT:
            raise ValueError(f'A title can be at most {Guide.TITLE_LIMIT} characters.')
        guide.title = title.strip()
    if 'body_md' in data:
        body = data.get('body_md') or ''
        if not isinstance(body, str):
            raise ValueError('The guide must be text.')
        if len(body) > Guide.BODY_LIMIT:
            raise ValueError(f'A guide can be at most {Guide.BODY_LIMIT:,} characters.')
        _check_image_forms(body)
        already = {_media_id(s) for s in image_sources(guide.body_md)} - {None}
        for src in image_sources(body):
            public_id = _media_id(src)
            if public_id is None:
                raise ValueError('Images in a guide must come from your media library.')
            if public_id in already:
                continue
            asset = access.owned_asset(researcher, public_id)
            if asset is None or asset.kind != MediaAsset.KIND_IMAGE:
                raise ValueError('Images in a guide must come from your media library.')
        guide.body_md = body


def apply_chat_guide_fields(chat, data, researcher):
    """Copy guide_id, guide_opens_on_start and guide_to_model onto a FlowChat.
    The guide must be one of the researcher's own."""
    if 'guide_id' in data:
        guide_id = data['guide_id']
        if guide_id in (None, ''):
            chat.guide_id = None
        elif guide_id == chat.guide_id:
            pass   # unchanged
        else:
            guide = db.session.get(Guide, guide_id) if isinstance(guide_id, int) and not isinstance(guide_id, bool) else None
            if guide is None or guide.owner_id != researcher.id or guide.deleted_at is not None:
                raise ValueError('That guide isn\'t one of yours.')
            chat.guide_id = guide.id
    for key in ('guide_opens_on_start', 'guide_to_model'):
        if key in data:
            if not isinstance(data[key], bool):
                raise ValueError(f'{key} must be true or false.')
            setattr(chat, key, data[key])


def guide_for_template(template, participant, provider_id=None):
    """(Guide, opens_on_start, to_model) for a participant's chat, or
    (None, False, False). Read live, under the same rule as greetings, casts
    and media: only a chat from the participant's own researcher counts.
    Pass provider_id when the page already knows the participant's researcher."""
    chat = template.flow_chat if template is not None else None
    if chat is None or not chat.guide_id:
        return None, False, False
    if provider_id is None:
        provider_id = get_provider_id_for_patient(participant.id)
    if chat.phase.flow.provider_id != provider_id:
        return None, False, False
    guide = db.session.get(Guide, chat.guide_id)
    if guide is None or guide.owner_id != provider_id or guide.deleted_at is not None:
        return None, False, False
    return guide, bool(chat.guide_opens_on_start), bool(chat.guide_to_model)


def model_guide(template, participant):
    """The chat's guide when the model is to be given it, else None."""
    guide, _, to_model = guide_for_template(template, participant)
    if guide is None or not to_model or not guide.body_md.strip():
        return None
    return guide


def note_stored_from(conversation):
    """Mark the first conversation whose stored prompt can hold the guide
    (see STORED_FROM). Called when a conversation starts; only the first
    call writes."""
    if AdminSettings.query.filter_by(setting_name=STORED_FROM).first() is not None:
        return
    try:
        with db.session.begin_nested():
            db.session.add(AdminSettings(
                setting_name=STORED_FROM, setting_value=str(conversation.id),
                description="Conversations before this id get their chat's guide at each reply."))
    except IntegrityError:
        pass   # another conversation started at the same moment and wrote it


def with_guide(system_prompt, template, participant, conversation):
    """The system prompt to send. A conversation started before the guide
    moved into the stored prompt gets the guide after it, read fresh, until it
    ends; any other conversation's stored prompt is sent as it is."""
    if GUIDE_TAG in (system_prompt or "") or not _started_before_stored_guides(conversation):
        return system_prompt
    guide = model_guide(template, participant)
    if guide is None:
        return system_prompt
    section = _guide_text(guide.title, guide.body_md)
    return f"{system_prompt}\n\n{section}" if system_prompt else section


def _started_before_stored_guides(conversation):
    setting = AdminSettings.query.filter_by(setting_name=STORED_FROM).first()
    return setting is None or conversation.id < int(setting.setting_value)
