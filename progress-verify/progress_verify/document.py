"""A small report document that renders as Markdown and as a web page.

Every string is treated as data and escaped, so text from the input files cannot
break a table or add markup."""

from __future__ import annotations

import html

STYLE = """
:root { color-scheme: light dark; --line: #8884; --soft: #8881; }
body { font: 15px/1.5 system-ui, sans-serif; margin: 0 auto; max-width: 72rem; padding: 1rem; }
h1 { font-size: 1.4rem; margin: .5rem 0; } h2 { font-size: 1.1rem; margin: 1.6rem 0 .5rem; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; margin: .25rem 0; }
th, td { border: 1px solid var(--line); padding: .25rem .6rem; text-align: left; vertical-align: top; }
th { background: var(--soft); } .n { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
"""


class Bold(str):
    """Text to show in bold."""


def _md(value) -> str:
    text = " ".join(str(value).split())
    for char in "\\`*_[]<>|":
        text = text.replace(char, "\\" + char)
    return f"**{text}**" if isinstance(value, Bold) and text else text


def _html(value) -> str:
    text = html.escape(" ".join(str(value).split()))
    return f"<strong>{text}</strong>" if isinstance(value, Bold) and text else text


def _line(parts, render) -> str:
    """Parts of one paragraph or bullet; spacing is kept as written."""
    out = []
    for part in parts:
        raw = str(part)
        lead = " " if raw[:1].isspace() else ""
        trail = " " if raw[-1:].isspace() else ""
        out.append(lead + render(part) + trail)
    return "".join(out)


def page(title: str, body: str) -> str:
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{STYLE}</style></head><body>\n{body}\n</body></html>\n"
    )


class Doc:
    def __init__(self):
        self.blocks: list[tuple] = []
        self.name = "Report"

    def title(self, text: str):
        self.name = text
        self.blocks.append(("h1", [text]))

    def section(self, text: str):
        self.blocks.append(("h2", [text]))

    def text(self, *parts):
        self.blocks.append(("p", list(parts)))

    def bullets(self, items: list[list]):
        self.blocks.append(("ul", items))

    def table(self, header: list, rows: list[list], right: int = 0):
        """right: how many of the last columns are numbers."""
        self.blocks.append(("table", header, rows, right))

    def markdown(self) -> str:
        lines: list[str] = []
        for kind, *content in self.blocks:
            if kind in ("h1", "h2"):
                lines += [("# " if kind == "h1" else "## ") + _line(content[0], _md), ""]
            elif kind == "p":
                lines += [_line(content[0], _md), ""]
            elif kind == "ul":
                lines += ["- " + _line(item, _md) for item in content[0]] + [""]
            else:
                header, rows, right = content
                align = ["---"] * (len(header) - right) + ["---:"] * right
                cells = [[_md(c) for c in row] for row in [header, *rows]]
                lines += ["| " + " | ".join(row) + " |" for row in [cells[0], align, *cells[1:]]] + [""]
        return "\n".join(lines)

    def body_html(self) -> str:
        out: list[str] = []
        for kind, *content in self.blocks:
            if kind in ("h1", "h2", "p"):
                out.append(f"<{kind}>{_line(content[0], _html)}</{kind}>")
            elif kind == "ul":
                out.append("<ul>" + "".join(f"<li>{_line(i, _html)}</li>" for i in content[0]) + "</ul>")
            else:
                header, rows, right = content
                first = len(header) - right

                def row(cells, tag):
                    return "<tr>" + "".join(
                        f'<{tag}{" class=" + chr(34) + "n" + chr(34) if i >= first else ""}>{_html(c)}</{tag}>'
                        for i, c in enumerate(cells)
                    ) + "</tr>"

                out.append('<div class="scroll"><table><thead>' + row(header, "th") + "</thead><tbody>"
                           + "".join(row(r, "td") for r in rows) + "</tbody></table></div>")
        return "\n".join(out)

    def html(self) -> str:
        return page(self.name, self.body_html())
