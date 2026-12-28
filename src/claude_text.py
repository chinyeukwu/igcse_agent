"""
Reading text out of a Claude reply.

Current Claude models think by default, so a reply is a list of blocks and the
first one is often a thinking block with no text in it. Taking content[0].text,
or str() of the whole list, therefore breaks or leaks block structure to users.
"""

from typing import Any


def text_from_content(content: Any) -> str:
    """
    Join the text blocks of a reply, ignoring thinking and tool-use blocks.

    Accepts every shape the app meets: a plain string, Anthropic SDK block
    objects, or the list of dicts/strings LangChain puts on message.content.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content

    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
            continue
        if isinstance(block, dict):
            kind, text = block.get("type", "text"), block.get("text")
        else:
            kind, text = getattr(block, "type", "text"), getattr(block, "text", None)
        if kind == "text" and text:
            parts.append(text)
    return "".join(parts)
