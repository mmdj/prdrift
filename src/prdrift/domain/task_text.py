"""Task text: Atlassian Document Format (ADF) to Markdown, and the "Done when" section of it.

Jira Cloud sends a card's description as ADF, a JSON tree of nodes: a "doc" holds blocks
(paragraph, heading, lists, code block), and blocks hold inline "text" nodes with marks (bold,
code, link). Pure functions, no I/O. A node this module does not know becomes its plain text:
the description is written by people, and one new kind of node must not stop a check.
"""

from collections.abc import Mapping
from typing import Any

from prdrift.domain.snapshot import get_markdown_heading_level

# The heading whose section becomes the document text, compared without case, "*" and a final ":".
DONE_WHEN_HEADING = "done when"
CODE_FENCE = "```"
# Inline nodes sit inside a line of text; every other child of an unknown node starts a new line.
INLINE_NODE_TYPES = {"text", "hardBreak", "mention", "emoji", "inlineCard", "date", "status"}
# Text marks in the order they are applied, innermost first: a link around bold code reads
# [**`name`**](url).
MARK_WRAPPERS = {
    "code": ("`", "`"),
    "em": ("*", "*"),
    "strike": ("~~", "~~"),
    "strong": ("**", "**"),
}


def get_children(node: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return the child nodes of an ADF node; anything that is not a node is skipped."""
    content = node.get("content")
    if not isinstance(content, list):
        return []
    return [child for child in content if isinstance(child, Mapping)]


def get_attributes(node: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the "attrs" of an ADF node, or an empty mapping when it has none."""
    attributes = node.get("attrs")
    if isinstance(attributes, Mapping):
        return attributes
    return {}


def get_node_text(node: Mapping[str, Any]) -> str:
    """Return the "text" of a text node, or an empty string when it is missing or not text."""
    text = node.get("text")
    if isinstance(text, str):
        return text
    return ""


def collect_plain_text(node: Mapping[str, Any]) -> str:
    """Return the text inside any node, without formatting; block children go on new lines."""
    if node.get("type") == "text":
        return get_node_text(node)
    children = get_children(node)
    if not children:
        # A mention or an emoji keeps its text in attrs, a link card keeps its address there.
        attributes = get_attributes(node)
        for attribute_name in ("text", "url"):
            value = attributes.get(attribute_name)
            if isinstance(value, str):
                return value
        return ""
    plain_text = ""
    for child in children:
        piece = collect_plain_text(child)
        if plain_text and piece and child.get("type") not in INLINE_NODE_TYPES:
            plain_text += "\n"
        plain_text += piece
    return plain_text


def render_text_node(node: Mapping[str, Any]) -> str:
    """Return one text node as Markdown, with its bold, code and link marks."""
    text = get_node_text(node)
    if not text:
        return ""
    mark_nodes = node.get("marks")
    if not isinstance(mark_nodes, list):
        mark_nodes = []
    marks = [mark for mark in mark_nodes if isinstance(mark, Mapping)]
    mark_types = {mark.get("type") for mark in marks}
    for mark_type, (opening, closing) in MARK_WRAPPERS.items():
        if mark_type in mark_types:
            text = f"{opening}{text}{closing}"
    # The link goes last, around the other marks.
    for mark in marks:
        link_address = get_attributes(mark).get("href")
        if mark.get("type") == "link" and isinstance(link_address, str):
            text = f"[{text}]({link_address})"
    return text


def render_inline(nodes: list[Mapping[str, Any]]) -> str:
    """Return the inline children of a paragraph or heading as one Markdown line."""
    pieces = []
    for node in nodes:
        node_type = node.get("type")
        if node_type == "text":
            pieces.append(render_text_node(node))
        elif node_type == "hardBreak":
            pieces.append("\n")
        else:
            pieces.append(collect_plain_text(node))
    return "".join(pieces)


def indent_following_lines(text: str, indent: str) -> str:
    """Return the text with every line but the first moved right by indent; empty lines stay."""
    lines = text.split("\n")
    indented_lines = [lines[0]]
    for line in lines[1:]:
        if line:
            indented_lines.append(indent + line)
        else:
            indented_lines.append(line)
    return "\n".join(indented_lines)


def render_list(node: Mapping[str, Any], is_ordered: bool) -> str:
    """Return a bullet or numbered list, one line per item; nested lists are indented."""
    first_number = get_attributes(node).get("order", 1)
    if not isinstance(first_number, int):
        first_number = 1
    lines = []
    for offset, item in enumerate(get_children(node)):
        if is_ordered:
            marker = f"{first_number + offset}. "
        else:
            marker = "- "
        # The paragraph of an item and a list inside it each come on their own line.
        item_blocks = [render_block(child) for child in get_children(item)]
        item_text = "\n".join(block for block in item_blocks if block)
        # The lines under the marker line up with the item's text, which makes them nested.
        lines.append(indent_following_lines(marker + item_text, " " * len(marker)).rstrip())
    return "\n".join(lines)


def render_heading(node: Mapping[str, Any]) -> str:
    """Return a heading as "#" signs and its text; a heading with a broken level is a paragraph."""
    level = get_attributes(node).get("level")
    text = render_inline(get_children(node))
    # bool is a kind of int in Python; True must not read as level 1.
    if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 6:
        return text
    return "#" * level + " " + text


def render_code_block(node: Mapping[str, Any]) -> str:
    """Return a code block between fences, with its language when the card names one."""
    language = get_attributes(node).get("language")
    if not isinstance(language, str):
        language = ""
    return f"{CODE_FENCE}{language}\n{collect_plain_text(node)}\n{CODE_FENCE}"


def render_block(node: Mapping[str, Any]) -> str:
    """Return one block node as Markdown; an unknown node gives its plain text."""
    node_type = node.get("type")
    if node_type == "paragraph":
        return render_inline(get_children(node))
    if node_type == "heading":
        return render_heading(node)
    if node_type == "bulletList":
        return render_list(node, is_ordered=False)
    if node_type == "orderedList":
        return render_list(node, is_ordered=True)
    if node_type == "codeBlock":
        return render_code_block(node)
    if node_type == "rule":
        return "---"
    return collect_plain_text(node).strip()


def convert_adf_to_markdown(document: Mapping[str, Any] | None) -> str:
    """Return the Markdown text of an ADF document; a missing or empty one gives ""."""
    if document is None:
        return ""
    blocks = [render_block(node) for node in get_children(document)]
    markdown = "\n\n".join(block for block in blocks if block)
    if not markdown:
        return ""
    return markdown + "\n"


def is_done_when_heading(heading_line: str) -> bool:
    """True for a Markdown heading that reads "Done when", in any case, bold or with a ":"."""
    heading_text = heading_line.lstrip("#").replace("*", "").strip().rstrip(":").strip()
    return heading_text.casefold() == DONE_WHEN_HEADING


def find_done_when_sections(markdown: str) -> list[str]:
    """Return every "Done when" section, its heading line included, in document order.

    A section ends at the next heading of the same level or higher (fewer "#" signs), or at the
    end of the text; its own subheadings stay inside. A "#" line in a code block is not a heading.
    """
    sections: list[str] = []
    section_lines: list[str] | None = None
    section_level = 0
    is_in_code_block = False
    for line in markdown.splitlines():
        stripped_line = line.strip()
        heading_level = None
        if stripped_line.startswith(CODE_FENCE):
            is_in_code_block = not is_in_code_block
        elif not is_in_code_block:
            heading_level = get_markdown_heading_level(stripped_line)

        if heading_level is not None:
            is_done_when = is_done_when_heading(stripped_line)
            # A second "Done when" closes the first one even when it is a level deeper.
            if section_lines is not None and (heading_level <= section_level or is_done_when):
                sections.append("\n".join(section_lines).strip() + "\n")
                section_lines = None
            if is_done_when:
                section_lines = [stripped_line]
                section_level = heading_level
                continue
        if section_lines is not None:
            section_lines.append(line)

    if section_lines is not None:
        sections.append("\n".join(section_lines).strip() + "\n")
    return sections
