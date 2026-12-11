from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException


DOMAINS = {'RBI': ('rbi.org.in',), 'SEBI': ('sebi.gov.in',), 'IRDAI': ('irdai.gov.in',)}
LIMIT = 8 * 1024 * 1024


def allowed(url, regulator):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        return (parsed.scheme == 'https' and not parsed.username and not parsed.password and parsed.port in (None, 443)
                and any(host == domain or host.endswith('.' + domain) for domain in DOMAINS.get(regulator, ())))
    except ValueError:
        return False


class PdfLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get('href') if tag == 'a' else None
        if href and urlsplit(href).path.lower().endswith('.pdf'):
            self.links.append(href)


def download(url, regulator):
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
        try:
            for _ in range(5):
                if not allowed(url, regulator):
                    raise HTTPException(422, 'Use an HTTPS URL on the selected regulator’s official domain.')
                with client.stream('GET', url) as response:
                    if response.is_redirect and response.headers.get('location'):
                        url = urljoin(url, response.headers['location'])
                        continue
                    response.raise_for_status()
                    payload = bytearray()
                    for chunk in response.iter_bytes(65536):
                        payload.extend(chunk)
                        if len(payload) > LIMIT:
                            raise HTTPException(413, 'Source exceeds the 8 MiB demo limit.')
                    if payload.startswith(b'%PDF-'):
                        return bytes(payload), url
                    if 'html' in response.headers.get('content-type', ''):
                        parser = PdfLinks()
                        parser.feed(payload.decode('utf-8', 'replace'))
                        links = {urljoin(url, link) for link in parser.links if allowed(urljoin(url, link), regulator)}
                        if len(links) == 1:
                            url = links.pop()
                            continue
                    raise HTTPException(422, 'Use a direct circular PDF or an official page linking to one PDF.')
        except httpx.HTTPError as error:
            raise HTTPException(502, 'The regulator website could not be reached. Upload the PDF instead.') from error
    raise HTTPException(422, 'Too many redirects; use the final official PDF URL.')
