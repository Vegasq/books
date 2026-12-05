"""Package selected OCR lines and the original illustrations as ebooks."""

from base64 import b64encode
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
import re
from statistics import median
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree as X
from PIL import Image

from .common import BookError, atomic_file, digest, read_json, write_json
from .figures import add_missing_lines, illustrations_for, in_box, recover_text
from .ocr import recognized
from .proofing import applied_edits, apply
from .scans import crop


H = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
FB = "http://www.gribuser.ru/xml/fictionbook/2.0"
LINK = "http://www.w3.org/1999/xlink"
XML = "http://www.w3.org/XML/1998/namespace"

CONTAINER = b"""<?xml version="1.0" encoding="UTF-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
 <rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
STYLE = """
body { font-family: Georgia, 'Noto Serif', serif; line-height: 1.5; margin: 6% 7%; }
h1 { font-size: 1.55em; line-height: 1.25; text-align: center; margin: 0 0 1.5em; }
p { text-indent: 1.1em; margin: 0 0 .35em; orphans: 2; widows: 2; hyphens: auto; }
figure { margin: 1.35em 0; text-align: center; break-inside: avoid; }
.verse { text-indent: 0; padding-left: 1em; }
img { max-width: 100%; height: auto; }
body.cover { margin: 0; text-align: center; }
body.cover img { max-height: 99vh; vertical-align: middle; }
.ocr-note { font-size: .9em; font-style: italic; }
"""
FIXED_STYLE = """
html, body { margin: 0; padding: 0; overflow: hidden; }
.scan { display: block; position: absolute; inset: 0; width: 100%; height: 100%; }
.ocr { position: absolute; inset: 0; opacity: .001; }
.ocr span { position: absolute; white-space: nowrap; font-family: serif; color: black; }
"""
WORD = r"[^\W\d_]+"
HYPHEN = ("по", "будь", "німецько", "українсько", "польсько", "північно", "південно",
          "військово", "державно", "національно", "російсько", "большевицько")


def elem(parent, ns, tag, value=None, **attrs):
    node=X.SubElement(parent,f"{{{ns}}}{tag}",attrib={k:str(v) for k,v in attrs.items()})
    node.text=value
    return node


def xml(root):
    return X.tostring(root, encoding="UTF-8", xml_declaration=True)


def html(title, lang, css=None, size=None):
    root=X.Element(f"{{{H}}}html",nsmap={None:H,"epub":EPUB},
                   attrib={"lang":lang,f"{{{XML}}}lang":lang})
    head=elem(root,H,"head")
    elem(head,H,"title",title)
    elem(head,H,"meta",charset="utf-8")
    if css:
        elem(head,H,"link",rel="stylesheet",href=css)
    if size:
        width,height=size
        elem(head,H,"meta",name="viewport",content=f"width={width},height={height}")
    return root,elem(root,H,"body")


def jpeg(image, quality, size):
    im=image.convert("RGB")
    im.thumbnail((size,size),Image.Resampling.LANCZOS)
    data=BytesIO()
    im.save(data,format="JPEG",quality=quality,optimize=True)
    return data.getvalue(),im.size


def join(a, b, words, lang):
    left=re.search(rf"({WORD})[-\u00ad]$",a)
    right=re.match(rf"({WORD})",b)
    if left and right and right[0][0].islower():
        l,r=left[1].casefold(),right[1].casefold()
        keep=words[l+"-"+r]>words[l+r] or (lang=="uk" and l in HYPHEN and not words[l+r])
        if keep and a[-1]!="-":
            return a[:-1]+"-"+b,len(a)
        previous=a if keep else a[:-1]
        return previous+b,len(previous)
    return a+" "+b,len(a)+1


def paragraphs(lines, words, lang):
    groups=[]
    before=None
    for line in lines:
        text=line["text"]
        if not text:
            continue
        if before is None or (before["paragraph"]!=line["paragraph"] and
                              not (before["text"].endswith("-") and text[0].islower())):
            groups.append((line["box"][1],text))
        else:
            top,previous=groups[-1]
            groups[-1]=(top,join(previous,text,words,lang)[0])
        before=line
    return groups


def text_blocks(lines, words, language, verse):
    if not verse:
        return [{"text": value, "marks": []} for _, value in paragraphs(lines, words, language)]
    lines = [line for line in lines if line["text"].strip()]
    if not lines:
        return []
    height = median(line["box"][3] - line["box"][1] for line in lines)
    tops = [line["box"][1] for line in lines]
    advances = [after - before for before, after in zip(tops, tops[1:])
                if 0 < after - before <= 2.4 * height]
    # Text recognition can assign each verse line to its own paragraph.
    stanza_gap = max(1.9 * height, 1.5 * median(advances or [height]))
    groups = []
    previous_top = None
    for line, top in zip(lines, tops):
        if previous_top is None or not 0 < top - previous_top <= stanza_gap:
            groups.append({"verse": [], "marks": []})
        groups[-1]["verse"].append(line["text"])
        previous_top = top
    return groups


def figure_reading_order(lines):
    # Keep the OCR engine's column order when long side-by-side text lines are present.
    substantial = [line["box"] for line in lines if line["box"][2]-line["box"][0] >= .17]
    for i, (left, top, right, bottom) in enumerate(substantial):
        for x, y, x2, y2 in substantial[i+1:]:
            if min(bottom, y2) > max(top, y) and max(left, x)-min(right, x2) >= .025:
                return lines
    return sorted(lines, key=lambda line: (line["box"][1], line["box"][0]))


def marker(p):
    return f"page-{int(p):04}"


def section_path(n):
    return f"chapter-{n:04}.xhtml"


def leaf_path(n):
    return f"scan-{n:04}.xhtml"


def page_mark(parent, job, n):
    elem(parent,H,"span",id=marker(n),role="doc-pagebreak",
         **{f"{{{EPUB}}}type":"pagebreak","aria-label":job.page_label(n)})


def prepare_book(job, scans, folder, lines, illustrations, figure_ocr):
    page_count=len(scans["pages"])
    cover=int(job.layout.get("cover",1))
    omit=job.page_set("omit")
    plates=job.page_set("plates")
    documents=job.page_set("documents")
    verse_pages=job.page_set("verse")
    illustrations={int(k):v for k,v in illustrations.items()}
    section_titles={int(k):str(v) for k,v in job.layout.get("sections",{}).items()}
    listed={cover}|omit|plates|documents|illustrations.keys()|section_titles.keys()
    if any(not 1<=n<=page_count for n in listed):
        raise BookError(f"Layout references must use logical page numbers from 1 to {page_count}.")
    if (omit&plates or omit&documents or plates&documents or
            set(section_titles)&(omit|{cover}) or set(illustrations)&(omit|plates|{cover})):
        raise BookError("Check the book layout for overlapping roles on a logical page.")
    quality=int(job.layout.get("jpeg_quality",85))
    max_image=int(job.layout.get("image_pixels",1900))
    assets={}
    page_lookup={page["page"]:page for page in scans["pages"]}

    def add_asset(name,page,region=None,rotation=0):
        info=page_lookup[page]
        with Image.open(folder/info["file"]) as original:
            current=crop(original,region) if region is not None else original
            if rotation:
                if rotation % 90:
                    raise BookError("Illustration rotation must be a multiple of 90 degrees.")
                current=current.rotate(rotation,expand=True)
            assets[name]=jpeg(current,quality,max_image)[0]
        return name

    add_asset("cover.jpg",cover)
    words=Counter(w.casefold() for content in lines.values() for line in content
                  for w in re.findall(rf"{WORD}(?:-{WORD})?",line["text"]))
    sections=[]
    destinations={}
    for n in range(1,page_count+1):
        if n==cover or n in omit:
            continue
        if not sections or n in section_titles:
            sections.append({"title":section_titles.get(n,job.settings["title"]),
                             "start":n,"blocks":[]})
        section=sections[-1]
        blocks=section["blocks"]
        destinations[n]=section["start"]
        page_lines=lines[n]
        folios=job.layout.get("labels",{})
        if str(n) in folios:
            label=job.page_label(n)
            page_lines=[line for line in page_lines if not (
                line["text"]==label and (line["box"][1]<.18 or line["box"][3]>.88))]
        regions=sorted(illustrations.get(n, []), key=lambda region: region["box"][1])
        total=sum(len(line["text"]) for line in page_lines)
        use_fallback=not regions and job.layout.get("auto_images",True) and total<65
        full_image=n in plates or n in documents or use_fallback
        page_blocks=[]
        default_alt=f'{job.settings["title"]} · {job.page_label(n)}'
        if full_image:
            image=add_asset(f"plate-{n:04}.jpg",n)
            caption=job.layout.get("captions",{}).get(str(n))
            page_blocks.append({"image":image,"marks":[],"caption":caption,"alt":caption or default_alt})
        extras = figure_ocr.get(str(n), {})
        captions = [region.get("caption") or extras.get("captions", {}).get(str(i))
                    for i, region in enumerate(regions)]
        excluded = [region["box"] for region in regions]
        excluded.extend(region["caption_box"] for region, caption in zip(regions, captions)
                        if caption and region.get("caption_box"))
        if excluded:
            page_lines = [line for line in page_lines if not any(in_box(line, box) for box in excluded)]
            supplements = [line for line in extras.get("lines", [])
                           if not any(in_box(line, box) for box in excluded)]
            page_lines = add_missing_lines(page_lines, supplements)
        if full_image and n not in documents:
            page_lines = []
        for j,region in enumerate(regions):
            top = region["box"][1]
            before = [line for line in page_lines if line["box"][1] < top]
            page_lines = [line for line in page_lines if line["box"][1] >= top]
            page_blocks.extend(text_blocks(figure_reading_order(before), words, job.language, n in verse_pages))
            image=add_asset(f"figure-{n:04}-{j+1}.jpg",n,region["box"],int(region.get("rotate",0)))
            caption=captions[j]
            page_blocks.append({"image":image,"marks":[],"caption":caption,"alt":caption or default_alt})
        if regions:
            page_lines = figure_reading_order(page_lines)
        page_blocks.extend(text_blocks(page_lines, words, job.language, n in verse_pages))
        marked=False
        if page_blocks and "text" in page_blocks[0] and blocks and "text" in blocks[-1]:
            last=blocks[-1]["text"]
            leading=page_blocks[0]["text"]
            if (last.endswith("-") or (len(last)>50 and leading[0].islower()
                                       and not re.search(r'[.!?…][»”)]?$',last))):
                blocks[-1]["text"],offset=join(last,leading,words,job.language)
                blocks[-1]["marks"].append((offset,n))
                page_blocks.pop(0)
                marked=True
        if not marked:
            if not page_blocks:
                page_blocks.append({"marks":[]})
            page_blocks[0]["marks"].append((0,n))
        blocks.extend(page_blocks)
    if not sections:
        raise BookError("The reflowable book needs at least one content page besides the cover.")
    return sections,assets,destinations,cover


def cover_page(job):
    root,body=html(job.settings["title"],job.language,"book.css")
    body.set("class","cover")
    elem(body,H,"img",src="img/cover.jpg",alt=job.settings["title"])
    return xml(root)


def digitization_note(settings, language):
    if not settings.get("guide_url"):
        return None
    links = [settings["guide_url"]]
    if settings.get("guide_repository"):
        links.append(settings["guide_repository"])
    for url in links:
        address = urlsplit(url)
        if address.scheme != "https" or not address.hostname or address.username is not None:
            raise BookError("Guide links must be HTTPS URLs without credentials.")
    if language == "uk":
        title = "Про цифрове видання"
        text = ("Текст цього видання розпізнано зі сканів. Ілюстрації відтворено з оригінальних сторінок. "
                "Посібник описує, як підготувати скани, розпізнати текст і перевірити EPUB та FB2.")
    else:
        title = "About this digital edition"
        text = ("This edition was prepared from scans using optical character recognition. "
                "The guide shows how to prepare scans, recognize text, and validate EPUB and FB2 editions.")
    return title, text, links


def digitization_page(note, language, size=None):
    title, text, links = note
    root,body=html(title,language,"book.css" if size is None else None,size)
    if size:
        width,height=size
        body.set("style",f"width:{width}px;height:{height}px;margin:0;box-sizing:border-box;"
                          f"padding:9%;font: {width/30:.1f}px/1.5 Georgia,serif;overflow-wrap:anywhere")
    node=elem(body,H,"section",**{f"{{{EPUB}}}type":"colophon"})
    elem(node,H,"h1",title)
    elem(node,H,"p",text)
    for url in links:
        elem(elem(node,H,"p"),H,"a",url,href=url)
    return xml(root)


def fb2_digitization_section(body, note):
    title, text, links = note
    section=elem(body,FB,"section",id="digitization")
    elem(elem(section,FB,"title"),FB,"p",title)
    elem(section,FB,"p",text)
    for url in links:
        elem(elem(section,FB,"p"),FB,"a",url,**{f"{{{LINK}}}href":url})
    return section


def chapter(job, section):
    root,body=html(section["title"],job.language,"book.css")
    node=elem(body,H,"section")
    elem(node,H,"h1",section["title"])
    for b in section["blocks"]:
        marks=b["marks"]
        if "text" in b:
            p=elem(node,H,"p")
            value=b["text"]
            tail=p
            offset=0
            for pos,n in marks:
                if tail is p:
                    p.text=value[offset:pos]
                else:
                    tail.tail=value[offset:pos]
                page_mark(p,job,n)
                tail=p[-1]
                offset=pos
            if tail is p:
                p.text=value
            else:
                tail.tail=value[offset:]
        else:
            for _,n in marks:
                page_mark(node,job,n)
            if "verse" in b:
                p=elem(node,H,"p",b["verse"][0],**{"class":"verse"})
                for line in b["verse"][1:]:
                    elem(p,H,"br").tail=line
            elif "image" in b:
                f=elem(node,H,"figure")
                elem(f,H,"img",src=f'img/{b["image"]}',alt=b["alt"])
                if b["caption"]:
                    elem(f,H,"figcaption",b["caption"])
    return xml(root)


def nav(job, sections, destinations, cover, fixed, note):
    root,body=html(job.settings.get("toc_label","Зміст" if job.language=="uk" else "Contents"),job.language)
    toc=elem(body,H,"nav",**{f"{{{EPUB}}}type":"toc"})
    elem(toc,H,"h1",root.find(f".//{{{H}}}title").text)
    ol=elem(toc,H,"ol")
    cover_title="Обкладинка" if job.language=="uk" else "Cover"
    items=[(leaf_path(cover) if fixed else "cover.xhtml",cover_title)]
    items.extend(((leaf_path(s["start"]) if fixed else section_path(s["start"])),s["title"]) for s in sections
                 if not fixed or s["start"]!=cover)
    if fixed:
        items.sort(key=lambda item:item[0])
    if note:
        index=next(i for i, item in enumerate(items) if item[1]==cover_title)
        items.insert(index+1,("digitization.xhtml",note[0]))
    for path,title in items:
        elem(elem(ol,H,"li"),H,"a",title,href=path)
    pnav=elem(body,H,"nav",hidden="hidden",**{f"{{{EPUB}}}type":"page-list"})
    page_label="Сторінки" if job.language=="uk" else "Pages"
    elem(pnav,H,"h2",page_label)
    ol=elem(pnav,H,"ol")
    for page,start in destinations.items():
        link=leaf_path(page) if fixed else section_path(start)+"#"+marker(page)
        elem(elem(ol,H,"li"),H,"a",job.page_label(page),href=link)
    return xml(root)


def identifier(job, scans, edition):
    seed=next(iter(scans["source_hashes"].values()))+":"+job.settings["title"]+":"+edition
    return str(uuid5(NAMESPACE_URL,"urn:book-preservation:"+seed))


def opf(job, scans, fixed, manifest, spine):
    root=X.Element(f"{{{OPF}}}package",nsmap={None:OPF,"dc":DC},
                   attrib={"version":"3.0","unique-identifier":"book-id",f"{{{XML}}}lang":job.language})
    md=elem(root,OPF,"metadata")
    elem(md,DC,"identifier","urn:uuid:"+identifier(job,scans,"scan" if fixed else "reflow"),id="book-id")
    elem(md,DC,"title",job.settings["title"]+(" (факсиміле)" if fixed and job.language=="uk" else
                                             (" (facsimile)" if fixed else "")))
    elem(md,DC,"language",job.language)
    for key,tag in (("author","creator"),("publisher","publisher"),("year","date"),("subtitle","description")):
        if job.settings.get(key):
            elem(md,DC,tag,str(job.settings[key]))
    timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    elem(md,OPF,"meta",timestamp,property="dcterms:modified")
    if fixed:
        elem(md,OPF,"meta","pre-paginated",property="rendition:layout")
        elem(md,OPF,"meta","none",property="rendition:spread")
    m=elem(root,OPF,"manifest")
    for name,url,media,props in manifest:
        attrs={"properties":props} if props else {}
        elem(m,OPF,"item",id=name,href=url,**{"media-type":media},**attrs)
    s=elem(root,OPF,"spine")
    for item in spine:
        elem(s,OPF,"itemref",idref=item)
    return xml(root)


def scan_leaf(job, n, size, lines):
    label=job.page_label(n)
    root,body=html(label,job.language,"scan.css",size)
    width,height=size
    body.set("style",f"width:{width}px;height:{height}px")
    elem(body,H,"img",src=f"img/scan-{n:04}.jpg",alt=label,**{"class":"scan"})
    layer=elem(body,H,"div",**{"class":"ocr"})
    for line in lines:
        l,t,_,b=line["box"]
        elem(layer,H,"span",line["text"]+" ",style=f"left:{width*l:.1f}px;top:{height*t:.1f}px;"
                                                   f"font-size:{max(6,(b-t)*height*.9):.1f}px")
    return xml(root)


def epub(job, scans, path, sections, assets, destinations, cover, fixed, scan_folder, lines):
    manifest=[]
    spine=[]
    note=digitization_note(job.settings,job.language)
    with atomic_file(path) as stage, ZipFile(stage,"w",ZIP_DEFLATED,compresslevel=6) as z:
        z.writestr("mimetype","application/epub+zip",compress_type=ZIP_STORED)
        z.writestr("META-INF/container.xml",CONTAINER)
        def add(item,url,media,data,props="",linear=False):
            z.writestr("EPUB/"+url,data,compress_type=ZIP_STORED if media=="image/jpeg" else ZIP_DEFLATED)
            manifest.append((item,url,media,props))
            if linear:
                spine.append(item)
        html_type="application/xhtml+xml"
        if fixed:
            destinations={p["page"]:p["page"] for p in scans["pages"]}
        add("nav","nav.xhtml",html_type,nav(job,sections,destinations,cover,fixed,note),"nav")
        if fixed:
            add("css","scan.css","text/css",FIXED_STYLE)
            dpi_limit=int(job.layout.get("facsimile_pixels",2400))
            quality=int(job.layout.get("jpeg_quality",85))
            for page in scans["pages"]:
                n=page["page"]
                with Image.open(scan_folder/page["file"]) as im:
                    data,size=jpeg(im,quality,dpi_limit)
                add(f"img-{n:04}",f"img/scan-{n:04}.jpg","image/jpeg",data,"cover-image" if n==cover else "")
                add(f"leaf-{n:04}",leaf_path(n),html_type,scan_leaf(job,n,size,lines[n]),linear=True)
                if note and n==cover:
                    add("digitization","digitization.xhtml",html_type,
                        digitization_page(note,job.language,size),linear=True)
        else:
            add("css","book.css","text/css",STYLE)
            for name,data in assets.items():
                add("image-"+name[:-4],"img/"+name,"image/jpeg",data,"cover-image" if name=="cover.jpg" else "")
            add("cover","cover.xhtml",html_type,cover_page(job),linear=True)
            if note:
                add("digitization","digitization.xhtml",html_type,
                    digitization_page(note,job.language),linear=True)
            for s in sections:
                add(f'chapter-{s["start"]:04}',section_path(s["start"]),html_type,chapter(job,s),linear=True)
        z.writestr("EPUB/book.opf",opf(job,scans,fixed,manifest,spine))


def fb2(job, scans, path, sections, assets, has_edits):
    root=X.Element(f"{{{FB}}}FictionBook",nsmap={None:FB,"l":LINK})
    desc=elem(root,FB,"description")
    ti=elem(desc,FB,"title-info")
    elem(ti,FB,"genre",job.settings.get("genre","unrecognised"))
    elem(elem(ti,FB,"author"),FB,"nickname",job.settings.get("author","Невідомий" if job.language=="uk" else "Unknown"))
    elem(ti,FB,"book-title",job.settings["title"])
    if job.settings.get("year"):
        elem(ti,FB,"date",str(job.settings["year"]))
    elem(elem(ti,FB,"coverpage"),FB,"image",**{f"{{{LINK}}}href":"#cover.jpg"})
    elem(ti,FB,"lang",job.language)
    di=elem(desc,FB,"document-info")
    elem(elem(di,FB,"author"),FB,"nickname","Digital edition")
    elem(di,FB,"program-used","Local book preservation workflow")
    elem(di,FB,"date",datetime.now(timezone.utc).date().isoformat())
    if job.settings.get("source_url"):
        elem(di,FB,"src-url",job.settings["source_url"])
    elem(di,FB,"id",identifier(job,scans,"fb2"))
    elem(di,FB,"version","1.1" if has_edits else "1.0")
    if job.settings.get("year") or job.settings.get("publisher"):
        pi=elem(desc,FB,"publish-info")
        if job.settings.get("publisher"):
            elem(pi,FB,"publisher",job.settings["publisher"])
        if job.settings.get("year"):
            elem(pi,FB,"year",str(job.settings["year"]))
    body=elem(root,FB,"body")
    note=digitization_note(job.settings,job.language)
    if note:
        fb2_digitization_section(body,note)
    for index,section in enumerate(sections):
        sec=elem(body,FB,"section",id=f'sec-{section["start"]:04}')
        elem(elem(sec,FB,"title"),FB,"p",section["title"])
        if index==0 and job.settings.get("subtitle"):
            elem(sec,FB,"subtitle",job.settings["subtitle"])
        if not section["blocks"] or "text" not in section["blocks"][0]:
            elem(sec,FB,"empty-line")
        for b in section["blocks"]:
            ids={"id":marker(b["marks"][0][1])} if b["marks"] else {}
            if "text" in b:
                elem(sec,FB,"p",b["text"],**ids)
            elif "verse" in b:
                stanza=elem(elem(sec,FB,"poem",**ids),FB,"stanza")
                for line in b["verse"]:
                    elem(stanza,FB,"v",line)
            elif "image" in b:
                elem(sec,FB,"image",alt=b["alt"],**{f"{{{LINK}}}href":"#"+b["image"]},**ids)
                if b["caption"]:
                    elem(sec,FB,"subtitle",b["caption"])
    for name,data in assets.items():
        elem(root,FB,"binary",b64encode(data).decode("ascii"),id=name,**{"content-type":"image/jpeg"})
    with atomic_file(path) as stage:
        stage.write_bytes(xml(root))


def build(job):
    scans,scan_folder,ocr,ocr_folder=recognized(job)
    edits=applied_edits(job,ocr["key"])
    readings={}
    for page in scans["pages"]:
        n=page["page"]
        item=read_json(ocr_folder/f"{n:04}.json")
        readings[n]=apply(item,edits)["lines"]
    illustrations=illustrations_for(job,scans,scan_folder,ocr,ocr_folder)
    figure_ocr=recover_text(job,scans,scan_folder,ocr["key"],illustrations)
    sections,assets,destinations,cover=prepare_book(job,scans,scan_folder,readings,illustrations,figure_ocr)
    stem=job.settings.get("slug",job.folder.name)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}",stem):
        raise BookError("slug must use ASCII letters, digits, periods, dashes or underscores.")
    output=job.output
    main=output/f"{stem}.epub"
    fiction=output/f"{stem}.fb2"
    epub(job,scans,main,sections,assets,destinations,cover,False,scan_folder,readings)
    fb2(job,scans,fiction,sections,assets,bool(edits))
    paths=[main,fiction]
    if job.layout.get("facsimile"):
        fixed=output/f"{stem}-facsimile.epub"
        epub(job,scans,fixed,sections,assets,destinations,cover,True,scan_folder,readings)
        paths.append(fixed)
    result={"ocr":ocr["key"],"pages":len(scans["pages"]),"edits":len(edits),
            "outputs":[{"file":p.name,"sha256":digest(p),"bytes":p.stat().st_size} for p in paths]}
    write_json(job.work/"build.json",result)
    for p in paths:
        print(f"Built {p} ({p.stat().st_size:,} bytes)",flush=True)
    return result
