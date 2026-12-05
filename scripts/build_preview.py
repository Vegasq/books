"""Build a small, script-free browser excerpt from a published EPUB."""

import argparse
from io import BytesIO
from pathlib import Path
import posixpath
from urllib.parse import unquote, urlsplit
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from lxml import etree
from PIL import Image

XHTML = "http://www.w3.org/1999/xhtml"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
EPUB = "http://www.idpf.org/2007/ops"
XML = "http://www.w3.org/XML/1998/namespace"
CONTAINER = "urn:oasis:names:tc:opendocument:xmlns:container"
SAFE = set("h1 h2 h3 h4 p br em i strong b small span sup sub cite blockquote figure figcaption img hr ul ol li dl dt dd".split())
WRAPPERS = {"article", "body", "div", "main", "section"}
STYLE = """body {font-family: Georgia, serif; line-height: 1.6; color: #24251f;}
h1, h2, h3, h4 {line-height: 1.2; break-after: avoid;}
p {margin: .5em 0;} figure {margin: 1em 0; break-inside: avoid;}
img {max-width: 100%; max-height: 65vh; object-fit: contain;}
figcaption {font-size: .88em;} .verse {margin-inline-start: 1em;}
"""


def parse(content):
    return etree.fromstring(content, etree.XMLParser(resolve_entities=False, no_network=True))


def xml(node):
    return etree.tostring(node, encoding="utf-8", xml_declaration=True)


def element(parent, namespace, name, value=None, **attributes):
    node = etree.SubElement(parent, f"{{{namespace}}}{name}", attributes)
    node.text = value
    return node


def page(language, title):
    node = etree.Element(f"{{{XHTML}}}html", nsmap={None: XHTML, "epub": EPUB},
                         attrib={"lang": language, f"{{{XML}}}lang": language})
    head = element(node, XHTML, "head")
    element(head, XHTML, "title", title)
    element(head, XHTML, "link", rel="stylesheet", href="preview.css")
    return node, element(node, XHTML, "body")


def local_member(owner, reference):
    url = urlsplit(reference)
    if url.scheme or url.netloc or not url.path or url.path.startswith("/"):
        return ""
    return posixpath.normpath(posixpath.join(posixpath.dirname(owner), unquote(url.path)))


def add_image(source, owner, reference, images):
    member = local_member(owner, reference)
    if member in images:
        return images[member][0]
    if len(images) >= 7 or member not in source.namelist():
        return None
    try:
        with Image.open(BytesIO(source.read(member))) as image:
            frame = image.convert("RGB")
            frame.thumbnail((1000, 1000), Image.Resampling.LANCZOS)
            output = BytesIO()
            frame.save(output, "JPEG", quality=83, optimize=True)
    except (OSError, ValueError):
        return None
    name = f"image-{len(images) + 1}.jpg"
    images[member] = name, output.getvalue()
    return name


def copy_block(node, parent, source, owner, images):
    if not isinstance(node.tag, str):
        return
    tag = etree.QName(node).localname
    if tag in WRAPPERS or tag == "a":
        if node.text and node.text.strip():
            element(parent, XHTML, "span", node.text)
        for child in node:
            copy_block(child, parent, source, owner, images)
            if child.tail and child.tail.strip():
                element(parent, XHTML, "span", child.tail)
        return
    if tag not in SAFE:
        return
    attributes = {"class": "verse"} if "verse" in node.get("class", "").split() else {}
    if tag == "img":
        name = add_image(source, owner, node.get("src", ""), images)
        if not name:
            return
        attributes.update(src=name, alt=node.get("alt", ""))
    target = element(parent, XHTML, tag, node.text, **attributes)
    for child in node:
        copy_block(child, target, source, owner, images)
        if len(target):
            target[-1].tail = (target[-1].tail or "") + (child.tail or "")
        else:
            target.text = (target.text or "") + (child.tail or "")


def blocks(parent):
    for node in parent:
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node).localname in WRAPPERS:
            yield from blocks(node)
        else:
            yield node


def package_for(identifier, title, author, language, modified, images):
    package = etree.Element(f"{{{OPF}}}package", nsmap={None: OPF, "dc": DC},
                            attrib={"version": "3.0", "unique-identifier": "book-id"})
    md = element(package, OPF, "metadata")
    element(md, DC, "identifier", "urn:uuid:" + str(uuid5(NAMESPACE_URL, identifier + "#excerpt")), id="book-id")
    element(md, DC, "title", title)
    element(md, DC, "creator", author)
    element(md, DC, "language", language)
    element(md, OPF, "meta", modified, property="dcterms:modified")
    manifest = element(package, OPF, "manifest")
    for name, href, media, extra in (
        ("text", "excerpt.xhtml", "application/xhtml+xml", {}),
        ("nav", "nav.xhtml", "application/xhtml+xml", {"properties": "nav"}),
        ("css", "preview.css", "text/css", {}),
        *((Path(name).stem, name, "image/jpeg", {}) for name, _ in images.values()),
    ):
        element(manifest, OPF, "item", id=name, href=href, **{"media-type": media}, **extra)
    element(element(package, OPF, "spine"), OPF, "itemref", idref="text")
    return package


def build_preview(original, destination):
    images = {}
    with ZipFile(original) as source:
        container = parse(source.read("META-INF/container.xml"))
        opf = container.find(f".//{{{CONTAINER}}}rootfile").get("full-path")
        package = parse(source.read(opf))
        metadata = package.find(f"{{{OPF}}}metadata")
        title = metadata.findtext(f"{{{DC}}}title")
        author = metadata.findtext(f"{{{DC}}}creator")
        language = metadata.findtext(f"{{{DC}}}language") or "uk"
        modified = metadata.findtext(f'{{{OPF}}}meta[@property="dcterms:modified"]') or "2000-01-01T00:00:00Z"
        identifier = metadata.findtext(f"{{{DC}}}identifier") or original.stem
        excerpt, body = page(language, title)
        items = {item.get("id"): item for item in package.findall(f".//{{{OPF}}}item")}
        word_count = 0
        for ref in package.findall(f".//{{{OPF}}}itemref"):
            item = items[ref.get("idref")]
            owner = local_member(opf, item.get("href"))
            if ref.get("linear") == "no" or item.get("media-type") != "application/xhtml+xml":
                continue
            if Path(owner).stem in {"cover", "digitization", "titlepage"}:
                continue
            content = parse(source.read(owner)).find(f"{{{XHTML}}}body")
            if content is None:
                continue
            # Open the excerpt on the text, past standalone title pages and plates.
            if not word_count:
                paragraphs = content.findall(f".//{{{XHTML}}}p")
                if sum(len(" ".join(p.itertext()).split()) for p in paragraphs) < 20:
                    continue
            for node in blocks(content):
                copy_block(node, body, source, owner, images)
                word_count = len(" ".join(body.itertext()).split())
                if word_count >= 1550:
                    break
            if word_count >= 1550:
                break
        if word_count < 30:
            raise ValueError(f"No readable excerpt in {original.name}")
    nav, nav_body = page(language, title)
    toc = element(nav_body, XHTML, "nav", **{f"{{{EPUB}}}type": "toc"})
    li = element(element(toc, XHTML, "ol"), XHTML, "li")
    element(li, XHTML, "a", title, href="excerpt.xhtml")
    package = package_for(identifier, title, author, language, modified, images)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, "w", ZIP_DEFLATED) as excerpt_zip:
        def add(name, data, compression=ZIP_DEFLATED):
            excerpt_zip.writestr(ZipInfo(name), data, compress_type=compression)

        add("mimetype", "application/epub+zip", ZIP_STORED)
        add("META-INF/container.xml",
            f'<container xmlns="{CONTAINER}" version="1.0"><rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        add("EPUB/book.opf", xml(package))
        add("EPUB/excerpt.xhtml", xml(excerpt))
        add("EPUB/nav.xhtml", xml(nav))
        add("EPUB/preview.css", STYLE)
        for name, data in images.values():
            add(f"EPUB/{name}", data, ZIP_STORED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    build_preview(args.original, args.destination)
