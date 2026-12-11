import re
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

import httpx

from intake_web import allowed


SIZE_LIMIT = 2_000_000
LINK_LIMIT = 2000
PUBLICATION = re.compile(r'\.pdf$|/(?:notificationuser|bs_viewmasdirections)\.aspx$|/document-detail(?:/|$)|/legal/(?:circulars|regulations|master-circulars|master-circular)/.+\.html$', re.I)


class FeedError(ValueError):
    pass


def official_url(value, regulator):
    value = value.strip()
    if not value or len(value) > 2500 or re.search(r'[\x00-\x20\\\x7f]', value) or not allowed(value, regulator):
        raise FeedError(f'Use an official HTTPS address for {regulator}.')
    parts = urlsplit(value)
    return urlunsplit(('https', parts.hostname, parts.path or '/', parts.query, ''))


class ListingParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.link = None
        self.words = []
        self.label = ''

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            attrs = dict(attrs)
            self.link = attrs.get('href')
            self.label = attrs.get('aria-label') or attrs.get('title') or ''
            self.words = []
        elif tag == 'img' and self.link:
            self.words.append(dict(attrs).get('alt') or '')

    def handle_data(self, data):
        if self.link:
            self.words.append(data)

    def handle_endtag(self, tag):
        if tag == 'a' and self.link:
            self.links.append((self.link, ' '.join(self.words).strip() or self.label))
            self.link = None


def parse_listing(raw, base, regulator):
    if len(raw) > SIZE_LIMIT:
        raise FeedError('Listing is too large; use a more specific feed.')
    text = raw.decode('utf-8-sig', errors='replace')
    feed = re.search(r'<(?:[\w.-]+:)?(?:rss|feed|RDF)(?:\s|>)', text[:8192], re.I)
    if feed:
        if re.search(r'<!\s*(?:DOCTYPE|ENTITY)', text, re.I):
            raise FeedError('Unsupported XML declaration.')
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as error:
            raise FeedError('Unreadable XML feed.') from error
        if root.tag.rsplit('}', 1)[-1].lower() not in {'rss', 'rdf', 'feed'}:
            raise FeedError('Not a publication feed.')
        links = []
        for entry in root.iter():
            if entry.tag.rsplit('}', 1)[-1] in {'item', 'entry'}:
                url = next((node.get('href') or node.text for node in entry.findall('{*}link') if node.get('rel', 'alternate') == 'alternate'), None)
                title = entry.find('{*}title')
                links.append((url, ''.join(title.itertext()) if title is not None else ''))
    else:
        parser = ListingParser()
        parser.feed(text)
        parser.close()
        links = parser.links
    result = {}
    for link, title in links:
        if not link:
            continue
        try:
            target = official_url(urljoin(base, link.strip()), regulator)
        except ValueError:
            continue
        path = urlsplit(target).path
        if not feed and not PUBLICATION.search(path):
            continue
        if target == base:
            continue
        result[target] = (' '.join(title.split()) or path.rsplit('/', 1)[-1] or 'Publication')[:350]
        if len(result) > LINK_LIMIT:
            raise FeedError('Too many publications. Choose a more specific listing.')
    if not result and (not feed or links):
        raise FeedError('No supported publication links found. Use an official RSS/Atom feed or a public circular listing, not a homepage or JavaScript-only page.')
    return result


def fetch_listing(url, regulator):
    target = official_url(url, regulator)
    started = monotonic()
    try:
        with httpx.Client(timeout=8, follow_redirects=False, trust_env=False,
                          headers={'User-Agent': 'ClauseworkLab/1.0 (regulatory publication monitor)'}) as client:
            for _ in range(4):
                with client.stream('GET', target) as response:
                    if response.is_redirect and response.headers.get('location'):
                        target = official_url(urljoin(target, response.headers['location']), regulator)
                        continue
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes(32768):
                        data.extend(chunk)
                        if len(data) > SIZE_LIMIT or monotonic() - started > 25:
                            raise FeedError('Listing exceeded the scan size or time limit.')
                    if data.startswith(b'%PDF-'):
                        raise FeedError('This is a single PDF. Upload it, or monitor its publication listing instead.')
                    return parse_listing(data, target, regulator)
    except httpx.HTTPStatusError as error:
        raise FeedError(f'Regulator returned HTTP {error.response.status_code}.') from error
    except httpx.HTTPError as error:
        raise FeedError('Could not reach the regulator website.') from error
    raise FeedError('Too many redirects; enter the official final listing URL.')
