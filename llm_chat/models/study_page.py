"""Study pages: a few pages of Markdown a research team writes for the whole
study, such as "About this study" or "How to use Cloze". Participants find
them on Home and in the menu, and read them on a page of their own.

Pages are checked on save like guides (services/study_pages.py): images only
from the researcher's own media library, and a YouTube video only as a link
Cloze can read the video's id from. In the browser, renderStudyMarkdown
(static/js/shared.js) sanitizes the page and builds the video player itself.
"""
import time

from ..extensions import db


class StudyPage(db.Model):
    __tablename__ = 'study_pages'

    TITLE_LIMIT = 80
    BODY_LIMIT = 20_000
    # A few pages: each one is a menu item.
    PAGE_LIMIT = 12

    id = db.Column(db.Integer, primary_key=True)
    # The researcher who owns it. Always set from the signed-in user.
    owner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    title = db.Column(db.String(TITLE_LIMIT), nullable=False)
    body_md = db.Column(db.Text, nullable=False, default='')
    # The order on Home and in the menu, lowest first.
    position = db.Column(db.Integer, nullable=False, default=0)
    # Hidden pages are shown only to the researcher's test participants.
    hidden = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.Float, default=lambda: time.time())
    updated_at = db.Column(db.Float, default=lambda: time.time(), onupdate=lambda: time.time())
    # Soft delete: participants stop seeing it; the text is kept.
    deleted_at = db.Column(db.Float, nullable=True)

    @property
    def hidden_from_participants(self):
        """For the Hidden tag a test participant sees (participant/_exercises.html hidden_tag)."""
        return bool(self.hidden)

    def to_dict(self):
        return {
            'id': self.id,
            'title': self.title,
            'body_md': self.body_md,
            'position': self.position,
            'hidden': bool(self.hidden),
            'updated_at': self.updated_at,
        }
