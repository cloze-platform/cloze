"""Checking Markdown a research team writes for participants, starting with
guides.

Images: every image must be a /media/<public_id> from the researcher's own
library, written inline (![alt](src)) or as <img src>, since references and
srcset aren't checked. One already in the text may stay after it has left the
library (places already using an image keep it).

The real boundary is in the browser: renderGuideMarkdown
(static/js/shared.js) keeps only safe tags and drops any other image.
"""
import re
from html.parser import HTMLParser

from ..media import access
from ..models import MediaAsset

IMAGE_LIMIT = 200
_MEDIA_SRC = re.compile(r'^/media/([0-9a-fA-F-]{36})(?:\?r=(?:display|thumb))?$')


class _HtmlImages(HTMLParser):
    """<img src> in HTML written into the text, read the way a browser reads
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
    """Every image source written in the text, as Markdown or HTML."""
    body = body or ''
    html = _HtmlImages()
    html.feed(body)
    html.close()
    return _markdown_images(body)[0] + html.sources


def _check_image_forms(body, name):
    """Images only in the forms the check below can read. Raises ValueError."""
    if body.count('![') + body.lower().count('<img') > IMAGE_LIMIT:
        raise ValueError(f'A {name} can have up to {IMAGE_LIMIT} images.')
    html = _HtmlImages()
    html.feed(body)
    html.close()
    if html.srcset or _markdown_images(body)[1]:
        raise ValueError('Write each image as ![description](/media/…), the way Insert image does.')


def _media_id(src):
    match = _MEDIA_SRC.match(src)
    return access.canonical_id(match.group(1)) if match else None


def checked_body(body, previous, researcher, name, limit):
    """body, checked: text of at most limit characters, whose images all come
    from the researcher's library, apart from ones already in previous (the
    saved text). name says what it is in messages ("guide").
    Raises ValueError with a message safe to show."""
    body = body or ''
    if not isinstance(body, str):
        raise ValueError(f'The {name} must be text.')
    if len(body) > limit:
        raise ValueError(f'A {name} can be at most {limit:,} characters.')
    _check_image_forms(body, name)
    already = {_media_id(s) for s in image_sources(previous)} - {None}
    for src in image_sources(body):
        public_id = _media_id(src)
        if public_id is None:
            raise ValueError(f'Images in a {name} must come from your media library.')
        if public_id in already:
            continue
        asset = access.owned_asset(researcher, public_id)
        if asset is None or asset.kind != MediaAsset.KIND_IMAGE:
            raise ValueError(f'Images in a {name} must come from your media library.')
    return body
