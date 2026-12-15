"""Checking Markdown a research team writes for participants: guides, study
pages and the Home message.

Images: every image must be a /media/<public_id> from the researcher's own
library, written inline (![alt](src)) or as <img src>, since references and
srcset aren't checked. One already in the text may stay after it has left the
library (places already using an image keep it).

Picture sizes: the quoted part after a picture's link (its title) can be a
size: small, medium, large, full, or a width and height in pixels
(picture_size). One that looks like a size but isn't is refused on save, with
its line number; anything else stays a tooltip.

Videos (study pages and the Home message): a YouTube link on a line of its
own becomes a player on the participant's page. Cloze accepts only the forms
youtube.com/watch?v=, youtu.be/, youtube.com/embed/ and youtube.com/shorts/,
and keeps only the 11-character video id (youtube_id); a link on its own line
that points at YouTube but isn't one of those is refused on save.

The real boundary is in the browser: renderGuideMarkdown and
renderStudyMarkdown (static/js/shared.js) keep only safe tags, drop any other
image, and build the video player from the id alone.
"""
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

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


# ── Picture sizes ──────────────────────────────────────────────────
# The same rule as pictureSize in static/js/shared.js.

PICTURE_WIDTHS = {'small': 160, 'medium': 320, 'large': 480}
PICTURE_MIN, PICTURE_MAX = 16, 2000
_PICTURE_SIZE = re.compile(r'(?:([0-9]+) *(?:px)?)? *(?:[x×] *([0-9]+) *(?:px)?)?')
# Only digits, x, ×, px and spaces: a size, or a mistyped one.
_LOOKS_LIKE_SIZE = re.compile(r'[0-9x× p]*[0-9][0-9x× p]*')
# ![alt](src "title"), with the title in "", '' or ().
_IMAGE_WITH_TITLE = re.compile(
    r'!\[(?:[^\]\\]|\\.)*\]\(\s*<?[^\s)>]*>?\s+(?:"([^"]*)"|\'([^\']*)\'|\(([^)]*)\))\s*\)')
PICTURE_SIZE_ERROR = ("A picture's size is small, medium, large, full, or a width and height in pixels "
                      f"from {PICTURE_MIN} to {PICTURE_MAX:,}, like 300 or 300x200.")


def picture_size(title):
    """{'full', 'width', 'height'} from a picture's title, or None when it
    isn't a size (then it stays a tooltip)."""
    text = (title or '').strip().lower()
    if not text:
        return None
    if text == 'full':
        return {'full': True, 'width': None, 'height': None}
    if text in PICTURE_WIDTHS:
        return {'full': False, 'width': PICTURE_WIDTHS[text], 'height': None}
    match = _PICTURE_SIZE.fullmatch(text)
    if not match or not (match.group(1) or match.group(2)):
        return None
    width, height = (int(g) if g else None for g in match.groups())
    if any(n is not None and not PICTURE_MIN <= n <= PICTURE_MAX for n in (width, height)):
        return None
    return {'full': False, 'width': width, 'height': height}


def _check_picture_sizes(body):
    """A picture title that looks like a size must be one. Raises ValueError
    with the line number."""
    for number, line in enumerate(body.splitlines(), start=1):
        for match in _IMAGE_WITH_TITLE.finditer(line):
            title = next((g for g in match.groups() if g is not None), '')
            text = title.strip().lower()
            if _LOOKS_LIKE_SIZE.fullmatch(text) and picture_size(text) is None:
                raise ValueError(f'Line {number}: {PICTURE_SIZE_ERROR}')


def checked_body(body, previous, researcher, name, limit):
    """body, checked: text of at most limit characters, whose images all come
    from the researcher's library, apart from ones already in previous (the
    saved text). name says what it is in messages ("guide", "study page").
    Raises ValueError with a message safe to show."""
    body = body or ''
    if not isinstance(body, str):
        raise ValueError(f'The {name} must be text.')
    if len(body) > limit:
        raise ValueError(f'A {name} can be at most {limit:,} characters.')
    _check_image_forms(body, name)
    _check_picture_sizes(body)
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


# ── YouTube videos ─────────────────────────────────────────────────
# The same rule as youtubeVideoId in static/js/shared.js.

_VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')
_YOUTUBE_HOSTS = ('youtube.com', 'www.youtube.com', 'm.youtube.com')
_SHORT_HOST = 'youtu.be'
_EMBED_PATH = re.compile(r'/(?:embed|shorts)/([^/]+)/?')
# A link that points at YouTube, with or without its https://.
_LOOKS_LIKE_YOUTUBE = re.compile(r'(?:https?://)?(?:(?:www|m)\.)?(?:youtube\.com|youtu\.be)(?:[/?#]|$)',
                                 re.IGNORECASE)
# A line that is only a link: <url>, url, or [title](url "optional title").
_BARE_LINK = re.compile(r'<?(\S+?)>?')
_TITLED_LINK = re.compile(r'\[(?P<title>[^\]]*)\]\(\s*<?(?P<url>[^\s>)]+)>?(?:\s+(?:"[^"]*"|\'[^\']*\'))?\s*\)')
_FENCE = re.compile(r' {0,3}(```|~~~)')


def youtube_id(url):
    """The 11-character id of a YouTube video, from a link in one of the
    forms Cloze accepts; None for anything else."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ('https', 'http') or port is not None or parts.username or parts.password:
        return None
    host = (parts.hostname or '').lower()
    candidate = None
    if host == _SHORT_HOST:
        candidate = parts.path[1:]
    elif host in _YOUTUBE_HOSTS:
        if parts.path == '/watch':
            values = parse_qs(parts.query).get('v') or []
            candidate = values[0] if len(values) == 1 else None
        else:
            match = _EMBED_PATH.fullmatch(parts.path)
            candidate = match.group(1) if match else None
    return candidate if candidate and _VIDEO_ID.fullmatch(candidate) else None


def video_links(body):
    """[(line number, link)] for each line that is only a link pointing at
    YouTube, outside code: the lines the participant's page turns into a
    video player when the link is one Cloze accepts."""
    found, fence = [], None
    for number, line in enumerate((body or '').splitlines(), start=1):
        opening = _FENCE.match(line)
        if fence is not None:
            if opening and opening.group(1) == fence:
                fence = None
            continue
        if opening:
            fence = opening.group(1)
            continue
        if line.startswith(('    ', '\t')):
            continue   # indented code
        text = line.strip()
        match = _TITLED_LINK.fullmatch(text) or _BARE_LINK.fullmatch(text)
        if not match:
            continue
        url = match.group('url') if 'url' in match.groupdict() else match.group(1)
        if _LOOKS_LIKE_YOUTUBE.match(url):
            found.append((number, url))
    return found


def check_videos(body, allowed=True):
    """Every YouTube link on a line of its own must be one Cloze can play,
    and there are none when the admin has turned videos off
    (services/study_features.py).
    Raises ValueError with a message safe to show."""
    for number, url in video_links(body):
        if not allowed:
            raise ValueError(f"Line {number}: Videos aren't allowed on this Cloze. Your admin can turn them on.")
        full = url if re.match(r'https?://', url, re.IGNORECASE) else f'https://{url}'
        if youtube_id(full) is None:
            raise ValueError(f"Line {number}: Cloze can't play this YouTube link. Use the video's "
                             "youtube.com/watch?v=… or youtu.be/… link.")
