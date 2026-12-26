"""Draws a day as coloured blocks along a time line."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from .model import minutes_between

MARGIN = 2
WIDEST = 120
LABEL_ROWS = 3  # crowded times spill onto lower rows
# Blue, green, orange, pink, purple, teal, yellow, red
PALETTE = ("#8fb0ee", "#92d398", "#ffb672", "#f29ec4", "#b9a3f0", "#7fd1cf", "#f2d36b", "#f08d86")
PAST_PALETTE = (
    "#475877",
    "#49694c",
    "#805b39",
    "#794f62",
    "#5c5178",
    "#3f6867",
    "#796935",
    "#784643",
)


@dataclass
class Bar:
    start: datetime
    end: datetime
    number: int
    title: str
    kind: str  # past | now | next


def colour(number: int, kind: str = "next") -> str:
    """The colour shared by a task's row in the table and its block."""
    palette = PAST_PALETTE if kind == "past" else PALETTE
    return palette[(number - 1) % len(palette)]


def short_time(moment: datetime) -> str:
    return f"{moment:%-I:%M%p}".replace(":00", "").lower()


class _Row:
    """One line of the drawing, addressed by column."""

    def __init__(self, width: int):
        self.cells = [(" ", "")] * width
        self.edges: dict[int, str] = {}  # colour of a block ending in a column

    def write(self, column: int, text: str, style: str = "") -> None:
        for character in text:
            size = cell_len(character)
            if size == 0 and column > 0:  # an accent belongs to the letter before it
                before, before_style = self.cells[column - 1]
                self.cells[column - 1] = (before + character, before_style)
                continue
            self.cells[column] = (character, style)
            for extra in range(1, size):
                self.cells[column + extra] = ("", style)
            column += size

    def edge(self, column: int) -> str | None:
        return self.edges.get(column)

    def mark(self, column: int, character: str, style: str) -> None:
        """Draw over a blank or filled column, but not over a letter or a block's edge."""
        text, under = self.cells[column]
        if text in (" ", "░"):
            background = under[under.index("on ") :] if "on " in under else ""
            self.cells[column] = (character, f"{style} {background}".strip())

    def is_free(self, start: int, end: int) -> bool:
        return all(text == " " for text, _ in self.cells[max(start, 0) : end])

    def text(self) -> Text:
        line = Text(" " * MARGIN, no_wrap=True, overflow="crop")
        used = [i for i, cell in enumerate(self.cells) if cell != (" ", "")]
        for character, style in self.cells[: used[-1] + 1 if used else 0]:
            line.append(character, style)
        return line


def _fit(text: str, width: int) -> str:
    """The text cut to a width in terminal columns, or nothing if too little would be left."""
    if cell_len(text) <= width:
        return text
    if width < 5:
        return ""
    cut = ""
    for character in text:
        if cell_len(cut + character) > width - 1:
            break
        cut += character
    return cut.rstrip() + "…"


def show_timeline(
    console: Console,
    bars: list[Bar],
    free: list[tuple[datetime, datetime]],
    reminders: list[datetime],
    opens: datetime,
    closes: datetime,
    now: datetime | None,
) -> None:
    """Draw the blocks between two times. `now` is given only when it falls on this day."""
    width = min(console.width, WIDEST) - 2 * MARGIN
    if width < 30:
        return
    total = minutes_between(opens, closes)
    axis_end = width - 3  # leaves room for the arrow

    def column(moment: datetime) -> int:
        inside = min(max(moment, opens), closes)
        return round(minutes_between(opens, inside) * axis_end / total)

    blocks = [_Row(width) for _ in range(3)]
    ticks, axis = _Row(width), _Row(width)
    labels = [_Row(width) for _ in range(LABEL_ROWS)]
    plain = console.color_system is None or console.no_color

    for start, end in free:
        left, right = column(start), column(end)
        if right - left >= 8:
            blocks[1].write((left + right) // 2 - 2, "free", "dim italic")

    # Time marks are drawn in the middle of a column, so blocks begin and end there too, with half
    # a column of colour at each edge.
    lefts = [min(column(bar.start), axis_end - 1) for bar in bars]
    for index, bar in enumerate(bars):
        left = lefts[index]
        following = lefts[index + 1] if index + 1 < len(bars) else axis_end
        right = max(column(bar.end), min(left + 2, following), left + 1)
        fill = colour(bar.number, bar.kind)
        ink = "#d0d0d0" if bar.kind == "past" else "#101010"
        style = f"{'bold ' if bar.kind == 'now' else ''}{ink} on {fill}"
        room = right - left - 1
        for row in blocks:
            touching = row.edge(left)  # the block before may end in this very column
            row.write(left, "▐", f"{fill} on {touching}" if touching else fill)
            row.write(left + 1, ("░" if plain else " ") * room, style)
            row.write(right, "▌", fill)
            row.edges[right] = fill
        label = _fit(bar.title, room) or _fit(str(bar.number), room)
        blocks[1].write(left + 1 + (room - cell_len(label)) // 2, label, style)

    axis.write(0, "━" * (axis_end + 2) + "▶")
    edges = [bar.start for bar in bars] + reminders + [bar.end for bar in bars] + [opens, closes]
    for moment in sorted({min(max(edge, opens), closes) for edge in edges}):
        at = column(moment)
        ticks.write(at, "│")
        axis.write(at, "┿" if at else "┝")
    for moment in reminders:
        ticks.write(column(moment), "◆", "yellow")

    placed = set()
    for moment in edges:
        moment = min(max(moment, opens), closes)
        text = short_time(moment)
        left = min(max(column(moment) - len(text) // 2, 0), width - len(text))
        for row in labels:
            if moment not in placed and row.is_free(left - 1, left + len(text) + 1):
                row.write(left, text)
                placed.add(moment)

    if now and opens <= now <= closes:
        # A line from the word down to the time line, so there's no doubt which moment it marks.
        at = column(now)
        console.print(Text(" " * (MARGIN + at - 1) + "now", "bold red", no_wrap=True))
        for row in blocks:
            row.mark(at, "│", "red")
        ticks.write(at, "│", "bold red")
        axis.write(at, "┿" if at else "┝", "bold red")
    for row in [*blocks, ticks, axis, *labels]:
        line = row.text()
        if line.plain.strip() or row in blocks:
            console.print(line)


def hours_around(times: list[datetime], day_end: datetime) -> tuple[datetime, datetime]:
    """Whole hours that hold all these times."""
    first = min(times).replace(minute=0)
    last = max(times)
    if last.minute:
        last = last.replace(minute=0) + timedelta(hours=1)
    return first, min(max(last, first + timedelta(hours=1)), day_end)
