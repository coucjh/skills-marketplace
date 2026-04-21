"""Confluence storage format (XHTML) to markdown converter.

Handles the core HTML subset plus Confluence-specific `ac:` and `ri:` elements
encountered in practice. Unknown macros are preserved as tagged blockquotes so
they remain visible downstream rather than silently vanishing.
"""
from __future__ import annotations

import html
import re

from bs4 import BeautifulSoup, NavigableString, Tag

_ADMONITION_PREFIX = {
    "info": "ℹ️",
    "note": "📝",
    "warning": "⚠️",
    "tip": "💡",
    "panel": "",
}

_MACROS_STRIPPED = {
    "toc",
    "children",
    "tasklist",
    "livesearch",
    "aura-inline-button",
    "aui-button",
}

_BLANK_RUN = re.compile(r"\n{3,}")
_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)


def _preprocess(xhtml: str) -> str:
    # lxml's HTML parser drops CDATA sections; escape their contents first so
    # the text survives to .get_text() downstream.
    return _CDATA.sub(lambda m: html.escape(m.group(1)), xhtml)


def xhtml_to_markdown(xhtml: str) -> str:
    if not xhtml:
        return ""
    soup = BeautifulSoup(f"<root>{_preprocess(xhtml)}</root>", "lxml")
    root = soup.find("root")
    if root is None:
        return ""
    rendered = "".join(_render(child) for child in root.children).strip()
    return _BLANK_RUN.sub("\n\n", rendered) + "\n"


def extract_internal_link_ids(xhtml: str) -> list[str]:
    if not xhtml:
        return []
    soup = BeautifulSoup(f"<root>{_preprocess(xhtml)}</root>", "lxml")
    ids: list[str] = []
    for tag in soup.find_all("ri:page"):
        content_id = tag.get("ri:content-id")
        if content_id:
            ids.append(content_id)
    return ids


def _render(node) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    name = node.name or ""

    if name == "ac:structured-macro":
        return _render_macro(node)
    if name == "ac:link":
        return _render_ac_link(node)
    if name == "ac:image":
        return _render_ac_image(node)
    if name == "ac:emoticon":
        return ""
    if name.startswith("ac:") or name.startswith("ri:"):
        return "".join(_render(child) for child in node.children)

    if name in {"p", "div"}:
        inner = "".join(_render(child) for child in node.children).strip()
        return f"\n\n{inner}\n\n" if inner else ""
    if name == "br":
        return "\n"
    if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        level = int(name[1])
        inner = "".join(_render(child) for child in node.children).strip()
        return f"\n\n{'#' * level} {inner}\n\n"
    if name in {"strong", "b"}:
        return f"**{''.join(_render(child) for child in node.children)}**"
    if name in {"em", "i"}:
        return f"*{''.join(_render(child) for child in node.children)}*"
    if name == "code":
        return f"`{''.join(_render(child) for child in node.children)}`"
    if name == "a":
        href = node.get("href", "")
        text = "".join(_render(child) for child in node.children).strip()
        return f"[{text}]({href})" if href else text
    if name == "ul":
        return _render_list(node, ordered=False)
    if name == "ol":
        return _render_list(node, ordered=True)
    if name == "li":
        return "".join(_render(child) for child in node.children)
    if name == "table":
        return _render_table(node)
    if name in {"thead", "tbody", "tr", "th", "td"}:
        return "".join(_render(child) for child in node.children)
    if name == "hr":
        return "\n\n---\n\n"
    if name == "blockquote":
        inner = "".join(_render(child) for child in node.children).strip()
        prefixed = "\n".join(f"> {line}" for line in inner.splitlines()) if inner else ""
        return f"\n\n{prefixed}\n\n" if prefixed else ""
    if name == "img":
        src = node.get("src", "")
        alt = node.get("alt", "")
        return f"![{alt}]({src})"
    if name == "pre":
        inner = "".join(_render(child) for child in node.children)
        return f"\n\n```\n{inner}\n```\n\n"

    return "".join(_render(child) for child in node.children)


def _render_macro(node: Tag) -> str:
    macro_name = node.get("ac:name", "")

    if macro_name in _MACROS_STRIPPED:
        return ""

    if macro_name == "code":
        language = _macro_param(node, "language") or ""
        body = node.find("ac:plain-text-body")
        code = body.get_text() if body else ""
        return f"\n\n```{language}\n{code}\n```\n\n"

    if macro_name in _ADMONITION_PREFIX:
        body = node.find("ac:rich-text-body")
        inner = "".join(_render(child) for child in body.children).strip() if body else ""
        prefix = _ADMONITION_PREFIX[macro_name]
        if not inner:
            return ""
        return f"\n\n> {prefix} {inner}\n\n" if prefix else f"\n\n> {inner}\n\n"

    if macro_name == "expand":
        title = _macro_param(node, "title")
        body = node.find("ac:rich-text-body")
        inner = "".join(_render(child) for child in body.children).strip() if body else ""
        if not inner and not title:
            return ""
        if title and inner:
            return f"\n\n**{title}**\n\n{inner}\n\n"
        if title:
            return f"\n\n**{title}**\n\n"
        return f"\n\n{inner}\n\n"

    if macro_name == "include":
        page_ref = node.find("ri:page")
        if page_ref is None:
            return ""
        title = page_ref.get("ri:content-title", "included page")
        content_id = page_ref.get("ri:content-id", "")
        return (
            f"\n\n[{title}](confluence://page/{content_id})\n\n"
            if content_id
            else f"\n\n[{title}]\n\n"
        )

    if macro_name == "status":
        value = _macro_param(node, "title") or _macro_param(node, "value") or ""
        return f" [STATUS: {value}]" if value else ""

    body = node.find("ac:rich-text-body") or node.find("ac:plain-text-body")
    inner = "".join(_render(child) for child in body.children).strip() if body else ""
    return f"\n\n> [macro: {macro_name}] {inner}\n\n"


def _macro_param(node: Tag, name: str) -> str | None:
    for param in node.find_all("ac:parameter"):
        if param.get("ac:name") == name:
            return param.get_text().strip()
    return None


def _render_ac_link(node: Tag) -> str:
    page_ref = node.find("ri:page")
    text_tag = node.find("ac:plain-text-link-body") or node.find("ac:link-body")
    text = text_tag.get_text().strip() if text_tag else ""

    if page_ref is not None:
        title = page_ref.get("ri:content-title", "")
        content_id = page_ref.get("ri:content-id", "")
        label = text or title or "link"
        return (
            f"[{label}](confluence://page/{content_id})"
            if content_id
            else f"[{label}]()"
        )

    url_ref = node.find("ri:url")
    if url_ref is not None:
        href = url_ref.get("ri:value", "")
        label = text or href
        return f"[{label}]({href})"

    return text


def _render_ac_image(node: Tag) -> str:
    attachment = node.find("ri:attachment")
    url_ref = node.find("ri:url")
    alt = node.get("ac:alt", "")
    if url_ref is not None:
        return f"![{alt}]({url_ref.get('ri:value', '')})"
    if attachment is not None:
        filename = attachment.get("ri:filename", "")
        return f"![{alt}](attachment:{filename})"
    return ""


def _render_list(node: Tag, *, ordered: bool) -> str:
    lines: list[str] = []
    items = [c for c in node.children if isinstance(c, Tag) and c.name == "li"]
    for idx, li in enumerate(items, start=1):
        prefix = f"{idx}. " if ordered else "- "
        inner = "".join(_render(child) for child in li.children).strip()
        if not inner:
            continue
        first, *rest = inner.splitlines()
        item = f"{prefix}{first}"
        for line in rest:
            item += f"\n  {line}"
        lines.append(item)
    return "\n\n" + "\n".join(lines) + "\n\n" if lines else ""


def _render_table(node: Tag) -> str:
    rows: list[list[str]] = []
    for tr in node.find_all("tr"):
        cells = [
            "".join(_render(child) for child in cell.children)
            .strip()
            .replace("\n", " ")
            .replace("|", "\\|")
            for cell in tr.find_all(["th", "td"])
        ]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    header = rows[0]
    out = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in rows[1:]:
        padded = (row + [""] * len(header))[: len(header)]
        out.append("| " + " | ".join(padded) + " |")
    return "\n\n" + "\n".join(out) + "\n\n"
