"""Terminal rendering and key handling for the answers pane."""

from functools import lru_cache
import os
import re
import select
import sys
import termios
import time
import tty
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
    b"\x1b[A": "up", b"\x1b[B": "down", b"\x1bOA": "up", b"\x1bOB": "down",
    b"\x1b[5~": "pageup", b"\x1b[6~": "pagedown",
}
INPUT_CSI = re.compile(rb"\x1b[\[O][0-?]*[ -/]*[@-~]")


class Keys:
    def __init__(self):
        self.pending = b""
        self.deadline = 0
        self.pasting = False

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
            if self.pending[0] != 27:
                token, self.pending = self.pending[:1], self.pending[1:]
            elif match := INPUT_CSI.match(self.pending):
                token = match[0]
                self.pending = self.pending[len(token):]
                if token == b"\x1b[200~":
                    self.pasting = True
            elif len(self.pending) == 1 or self.pending[1:2] in (b"[", b"O"):
                if data:
                    self.deadline = now + .045
                if now < self.deadline:
                    break
                if self.pending == b"\x1b":
                    result.append("escape")
                self.pending = b""
                break
            else:
                self.pending = self.pending[2:]
                continue
            if token in KEYS:
                result.append(KEYS[token])
        return result


class Screen:
    def __init__(self):
        self.previous = []
        self.size = None
        self.accent = ""

    def draw(self, lines, width, height):
        output = []
        if self.size != (width, height):
            self.previous = []
            self.size = (width, height)
        fitted = (lines + [""] * height)[:height]
        for index, line in enumerate(fitted):
            if index >= len(self.previous) or line != self.previous[index]:
                output.append(f"\x1b[{index + 1};1H\x1b[2K{line}")
                if index == 0:
                    self.accent = ""
        self.previous = fitted
        return "".join(output)

    def animate(self, phase):
        width, _ = self.size
        if width < 3:
            return ""
        if width >= 12:
            shade = _UNREAD_SHADES[phase % len(_UNREAD_SHADES)]
            accent = f"\x1b[1;12H\x1b[1;38;5;{shade}m·\x1b[0m"
        else:
            shade = _MARGIN_SHADES[phase % len(_MARGIN_SHADES)]
            accent = f"\x1b[1;3H\x1b[48;5;{shade}m \x1b[0m"
        if accent == self.accent:
            return ""
        self.accent = accent
        return accent


_MOTION_INTERVAL = 0.125
_UNREAD_SHADES = (37, 43, 44, 45, 50, 45, 44, 43)
_MARGIN_SHADES = (23, 24, 30, 31, 37, 31, 30, 24)


@lru_cache(maxsize=4)
def _wrapped(text, width):
    return tuple(wrap(text, width))


class Sidebar:
    def __init__(self):
        self.revision = None
        self.rows = ()
        self.selected = None
        self.seen = set()
        self.expanded = False
        self.offset = 0

    def update(self, revision, rows):
        if revision != self.revision:
            self.__init__()
            self.revision = revision
        self.rows = rows[::-1]
        ids = {row.number for row in rows}
        self.seen.intersection_update(row.number for row in rows if row.answer)
        if self.selected not in ids and rows:
            self.selected = rows[-1].number
            self.expanded = False
            self.offset = 0

    def key(self, key, page):
        if not self.rows:
            return
        index = next(i for i, row in enumerate(self.rows) if row.number == self.selected)
        row = self.rows[index]
        if key == "m":
            if row.answer:
                self.seen.add(row.number)
        elif key == "open":
            self.expanded = not self.expanded
            self.offset = 0
            if row.answer and self.expanded:
                self.seen.add(row.number)
        elif not self.expanded and key in ("up", "down", "pageup", "pagedown"):
            shift = {"up": -1, "down": 1, "pageup": -max(1, page // 3),
                     "pagedown": max(1, page // 3)}[key]
            self.selected = self.rows[max(0, min(len(self.rows) - 1, index + shift))].number
        elif self.expanded:
            self.offset = max(0, self.offset + {
                "up": -1, "down": 1, "pageup": -page, "pagedown": page,
            }.get(key, 0))

    def render(self, width, height, *, styled=False):
        unread = sum(bool(row.answer) and row.number not in self.seen for row in self.rows)
        header = clip(f"My answers · {unread} unread", width)
        hint = "↑↓ Scroll  e Close  Esc Codex" if self.expanded else "↑↓ Select  e Open  m Seen"
        capacity = max(0, height - 2)
        body = []
        start = end = 0
        for row in self.rows:
            selected = row.number == self.selected
            if self.expanded and not selected:
                continue
            answer = row.answer or "Waiting for Codex to answer"
            if self.expanded:
                body.extend(("Question", *_wrapped(row.question, width), "",
                             "Answer", *_wrapped(answer, width)))
            else:
                position = len(body)
                question = " ".join(row.question[:256].split())
                preview = " ".join(answer[:256].split())
                marker = "●" if row.answer and row.number not in self.seen else " "
                title = clip(f"{'›' if selected else ' '} {marker} {question}", width)
                if selected and styled:
                    title = f"\x1b[7m{title}\x1b[0m"
                body.extend((title, clip("    " + preview, width), ""))
                if selected:
                    start, end = position, position + 2
        if not body:
            body.extend(wrap("Waiting for answers from Codex.", width))
        if end > self.offset + capacity:
            self.offset = end - capacity
        if start < self.offset and not self.expanded:
            self.offset = start
        self.offset = max(0, min(self.offset, len(body) - capacity))
        visible = body[self.offset:self.offset + capacity]
        visible += [""] * (capacity - len(visible))
        if styled:
            header = f"\x1b[1;36m{header}\x1b[0m"
        return [header, *visible, clip(hint, width)][:height]


def demo():
    side = Sidebar()
    side.update(1, (
        Answer(1, "Why do shadows change length?",
               "When the Sun is low, an object casts a longer shadow."),
        Answer(2, "Why does a prism split white light?",
               "Each color bends by a slightly different amount.\n\n"
               "The colors spread out as they leave the prism."),
    ))
    preview = side.render(46, 9)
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
    motion = os.environ.get("CODEX_DECK_MOTION") != "0"
    next_poll = next_motion = 0
    phase = 0
    snapshot = None
    redraw = True
    try:
        # Keep keystrokes local, including Ctrl+C while the sidebar has focus.
        tty.setraw(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[?2004h")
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
                if (revision, rows) != snapshot:
                    snapshot = revision, rows
                    side.update(revision, rows)
                    redraw = True
                next_poll = time.monotonic() + 0.5
            size = os.get_terminal_size(sys.stdout.fileno())
            width, height = max(1, size.columns), max(1, size.lines)
            update = ""
            if redraw or screen.size != (width, height):
                update = screen.draw(side.render(width, height, styled=True), width, height)
                redraw = False
            tick = time.monotonic()
            due = motion and tick >= next_motion
            if due:
                phase = int(tick / _MOTION_INTERVAL)
                next_motion = tick + _MOTION_INTERVAL
            if motion and (due or update):
                active = bool(side.rows and not side.rows[0].answer)
                update += screen.animate(phase * (2 if active else 1))
            if update:
                sys.stdout.write(update)
                sys.stdout.flush()
            wake = min(next_poll, next_motion) if motion and width >= 3 else next_poll
            if keys.pending and not keys.pasting:
                wake = min(wake, keys.deadline)
            ready, _, _ = select.select([fd], [], [], max(0, wake - time.monotonic()))
            incoming = os.read(fd, 4096) if ready else b""
            if ready and not incoming:
                break
            for key in keys.feed(incoming, time.monotonic()):
                if key == "escape":
                    tmux.call("select-pane", "-t", main)
                else:
                    side.key(key, max(1, height - 2))
                    redraw = True
    except (OSError, SubprocessError, KeyboardInterrupt):
        pass
    finally:
        reader.close()
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write("\x1b[0m\x1b[?2004l\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
    return 0
