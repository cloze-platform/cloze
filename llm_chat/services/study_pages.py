"""Study pages and the Home message: what a research team writes for the
whole study (models/study_page.py, ProviderFeatureFlags.study_message).

Both are Markdown with images from the researcher's own library and YouTube
videos, checked on save by services/researcher_markdown.py and rendered in
the browser by renderStudyMarkdown (static/js/shared.js). Participants read
them live, under the same rule as guides and media: only their own
researcher's. A hidden page is shown only to that researcher's test
participants, marked Hidden.
"""
from ..extensions import db
from ..models import StudyPage
from . import study_features
from .researcher_markdown import check_videos, checked_body

MESSAGE_LIMIT = 5_000


def _checked_text(body, previous, researcher, name, limit):
    body = checked_body(body, previous, researcher, name, limit)
    check_videos(body, allowed=study_features.videos_allowed())
    return body


def apply_page_fields(page, data, researcher):
    """Copy title, body_md and hidden onto a StudyPage. Raises ValueError
    with a message safe to show."""
    if 'title' in data or page.id is None:
        title = data.get('title')
        if not isinstance(title, str) or not title.strip():
            raise ValueError('Give the page a title.')
        if len(title.strip()) > StudyPage.TITLE_LIMIT:
            raise ValueError(f'A title can be at most {StudyPage.TITLE_LIMIT} characters.')
        page.title = title.strip()
    if 'body_md' in data:
        page.body_md = _checked_text(data.get('body_md'), page.body_md, researcher, 'study page',
                                     StudyPage.BODY_LIMIT)
    if 'hidden' in data:
        if not isinstance(data['hidden'], bool):
            raise ValueError('hidden must be true or false.')
        page.hidden = data['hidden']


def apply_study_message(flags, data, researcher):
    """Copy study_message onto a researcher's ProviderFeatureFlags. Empty
    text means no message. Raises ValueError with a message safe to show."""
    if 'study_message' not in data:
        return
    body = _checked_text(data.get('study_message'), flags.study_message, researcher, 'Home message',
                         MESSAGE_LIMIT)
    flags.study_message = body if body.strip() else None


def own_pages(owner_id):
    """A researcher's pages, in their order, hidden ones included."""
    return (StudyPage.query.filter(StudyPage.owner_id == owner_id, StudyPage.deleted_at.is_(None))
            .order_by(StudyPage.position, StudyPage.id))


def pages_for(provider_id, test=False):
    """The pages a participant of provider_id sees, in the team's order: the
    shown ones, and for a test participant the hidden ones too."""
    if provider_id is None:
        return []
    query = own_pages(provider_id)
    if not test:
        query = query.filter(StudyPage.hidden.is_(False))
    return query.all()


def page_for(page_id, provider_id, test=False):
    """One page a participant of provider_id may read, or None."""
    page = db.session.get(StudyPage, page_id)
    if (page is None or provider_id is None or page.owner_id != provider_id or page.deleted_at is not None
            or (page.hidden and not test)):
        return None
    return page
