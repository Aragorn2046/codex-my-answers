"""Terminal rendering and key handling for the answers pane."""

from functools import lru_cache
import os
import re
import select
import sys
import termios
import time
import tty
from typing import NamedTuple
import unicodedata as ud

from .session import Answer, Reader


def cells(value):
    """Yield terminal clusters and widths, including emoji and combining marks."""
    cluster = ""
    width = 0
    regional = False
    join = False
    for char in value:
        code = ord(char)
        flag = 0x1F1E6 <= code <= 0x1F1FF
        if char == "\u200d":
            join = bool(cluster and emoji_base(cluster[0]))
            continue
        if ud.category(char) in ("Mn", "Me", "Mc") or 0x1160 <= code <= 0x11FF:
            if cluster:
                cluster += char
                if char == "\u20e3" or (char == "\ufe0f" and emoji_base(cluster[0])):
                    width = max(2, width)
            continue
        joined = join and emoji_base(char)
        modifier = cluster and emoji_base(cluster[0]) and 0x1F3FB <= code <= 0x1F3FF
        if cluster and (modifier or (flag and regional) or joined):
            cluster += ("\u200d" if joined else "") + char
            width = max(width, 2 if flag else char_width(char))
            regional = False
            join = False
            continue
        if cluster:
            yield cluster, width
        cluster, width = char, char_width(char)
        regional = flag
        join = False
    if cluster:
        yield cluster, width


def char_width(char):
    return 2 if ud.east_asian_width(char) in ("W", "F") else 1


def emoji_base(char):
    code = ord(char)
    return (
        0x1F000 <= code <= 0x1FAFF or 0x2194 <= code <= 0x2BFF
        or char in "©®™〰〽㊗㊙"
    )


def cell_width(value):
    return sum(width for _, width in cells(value))


def clip(value, limit):
    kept = []
    for cluster, width in cells(value):
        if width > limit:
            break
        kept.append(cluster)
        limit -= width
    return "".join(kept)


def divider(width, styled):
    line = "─" * width if width >= 8 else ""
    return f"\x1b[38;5;244m{line}\x1b[0m" if line and styled else line


def wrap(value, limit):
    """Wrap words and split long runs at display-cell boundaries."""
    if limit < 1:
        return [""]
    lines = []
    for paragraph in value.split("\n"):
        line = ""
        width = 0
        spacing = ""
        for word in re.findall(r"\s+|\S+", paragraph):
            if word.isspace():
                spacing = word
                continue
            size = cell_width(word)
            gap = cell_width(spacing)
            if line and width + gap + size > limit:
                lines.append(line)
                line, width, spacing = "", 0, ""
            if spacing:
                padding = clip(spacing, max(0, limit - width - min(limit, size)))
                line += padding
                width += cell_width(padding)
                spacing = ""
            for cluster, span in cells(word):
                if span > limit:
                    cluster, span = "�", 1
                if width + span > limit:
                    lines.append(line)
                    line, width = "", 0
                line += cluster
                width += span
        lines.append(line)
    return lines


KEYS = {
    b"j": "down", b"k": "up", b"e": "open", b"\r": "open", b"\n": "open", b"m": "m",
    b"d": "hide", b"D": "hide", b"u": "undo", b"U": "undo", b"M": "seen_all",
    b"\x1b[A": "up", b"\x1b[B": "down", b"\x1bOA": "up", b"\x1bOB": "down",
    b"\x1b[5~": "pageup", b"\x1b[6~": "pagedown",
}
INPUT_CSI = re.compile(rb"\x1b[\[O][0-?]*[ -/]*[@-~]")
MOUSE = re.compile(rb"\x1b\[<([0-9]{1,3});([1-9][0-9]{0,5});([1-9][0-9]{0,5})([Mm])")
CSI_END = re.compile(rb"[@-~]")
OSC_END = re.compile(rb"\x1b\\|\x07")
CONTROL_END = re.compile(rb"\x1b\\")
ACCENT_COLORS = (74, 75, 81, 75, 74)
MOTION_INTERVAL = .3


class Mouse(NamedTuple):
    kind: str
    x: int = 0
    y: int = 0


class Hit(NamedTuple):
    first: int
    last: int
    action: str
    target: int | None = None


class Keys:
    def __init__(self):
        self.pending = b""
        self.deadline = None
        self.pasting = False
        self.control_end = None
        self.discard_csi = False

    def feed(self, data, now):
        self.pending += data
        result = []
        while self.pending:
            if self.pasting:
                end = self.pending.find(b"\x1b[201~")
                if end == -1:
                    self.pending = self.pending[-5:]
                    break
                self.pending = self.pending[end + 6:]
                self.pasting = False
                continue
            if self.control_end:
                end = self.control_end.search(self.pending)
                if end is None:
                    self.pending = self.pending[-1:]
                    break
                self.pending = self.pending[end.end():]
                self.control_end = None
                continue
            if self.discard_csi:
                end = CSI_END.search(self.pending)
                self.pending = self.pending[end.end():] if end else b""
                self.discard_csi = end is None
                continue
            if self.pending[0] == 0x9B:
                self.pending = self.pending[1:]
                self.discard_csi = True
                continue
            if self.pending[0] != 27:
                token, self.pending = self.pending[:1], self.pending[1:]
            elif self.pending[1:2] in (b"]", b"P", b"^", b"_", b"X"):
                self.control_end = OSC_END if self.pending[1:2] == b"]" else CONTROL_END
                self.pending = self.pending[2:]
                continue
            elif self.pending.startswith(b"\x1b[M"):
                if len(self.pending) < 6:
                    break
                self.pending = self.pending[6:]
                result.append(Mouse("cancel"))
                continue
            elif match := INPUT_CSI.match(self.pending):
                token = match[0]
                self.pending = self.pending[len(token):]
                if token == b"\x1b[200~":
                    self.pasting = True
                elif token.startswith(b"\x1b[<"):
                    result.append(self.mouse(token))
            elif self.pending[1:2] in (b"[", b"O"):
                if len(self.pending) > 128:
                    self.pending = b""
                    self.discard_csi = True
                break
            elif len(self.pending) == 1:
                if data or self.deadline is None:
                    self.deadline = now + .045
                if now < self.deadline:
                    break
                result.append("escape")
                self.pending = b""
                break
            else:
                self.pending = self.pending[2:]
                continue
            if token in KEYS:
                result.append(KEYS[token])
        if self.pending != b"\x1b" or self.control_end or self.pasting:
            self.deadline = None
        return result

    @staticmethod
    def mouse(token):
        if match := MOUSE.fullmatch(token):
            button, x, y = map(int, match.groups()[:3])
            if button == 0:
                return Mouse("press" if match[4] == b"M" else "release", x, y)
            if match[4] == b"M" and button in (64, 65):
                return Mouse("wheelup" if button == 64 else "wheeldown", x, y)
        return Mouse("cancel")


class Screen:
    def __init__(self):
        self.previous = []
        self.size = None

    def draw(self, lines, width, height):
        output = []
        if self.size != (width, height):
            output.append("\x1b[2J")
            self.previous = []
            self.size = (width, height)
        fitted = (lines + [""] * height)[:height]
        for index, line in enumerate(fitted):
            if index >= len(self.previous) or line != self.previous[index]:
                output.append(f"\x1b[{index + 1};1H\x1b[2K{line}")
        self.previous = fitted
        return "".join(output)


@lru_cache(maxsize=4)
def _wrapped(text, width):
    return tuple(wrap(text, width))


class Sidebar:
    def __init__(self):
        self.revision = None
        self.rows = ()
        self.selected = None
        self.seen = set()
        self.dismissed = []
        self.expanded = False
        self.offset = 0
        self.list_offset = 0
        self.follow_selection = True
        self.hits = ()

    def visible_rows(self):
        hidden = set(self.dismissed)
        return [row for row in self.rows if row.number not in hidden]

    def update(self, revision, rows):
        if revision != self.revision:
            self.__init__()
            self.revision = revision
            _wrapped.cache_clear()
        if rows == self.rows[::-1]:
            return
        self.rows = rows[::-1]
        ids = {row.number for row in rows}
        self.dismissed[:] = [number for number in self.dismissed if number in ids]
        self.seen.intersection_update(row.number for row in rows if row.answer)
        if self.selected not in ids:
            visible = self.visible_rows()
            self.selected = visible[0].number if visible else None
            self.expanded = False
            self.offset = 0
            self.follow_selection = True

    def key(self, key, page, target=None):
        if key == "seen_all":
            self.seen.update(row.number for row in self.rows if row.answer)
            return
        if key == "undo":
            if self.dismissed:
                self.selected = self.dismissed.pop()
                self.expanded = False
                self.follow_selection = True
            return
        rows = self.visible_rows()
        if not rows:
            return
        if key in ("wheelup", "wheeldown"):
            self.offset += -3 if key == "wheelup" else 3
            self.follow_selection = False
            return
        number = self.selected if target is None else target
        index = next((i for i, row in enumerate(rows) if row.number == number), None)
        if index is None:
            return
        row = rows[index]
        if key == "m":
            if row.answer:
                self.seen.add(row.number)
        elif key == "open":
            if self.expanded and self.selected == row.number:
                self.expanded = False
                self.offset = self.list_offset
            else:
                self.list_offset = self.offset
                self.expanded = True
                self.offset = 0
            self.selected = row.number
            self.follow_selection = True
            if row.answer and self.expanded:
                self.seen.add(row.number)
        elif key == "hide":
            self.dismissed.append(row.number)
            if self.expanded:
                self.offset = self.list_offset
            self.expanded = False
            rows.pop(index)
            self.selected = rows[min(index, len(rows) - 1)].number if rows else None
            self.follow_selection = True
        elif not self.expanded and key in ("up", "down", "pageup", "pagedown"):
            shift = {"up": -1, "down": 1, "pageup": -max(1, page // 3),
                     "pagedown": max(1, page // 3)}[key]
            self.selected = rows[max(0, min(len(rows) - 1, index + shift))].number
            self.follow_selection = True
        elif self.expanded:
            self.offset = max(0, self.offset + {
                "up": -1, "down": 1, "pageup": -page, "pagedown": page,
            }.get(key, 0))

    def hit(self, x, y):
        if 1 <= y <= len(self.hits):
            return next((hit for hit in self.hits[y - 1] if hit.first <= x <= hit.last), None)
        return None

    @staticmethod
    def heading(title, width, number):
        open_hit = Hit(1, width, "open", number)
        if width < 15:
            return clip(title, width), (open_hit,)
        label = "[Hide]"
        title = clip(title, width - len(label) - 1)
        return (title + " " * (width - cell_width(title) - len(label)) + label,
                (Hit(width - len(label) + 1, width, "hide", number), open_hit))

    def list_lines(self, rows, width, capacity, styled):
        index = next(i for i, row in enumerate(rows) if row.number == self.selected)
        start = index * 3
        if self.follow_selection and capacity:
            self.offset = min(start, max(self.offset, start + min(2, capacity) - capacity))
        self.offset = max(0, min(self.offset, len(rows) * 3 - capacity))
        if capacity and (start + 1 < self.offset or start >= self.offset + capacity):
            self.selected = rows[min(len(rows) - 1, (self.offset + 1) // 3)].number
        body = []
        rule = divider(width, styled)
        for row in rows:
            selected = row.number == self.selected
            question = " ".join(row.question[:256].split())
            answer = row.answer or "Waiting for Codex to answer"
            preview = " ".join(answer[:256].split())
            if not row.answer:
                marker, color = "?", 221
            elif row.number in self.seen:
                marker, color = "○", 250
            else:
                marker, color = "●", 81
            title, hits = self.heading(f"{'›' if selected else ' '} {marker} {question}",
                                       width, row.number)
            if selected and styled:
                title = f"\x1b[7;38;5;{color}m{title}\x1b[0m"
            elif styled and width >= 3:
                title = f"{title[:2]}\x1b[38;5;{color}m{marker}\x1b[0m{title[3:]}"
            body.extend(((title, hits), (clip("    " + preview, width),
                                         (Hit(1, width, "open", row.number),)), (rule, ())))
        return body

    def render(self, width, height, *, styled=False, phase=None):
        rows = self.visible_rows()
        unread = sum(bool(row.answer) and row.number not in self.seen for row in rows)
        title = clip("My answers", width)
        unread_label = clip(f" · {unread} unread", width - cell_width(title))
        header = title + unread_label
        waiting = sum(not row.answer for row in rows)
        counter = f" · {waiting} waiting" if waiting else ""
        if cell_width(header + counter) > width:
            counter = ""
        hint = "e Close  Esc Codex" if self.expanded else "e Open  d Hide  Esc Codex"
        capacity = max(0, height - 2)
        if self.expanded:
            row = next(row for row in rows if row.number == self.selected)
            answer = row.answer or "Waiting for Codex to answer"
            click = (Hit(1, width, "open", row.number),)
            detail = (*_wrapped(row.question, width), divider(width, styled),
                      "Answer", *_wrapped(answer, width))
            self.offset = max(0, min(self.offset, len(detail) + 1 - capacity))
            start = max(0, self.offset - 1)
            end = max(0, self.offset + capacity - 1)
            visible = [(line, click) for line in detail[start:end]]
            if not self.offset and capacity:
                visible.insert(0, self.heading("Question", width, row.number))
        elif rows:
            body = self.list_lines(rows, width, capacity, styled)
            visible = body[self.offset:self.offset + capacity]
        else:
            message = "All answers hidden." if self.dismissed else "Waiting for answers from Codex."
            visible = [(line, ()) for line in wrap(message, width)[:capacity]]
        visible += [("", ())] * (capacity - len(visible))
        footer = ""
        controls = []
        for label, action, available in (("[Undo]", "undo", self.dismissed),
                                          ("[Seen all]", "seen_all", self.rows)):
            if available and len(footer) + len(label) <= width:
                controls.append(Hit(len(footer) + 1, len(footer) + len(label), action))
                footer += label + " "
        hint = next((text for text in (hint, "Esc Codex", "Esc")
                     if len(footer) + cell_width(text) <= width), "")
        footer = (footer + hint).rstrip()
        if styled:
            if phase is not None and unread:
                header = f"\x1b[1;38;5;{ACCENT_COLORS[phase]}m{title}\x1b[0m"
                if unread_label:
                    header += f"\x1b[1;36m{unread_label}\x1b[0m"
            else:
                color = "36" if unread else "37"
                header = f"\x1b[1;{color}m{header}\x1b[0m"
            if counter:
                counter = f"\x1b[38;5;221m{counter}\x1b[0m"
        frame = [(header + counter, ()), *visible, (footer, tuple(controls))][:height]
        self.hits = tuple(hits for _, hits in frame)
        return [line for line, _ in frame]


def demo():
    side = Sidebar()
    side.update(1, (
        Answer(1, "What makes a sundial work?"),
        Answer(2, "Why do shadows change length?",
               "When the Sun is low, an object casts a longer shadow."),
        Answer(3, "Why does a prism split white light?",
               "Each color bends by a slightly different amount.\n\n"
               "The colors spread out as they leave the prism."),
    ))
    preview = side.render(46, 11)
    side.key("open", 8)
    detail = side.render(46, 11)
    return "\n".join(preview + [""] + detail).rstrip()


def run(tmux, main):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return 1
    from subprocess import SubprocessError

    def title():
        return tmux.call("display-message", "-p", "-t", main, "#{pane_title}")

    reader = Reader()
    side, screen, keys = Sidebar(), Screen(), Keys()
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    next_poll = 0
    motion = os.environ.get("CODEX_DECK_MOTION") != "0"
    pressed = None
    try:
        # Keep keystrokes local, including Ctrl+C while the sidebar has focus.
        tty.setraw(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[?2004h\x1b[?1002h\x1b[?1006h")
        sys.stdout.flush()
        while True:
            tick = time.monotonic()
            if tick >= next_poll:
                try:
                    current = title()
                    revision, rows = reader.snapshot(current)
                    if title() != current:
                        revision, rows = reader.snapshot("")
                except (OSError, SubprocessError):
                    revision, rows = reader.snapshot("")
                side.update(revision, rows)
                next_poll = time.monotonic() + 0.5
            size = os.get_terminal_size(sys.stdout.fileno())
            width, height = max(1, size.columns), max(1, size.lines)
            phase = int(tick / MOTION_INTERVAL) if motion else None
            accent = phase % len(ACCENT_COLORS) if phase is not None else None
            frame = side.render(width, height, styled=True, phase=accent)
            if update := screen.draw(frame, width, height):
                sys.stdout.write(update)
                sys.stdout.flush()
            wake = next_poll
            if phase is not None:
                wake = min(wake, (phase + 1) * MOTION_INTERVAL)
            if keys.deadline is not None:
                wake = min(wake, keys.deadline)
            ready, _, _ = select.select([fd], [], [], max(0, wake - time.monotonic()))
            incoming = os.read(fd, 4096) if ready else b""
            if ready and not incoming:
                break
            page = max(1, height - 2)
            redraw = False
            for key in keys.feed(incoming, time.monotonic()):
                if isinstance(key, Mouse):
                    live_size = os.get_terminal_size(sys.stdout.fileno())
                    inside = (0 < key.x <= width and 0 < key.y <= height and live_size == size)
                    hit = side.hit(key.x, key.y) if inside and not redraw else None
                    position = (side.revision, size, key.y, hit) if hit else None
                    if key.kind == "press":
                        pressed = position
                        continue
                    if key.kind == "release" and position is not None and pressed == position:
                        side.key(hit.action, page, hit.target)
                        redraw = True
                    elif inside and key.kind in ("wheelup", "wheeldown"):
                        side.key(key.kind, page)
                        redraw = True
                    pressed = None
                    continue
                pressed = None
                if key == "escape":
                    tmux.call("select-pane", "-t", main)
                    break
                side.key(key, page)
                redraw = True
    except (OSError, SubprocessError, KeyboardInterrupt):
        pass
    finally:
        reader.close()
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write("\x1b[0m\x1b[?1006l\x1b[?1002l\x1b[?2004l\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
    return 0
