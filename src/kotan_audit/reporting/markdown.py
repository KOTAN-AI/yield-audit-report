"""Markdown renderer (GitHub-flavoured tables)."""

from __future__ import annotations

from kotan_audit.reporting.document import Block, Bullets, Document, Table

__all__ = ["render_markdown"]


def _cell(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _table(t: Table) -> list[str]:
    align = ["---:" if n else ":---" for n in t.numeric] or [":---"] * len(t.headers)
    lines = [
        "| " + " | ".join(_cell(h) for h in t.headers) + " |",
        "| " + " | ".join(align) + " |",
    ]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in t.rows]
    if t.total is not None:
        lines.append("| " + " | ".join(f"**{_cell(c)}**" for c in t.total) + " |")
    return lines


def _bullets(b: Bullets) -> list[str]:
    return [f"- **{k}:** {v}" if k else f"- {v}" for k, v in b.items]


def _block(block: Block) -> list[str]:
    if block.kind == "paragraph":
        if block.style == "lead":
            return [f"**{block.text}**"]
        if block.style == "note":
            return [f"_{block.text}_"]
        return [block.text]
    if block.kind == "heading":
        return [f"### {block.text}"]
    if block.kind == "bullets":
        return _bullets(block)
    if block.kind == "table":
        return _table(block)
    if block.kind == "chart":
        return [f"_Chart (HTML and PDF editions): {block.caption}_"]
    lines = [f"> **{block.title}**", ">"]
    for inner in block.blocks:
        for line in _block(inner):
            lines.append(f"> {line}" if line else ">")
        lines.append(">")
    return lines[:-1]


def render_markdown(doc: Document) -> str:
    out = [f"# {doc.title}", "", doc.subtitle, "", "## Audit Metadata", ""]
    out += _bullets(Bullets(doc.metadata))
    for section in doc.sections:
        out += ["", f"## {section.title}", ""]
        if section.intro:
            out += [section.intro, ""]
        for block in section.blocks:
            out += [*_block(block), ""]
        while out and out[-1] == "":
            out.pop()
    out += ["", "---", "", f"_{doc.footer}_", ""]
    return "\n".join(out)
