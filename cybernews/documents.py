"""A brief as a Word file and as a web page.

A Word file is a zip archive of XML files. A brief only needs headings, paragraphs, lists and links, so it is written
here directly and the app needs no other package for it.
"""

import io
import re
import zipfile
from dataclasses import dataclass
from html import escape
from typing import Literal

from .models import Brief, BriefPoint

BRIEF_NOTICE = "Briefs are written by AI and can be wrong. Check each point against its sources before you use it."
SECTION_TITLES = {
    "what_happened": "What happened",
    "patterns": "Patterns",
    "changes_over_time": "What changed over time",
    "reports_and_guidance": "What reports and guidance say",
    "source_disagreements": "Where sources disagree",
    "gaps": "Gaps in the collection",
    "learning_standards": "Related learning standards",
    "other_points": "Other details, not in the summary",
}
SUMMARY_TITLE = "Executive summary"


@dataclass(frozen=True)
class Run:
    text: str
    link: str | None = None  # a web address, or #name for a place in the same document
    warning: bool = False


@dataclass(frozen=True)
class Block:
    kind: Literal["title", "heading", "text", "note", "point", "source"]
    runs: list[Run]
    name: str | None = None  # so that a link can lead here


def file_name(brief: Brief) -> str:
    """Starts like the name of the brief's own file, so that they are listed together."""
    title = " ".join(re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', " ", brief.title).split())
    if len(title) > 80:
        title = title[:80].rsplit(" ", 1)[0]
    return " ".join(x for x in (brief.id, title.strip(" ."), f"v{brief.version}") if x)


def _blocks(brief: Brief) -> list[Block]:
    details = f"{brief.created_at.astimezone().date()}, version {brief.version}"
    blocks = [Block("title", [Run(brief.title)]), Block("note", [Run(details)])]
    if brief.question and brief.question != brief.title:
        blocks.append(Block("note", [Run(f"Question: {brief.question}")]))
    blocks.append(Block("note", [Run(BRIEF_NOTICE)]))
    known = {s.number for s in brief.sources}
    if brief.executive_summary:
        sentences = [run for s in brief.executive_summary for run in (*_point(s, known), Run(" "))]
        blocks += [Block("heading", [Run(SUMMARY_TITLE)]), Block("text", sentences[:-1])]
    for section, title in SECTION_TITLES.items():
        if points := brief.sections.get(section):
            blocks.append(Block("heading", [Run(title)]))
            blocks += [Block("point", _point(p, known)) for p in points]
    blocks.append(Block("heading", [Run("Sources")]))
    for s in brief.sources:
        url = s.url if s.url and re.fullmatch(r"https?://[^\s<>\"]+", s.url, re.IGNORECASE) else None
        about = f"{s.number}. {s.publisher or 'Unknown publisher'}, {s.published_on or 'date unknown'}. "
        blocks.append(Block("source", [Run(about), Run(s.title, url)], f"source-{s.number}"))
    models = f"Drafts by {', '.join(brief.draft_models)}" + (
        "" if brief.primary_only else f"; combined by {brief.primary_model}"
    )
    return [*blocks, Block("note", [Run(models)])]


def _point(point: BriefPoint, known: set[int]) -> list[Run]:
    cites = [Run(f"[{n}]", f"#source-{n}") for n in point.cites if n in known]
    flags = [Run(f" (Check: {p})", warning=True) for p in point.problems]
    return [Run(point.text + (" " if cites else "")), *cites, *flags]


# Web page

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title>
<style>
body {{ font: 17px/1.6 Georgia, serif; color: #222; background: #fff; max-width: 44rem; margin: 3rem auto; padding: 0 1.25rem; }}
h1, h2 {{ font-family: system-ui, sans-serif; line-height: 1.25; }}
h1 {{ font-size: 2rem; margin-bottom: .5rem; }}
h2 {{ font-size: 1.25rem; margin-top: 2.25rem; }}
.note {{ font: .85rem/1.5 system-ui, sans-serif; color: #595959; margin: .25rem 0; }}
.source {{ padding-left: 1.75rem; text-indent: -1.75rem; margin: .5rem 0; overflow-wrap: anywhere; }}
.source:target {{ background: #fff3c4; }}
.warning {{ color: #a33c00; }}
li {{ margin: .5rem 0; }}
a {{ color: #0b57a4; }}
@media print {{ body {{ margin: 0; max-width: none; font-size: 11pt; }} }}
</style>
</head>
<body>
{body}
</body>
</html>
"""
TAGS = {"title": "h1", "heading": "h2", "text": "p", "note": "p", "point": "li", "source": "p"}


def as_html(brief: Brief) -> bytes:
    lines, in_list = [], False
    for block in _blocks(brief):
        if in_list != (block.kind == "point"):
            lines.append("</ul>" if in_list else "<ul>")
            in_list = not in_list
        tag = TAGS[block.kind]
        details = f' class="{block.kind}"' if block.kind in ("note", "source") else ""
        details += f' id="{block.name}"' if block.name else ""
        lines.append(f"<{tag}{details}>{''.join(map(_html_run, block.runs))}</{tag}>")
    return PAGE.format(title=escape(_clean(brief.title)), body="\n".join(lines)).encode("utf-8")


def _html_run(run: Run) -> str:
    text = escape(_clean(run.text))
    if run.link:
        return f'<a href="{escape(run.link)}">{text}</a>'
    return f'<span class="warning">{text}</span>' if run.warning else text


# Word file

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
WORD_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml"
STYLES = {
    "title": "Title", "heading": "Heading1", "text": "Normal", "note": "Note", "point": "ListBullet", "source": "Source",
}  # fmt: skip
CONTENT_TYPES = f"""{XML}<Types xmlns="{PACKAGE}/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="{WORD_TYPE}.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="{WORD_TYPE}.styles+xml"/>
<Override PartName="/word/numbering.xml" ContentType="{WORD_TYPE}.numbering+xml"/>
<Override PartName="/word/settings.xml" ContentType="{WORD_TYPE}.settings+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""
PACKAGE_LINKS = f"""{XML}<Relationships xmlns="{PACKAGE}/relationships">
<Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/>
<Relationship Id="rId2" Type="{PACKAGE}/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""


def _style(id: str, name: str, paragraph: str, run: str, after: str = "Normal", kind: str = "paragraph") -> str:
    default = ' w:default="1"' if id == "Normal" else ""
    based = "" if id == "Normal" or kind == "character" else f'<w:basedOn w:val="Normal"/><w:next w:val="{after}"/>'
    paragraph = f"<w:pPr>{paragraph}</w:pPr>" if paragraph else ""
    return (
        f'<w:style w:type="{kind}"{default} w:styleId="{id}"><w:name w:val="{name}"/>{based}<w:qFormat/>'
        f"{paragraph}<w:rPr>{run}</w:rPr></w:style>"
    )


WORD_STYLES = f"""{XML}<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr>
<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/><w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="en-US"/>
</w:rPr></w:rPrDefault></w:docDefaults>
{_style("Normal", "Normal", '<w:spacing w:after="140" w:line="276" w:lineRule="auto"/>', "")}
{_style("Title", "Title", '<w:spacing w:after="80" w:line="240" w:lineRule="auto"/>', '<w:b/><w:sz w:val="40"/>')}
{_style("Heading1", "heading 1", '<w:keepNext/><w:spacing w:before="320" w:after="100"/><w:outlineLvl w:val="0"/>', '<w:b/><w:color w:val="1F3864"/><w:sz w:val="28"/>')}
{_style("Note", "Note", '<w:spacing w:after="60"/>', '<w:color w:val="595959"/><w:sz w:val="19"/>', "Note")}
{_style("ListBullet", "List Bullet", '<w:numPr><w:numId w:val="1"/></w:numPr><w:spacing w:after="100"/>', "", "ListBullet")}
{_style("Source", "Source", '<w:spacing w:after="80"/><w:ind w:left="400" w:hanging="400"/>', "", "Source")}
{_style("Hyperlink", "Hyperlink", "", '<w:color w:val="0B57A4"/><w:u w:val="single"/>', kind="character")}
</w:styles>"""
WORD_BULLETS = f"""{XML}<w:numbering xmlns:w="{W}"><w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>
<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="&#8226;"/><w:lvlJc w:val="left"/>
<w:pPr><w:ind w:left="400" w:hanging="260"/></w:pPr></w:lvl></w:abstractNum>
<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>"""


WORD_SETTINGS = f"""{XML}<w:settings xmlns:w="{W}"><w:compat>
<w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/>
</w:compat></w:settings>"""


def as_word(brief: Brief) -> bytes:
    addresses: list[str] = []
    paragraphs = []
    for number, block in enumerate(_blocks(brief)):
        content = "".join(_word_run(run, addresses) for run in block.runs)
        if block.name:
            start = f'<w:bookmarkStart w:id="{number}" w:name="{block.name}"/>'
            content = f'{start}{content}<w:bookmarkEnd w:id="{number}"/>'
        paragraphs.append(f'<w:p><w:pPr><w:pStyle w:val="{STYLES[block.kind]}"/></w:pPr>{content}</w:p>')
    page = '<w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
    document = (
        f'{XML}<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>{"".join(paragraphs)}'
        f"<w:sectPr>{page}</w:sectPr></w:body></w:document>"
    )
    links = "".join(
        f'<Relationship Id="link{n}" Type="{R}/hyperlink" Target="{escape(a)}" TargetMode="External"/>'
        for n, a in enumerate(addresses)
    )
    made = f"{brief.created_at:%Y-%m-%dT%H:%M:%SZ}"
    parts = {
        "[Content_Types].xml": CONTENT_TYPES,
        "_rels/.rels": PACKAGE_LINKS,
        "docProps/core.xml": f'{XML}<cp:coreProperties xmlns:cp="{PACKAGE}/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:title>{escape(_clean(brief.title))}</dc:title>"
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{made}</dcterms:created></cp:coreProperties>',
        "word/document.xml": document,
        "word/styles.xml": WORD_STYLES,
        "word/numbering.xml": WORD_BULLETS,
        "word/settings.xml": WORD_SETTINGS,
        "word/_rels/document.xml.rels": f'{XML}<Relationships xmlns="{PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{R}/styles" Target="styles.xml"/>'
        f'<Relationship Id="rId2" Type="{R}/numbering" Target="numbering.xml"/>'
        f'<Relationship Id="rId3" Type="{R}/settings" Target="settings.xml"/>{links}</Relationships>',
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as file:
        for name, text in parts.items():
            file.writestr(name, text)
    return output.getvalue()


def _word_run(run: Run, addresses: list[str]) -> str:
    style = '<w:rPr><w:rStyle w:val="Hyperlink"/></w:rPr>' if run.link else ""
    if run.warning:
        style = '<w:rPr><w:color w:val="A33C00"/></w:rPr>'
    text = f'<w:r>{style}<w:t xml:space="preserve">{escape(_clean(run.text))}</w:t></w:r>'
    if not run.link:
        return text
    if run.link.startswith("#"):
        return f'<w:hyperlink w:anchor="{run.link[1:]}" w:history="1">{text}</w:hyperlink>'
    addresses.append(run.link)
    return f'<w:hyperlink r:id="link{len(addresses) - 1}" w:history="1">{text}</w:hyperlink>'


def _clean(text: str) -> str:
    """Without characters that XML does not allow, which would make Word refuse the file."""
    return re.sub(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text)
