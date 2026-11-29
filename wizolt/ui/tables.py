"""Terminal-free table formatting, shared by the terminal renderer and structured frontends (ACP).

Kept apart from ``ui.render`` so a frontend that must not import the terminal stack can still format
a markdown table.
"""

from __future__ import annotations

from wizolt.base import Text


def markdown_table(headers: list[str], rows: list[tuple]) -> str:
    def cell(value: object) -> str:
        return Text.clean(str(value)).replace("\n", " ").replace("|", "\\|")

    return "\n".join(
        [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
            *("| " + " | ".join(cell(value) for value in row) + " |" for row in rows),
        ]
    )
