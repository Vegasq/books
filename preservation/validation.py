"""Check package integrity and run the validators available on this machine."""

from base64 import b64decode
from io import BytesIO
from pathlib import PurePosixPath
import posixpath
import subprocess
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile, ZIP_STORED

from lxml import etree as X
from PIL import Image

from .common import BookError, digest, read_json, write_json
from .ebooks import FB, LINK


def epub_structure(path):
    with ZipFile(path) as archive:
        entries=archive.infolist()
        files=set(archive.namelist())
        if (not entries or entries[0].filename!="mimetype" or entries[0].compress_type!=ZIP_STORED or
                archive.read("mimetype")!=b"application/epub+zip" or len(files)!=len(entries)):
            raise BookError(f"Invalid EPUB container: {path.name}")
        if archive.testzip() is not None:
            raise BookError(f"The EPUB archive failed its checksum: {path.name}")
        container=X.fromstring(archive.read("META-INF/container.xml"))
        opf=container.find(".//{*}rootfile").get("full-path")
        prefix=posixpath.dirname(opf)
        package=X.fromstring(archive.read(opf))
        items=package.findall(".//{*}manifest/{*}item")
        manifest={item.get("id"):posixpath.join(prefix,item.get("href")) for item in items}
        if len(items)!=len(manifest) or not set(manifest.values())<=files:
            raise BookError(f"The EPUB manifest is inconsistent: {path.name}")
        if not all(item.get("idref") in manifest for item in package.findall(".//{*}itemref")):
            raise BookError(f"The EPUB spine contains a missing file: {path.name}")
        pages={f:X.fromstring(archive.read(f)) for f in manifest.values() if f.endswith(".xhtml")}
        anchors={p:set(root.xpath("//*[@id]/@id")) for p,root in pages.items()}
        for page,root in pages.items():
            for name in ("href","src"):
                for url in root.xpath(f"//@{name}"):
                    address=urlsplit(url)
                    if address.scheme or address.netloc:
                        continue
                    target=posixpath.normpath(posixpath.join(posixpath.dirname(page),
                                                            unquote(address.path))) if address.path else page
                    if target not in files or (address.fragment and
                                               unquote(address.fragment) not in anchors.get(target,set())):
                        raise BookError(f"Broken EPUB reference in {page}: {url}")
        for file in manifest.values():
            if PurePosixPath(file).suffix==".jpg":
                with Image.open(BytesIO(archive.read(file))) as im:
                    im.verify()


def fb2_structure(path, schema_path):
    data=X.parse(str(path), X.XMLParser(resolve_entities=False,no_network=True))
    if data.getroot().tag!=f"{{{FB}}}FictionBook":
        raise BookError(f"Unexpected FB2 namespace: {path.name}")
    ids=data.xpath("//*[@id]/@id")
    if len(ids)!=len(set(ids)):
        raise BookError(f"FB2 contains duplicate reference IDs: {path.name}")
    binary={v.get("id"):v for v in data.findall(f".//{{{FB}}}binary")}
    for image in data.findall(f".//{{{FB}}}image"):
        asset=image.get(f"{{{LINK}}}href","")
        if not asset.startswith("#") or asset[1:] not in binary:
            raise BookError(f"Missing FB2 illustration: {asset}")
    for asset in binary.values():
        with Image.open(BytesIO(b64decode(asset.text,validate=True))) as file:
            file.verify()
    if schema_path:
        schema=X.XMLSchema(X.parse(str(schema_path),X.XMLParser(resolve_entities=False,no_network=True)))
        if not schema.validate(data):
            raise BookError(f"FB2 schema validation failed for {path.name}: {schema.error_log.last_error.message}")


def validate(job, strict=False):
    file=job.work/"build.json"
    if not file.is_file():
        raise BookError("Run build before validation.")
    build=read_json(file)
    epubcheck=job.tool("epubcheck","epubcheck-5.4.0/epubcheck.jar",required=strict,search_path=False)
    fb_schema=job.tool("fb2_schema","fb-schema/FictionBook.xsd",required=strict,search_path=False)
    java=job.tool("java",required=bool(epubcheck))
    results=[]
    for output in build["outputs"]:
        path=job.output/output["file"]
        if not path.is_file() or digest(path)!=output["sha256"]:
            raise BookError(f"The built file is missing or has changed: {path}")
        checks=["Archive, images and internal links"]
        if path.suffix==".epub":
            epub_structure(path)
            if epubcheck:
                check=subprocess.run([java,"-jar",epubcheck,path],capture_output=True,timeout=120)
                if check.returncode:
                    raise BookError(check.stdout.decode("utf-8","replace")+check.stderr.decode("utf-8","replace"))
                checks.append("EPUBCheck")
        else:
            fb2_structure(path,fb_schema)
            if fb_schema:
                checks.append("FictionBook XML schema")
        results.append({**output,"checks":checks})
        print(f'Validated {path.name} ({", ".join(checks)})',flush=True)
    write_json(job.work/"validation.json",{"ocr":build["ocr"],"outputs":results})
    return results
