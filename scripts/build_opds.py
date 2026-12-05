"""Build the static OPDS acquisition feed from the published book list."""

from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit
from uuid import NAMESPACE_URL, uuid5

from lxml import etree, html

DOCS = Path(__file__).resolve().parents[1] / "docs"
FEED = DOCS / "opds.xml"
TITLE = "Українські книги"
ATOM = "http://www.w3.org/2005/Atom"
DCTERMS = "http://purl.org/dc/terms/"
OPDS = "http://opds-spec.org"
ACQUISITION = f"{OPDS}/acquisition/open-access"
FEED_TYPE = "application/atom+xml;profile=opds-catalog;kind=acquisition"
CATALOG_ID = "https://github.com/Vegasq/books#opds"
COVER_ROOT = "https://raw.githubusercontent.com/Vegasq/books/main/docs/"
FORMATS = {".epub": "application/epub+zip", ".fb2": "application/x-fictionbook+xml"}
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


def atom(parent, name, text=None, **attributes):
    child = etree.SubElement(parent, f"{{{ATOM}}}{name}", **attributes)
    child.text = text
    return child


def field(book, xpath):
    value = book.xpath(f"normalize-space({xpath})")
    if not value:
        raise ValueError(f"Missing {xpath} in catalog entry {book.get('id')}")
    return value


def public_url(url):
    address = urlsplit(url)
    if address.scheme != "https" or not address.hostname or address.username is not None:
        raise ValueError(f"Expected a public HTTPS catalog URL, got {url}")
    return url


def add_book(feed, book, updated, seen):
    title = field(book, "h2 | div/h2")
    author = field(book, './/p[@class="book-meta"]/text()[normalize-space()][1]')
    year = field(book, ".//time/@datetime")
    details = field(book, './/p[@class="book-edition"]')
    edition_url = public_url(field(book, './/a[@class="edition-link"]/@href'))
    edition_id = "urn:uuid:" + str(uuid5(NAMESPACE_URL, edition_url.lower()))
    if edition_id in seen:
        raise ValueError(f"Duplicate edition URL in catalog: {edition_url}")
    seen.add(edition_id)

    entry = atom(feed, "entry")
    atom(entry, "id", edition_id)
    atom(entry, "title", title)
    atom(entry, "updated", updated)
    atom(atom(entry, "author"), "name", author)
    atom(entry, "summary", details, type="text")
    etree.SubElement(entry, f"{{{DCTERMS}}}language").text = book.get("data-language", "uk")
    etree.SubElement(entry, f"{{{DCTERMS}}}issued").text = year
    atom(entry, "link", rel="alternate", href=edition_url, type="text/html")

    cover = PurePosixPath(field(book, './/img[@class="cover"]/@src'))
    if cover.parent != PurePosixPath("covers") or not (DOCS / cover).is_file():
        raise ValueError(f"Missing catalog thumbnail for {title}: {cover}")
    cover_url = COVER_ROOT + quote(str(cover))
    for relation in (f"{OPDS}/image", f"{OPDS}/image/thumbnail"):
        atom(entry, "link", rel=relation, href=cover_url, type="image/jpeg")

    downloads = book.xpath('.//ul[@class="download-list"]//a[@href]')
    if not downloads:
        raise ValueError(f"No published downloads for {title}")
    for download in downloads:
        url = public_url(download.get("href"))
        suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
        if suffix not in FORMATS:
            raise ValueError(f"Unsupported catalog download: {url}")
        label = field(download, "text()[normalize-space()][1]")
        atom(entry, "link", rel=ACQUISITION, href=url, type=FORMATS[suffix], title=label)


def catalog(updated):
    page = html.fromstring((DOCS / "index.html").read_text(encoding="utf-8"))
    books = page.xpath('//*[@id="books"]//article[@class="book"]')
    if not books:
        raise ValueError("No published book entries found")
    feed = etree.Element(f"{{{ATOM}}}feed", nsmap={None: ATOM, "dc": DCTERMS}, attrib={XML_LANG: "uk"})
    atom(feed, "id", CATALOG_ID)
    atom(feed, "title", TITLE)
    atom(feed, "updated", updated)
    for relation in ("self", "start"):
        atom(feed, "link", rel=relation, href=FEED.name, type=FEED_TYPE)
    seen = set()
    for book in books:
        add_book(feed, book, updated, seen)
    return etree.tostring(feed, encoding="UTF-8", xml_declaration=True, pretty_print=True)


def main():
    previous = FEED.read_bytes() if FEED.is_file() else b""
    if previous:
        timestamp = etree.fromstring(previous).findtext(f"{{{ATOM}}}updated")
        if catalog(timestamp) == previous:
            return
    updated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    FEED.write_bytes(catalog(updated))


if __name__ == "__main__":
    main()
