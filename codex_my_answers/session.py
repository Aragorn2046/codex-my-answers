"""Locate and read only the rollout selected by the native pane title."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import re
import stat
import time
import unicodedata
import uuid

_READ_SIZE = 512 * 1024
_READ_BUDGET = 8 * 1024 * 1024
_POLL_SECONDS = 0.05
_MAX_LINE = 1024 * 1024
_SCAN_STEPS = 2048
_HISTORY = 64
_QUESTION_LIMIT = 8192
_ANSWER_LIMIT = _MAX_LINE
_IO_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
_UUID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_UUID = re.compile(_UUID_PATTERN, re.I | re.ASCII)
_TITLE_PREFIX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{5}", re.I | re.ASCII)
_ROLLOUT = re.compile(
    rf"rollout-\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}-\d{{2}}-\d{{2}}(?:\.\d+)?-({_UUID_PATTERN})\.jsonl",
    re.I | re.ASCII,
)
_ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b[\]PX^_]|[\x90\x98\x9d\x9e\x9f])[^\r\n]*?(?:\x07|\x1b\\|\x9c|(?=\r?\n)|$)"
    r"|\x1b[ -/]*[@-Z\\-~]?"
)
_SECRET = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)"
    r"|(?i:\bbearer\s+)[^\s,;)\"'<>]+"
    r"|(?i:\b(?:api[ _-]?key|access[ _-]?token|refresh[ _-]?token|session[ _-]?token|"
    r"auth[ _-]?token|token|password|passwd|secret|client[ _-]?secret)\b)[\"']?\s*[:=]\s*"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;)\"'<>]+)"
    r"|(?i:\b[a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@"
    r"|\b(?:sk[-_]|pk_(?:live|test)_|gh[pousr]_|github_pat_|xox[baprs]-|"
    r"AKIA|ASIA|AIza|eyJ)[A-Za-z0-9_.-]{8,}"
    r"|\b(?=[A-Za-z0-9_+-]{32,}\b)(?=[A-Za-z0-9_+-]*\d)[A-Za-z0-9_+-]+\b"
)
_INTERNAL = re.compile(
    r"<\s*/?(?:system(?:_reminder|_instructions)?|developer(?:_instructions)?|"
    r"user_instructions|environment_context|permissions(?: instructions)?|"
    r"tool_result|tool_output|tool_response|terminal_output|"
    r"turn_aborted|subagent_notification)\b"
    r"|^\s*#\s*AGENTS(?:-[\w-]+)?\.md\b|^Message Type: (?:MESSAGE|FINAL_ANSWER)",
    re.I | re.M,
)
_ASYNC = re.compile(
    r"^\s*(?:\[(?:async[_ -])?(?:user[_ -])?(?:input|reply|response)[^\]\n]*\]"
    r"|<(?:async[_-])?user[_-](?:input|input_response|reply|response)\b"
    r"|(?:async(?:hronous)?\s+)?(?:the\s+)?user(?:\s+has)?\s+"
    r"(?:answered|replied|responded)\s+(?:to|with)\b"
    r"|user input (?:response|received)\b)",
    re.I,
)
_ASYNC_REPLY = re.compile(r"<\s*/?send_user_message_question_reply\b", re.I)


def _decode(value):
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value)
        except (ValueError, UnicodeError, RecursionError):
            return None
    return value


def _uuid(value):
    return value.lower() if isinstance(value, str) and _UUID.fullmatch(value) else ""


def title_pin(value):
    """Return a full UUID or the exact 29-character native UUIDv7 prefix."""
    if full := _uuid(value):
        return full
    if isinstance(value, str) and value.endswith("...") and _TITLE_PREFIX.fullmatch(value[:-3]):
        return value[:-3].lower()
    return ""


def _name(value):
    if not isinstance(value, str) or len(value) > 200:
        return ""
    return re.split(r"__|[./]", value)[-1].lower()


def _status(value):
    if not isinstance(value, str) or len(value) > 40:
        return ""
    value = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-z])(?=[A-Z])", "_", value)
    return value.lower().replace("-", "_").replace(" ", "_")


@contextmanager
def _directory(parts):
    """Walk from / with no symlink traversal, including CODEX_HOME ancestors."""
    fd = os.open("/", _IO_FLAGS | os.O_DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, _IO_FLAGS | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _directories(fd, width):
    with os.scandir(fd) as entries:
        for entry in entries:
            name = entry.name
            yield name if len(name) == width and name.isascii() and name.isdecimal() else None


def _uuid_days(pin):
    thread = uuid.UUID(pin.ljust(36, "0"))
    if thread.version != 7:
        return ()
    try:
        date = datetime.fromtimestamp((thread.int >> 80) / 1000, timezone.utc).date()
    except (ValueError, OverflowError, OSError):
        return ()
    return tuple(tuple((date + timedelta(days=offset)).isoformat().split("-"))
                 for offset in (0, -1, 1))


def _scan_day(fd, day, pin):
    with os.scandir(fd) as entries:
        for entry in entries:
            match = _ROLLOUT.fullmatch(entry.name)
            thread = match[1].lower() if match else ""
            yield ((*day, entry.name), thread) if thread.startswith(pin) else None


@dataclass(frozen=True)
class Answer:
    number: int
    question: str
    answer: str = ""


def _mapping(value):
    return value if isinstance(value, dict) else {}


def sanitize(value):
    value = _ANSI.sub("", value.replace("\r\n", "\n"))
    value = "".join(
        "\n" if char in "\n\u2028\u2029" else "    " if char == "\t" else char
        for char in value
        if char in "\n\t" or char == "\u200d" or not unicodedata.category(char).startswith("C")
    )
    return _SECRET.sub("[redacted]", value).strip()


def _visible(raw, limit):
    if not isinstance(raw, str):
        return ""
    text = sanitize(raw)
    if _INTERNAL.search(text) or _ASYNC_REPLY.search(text) or _ASYNC.match(text):
        return ""
    if text.startswith("{") and isinstance(_mapping(_decode(raw)).get("answers"), dict):
        return ""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _content(raw, allowed):
    if isinstance(raw, str):
        return raw
    if not isinstance(raw, list):
        return ""
    return "\n".join(
        part["text"] for part in raw
        if isinstance(part, dict) and isinstance(part.get("text"), str)
        and _status(part.get("type", "text")) in allowed
    )


class Turns:
    def __init__(self):
        self.rows = deque(maxlen=_HISTORY)
        self.number = 0
        self.last_user = None
        self.pending = ""
        self.turn = ""
        self.completed = False
        self.choices = {}
        self.input_calls = {}

    def _user(self, raw, source):
        question = _visible(raw, _QUESTION_LIMIT)
        if not question or not re.search(r"\w", question):
            return
        flattened = " ".join(question.split())
        if self.last_user and self.last_user[0] == flattened and source not in self.last_user[1]:
            self.last_user[1].add(source)
            return
        self.last_user = flattened, {source}
        matches = [key for key, choices in self.choices.items() if flattened.casefold() in choices]
        if len(matches) == 1:
            del self.choices[matches[0]]
            return
        self.number += 1
        self.rows.append(Answer(self.number, question))
        self.pending = ""
        self.completed = False

    def _input_choices(self, value, call_id=None):
        questions = _mapping(value).get("questions")
        if not isinstance(questions, list):
            return
        for question in questions[:_HISTORY]:
            question = _mapping(question)
            key = question.get("id") or question.get("title") or question.get("question")
            options = question.get("options")
            if not isinstance(key, str) or not isinstance(options, list):
                continue
            labels = {
                " ".join(text.split()).casefold()
                for option in options[:32]
                if (text := _visible(_mapping(option).get("label"), 150))
            }
            if labels:
                self.choices[key] = labels
                if isinstance(call_id, str):
                    self.input_calls.setdefault(call_id, set()).add(key)

    def _input_replied(self, payload):
        for key in _mapping(payload.get("answers")):
            self.choices.pop(key, None)

    def _agent(self, payload, raw):
        if payload.get("questions"):
            self._input_choices(payload)
        elif _status(payload.get("phase")) == "final_answer" and self.rows and not self.completed:
            if answer := _visible(raw, _ANSWER_LIMIT):
                self.pending = answer

    def _finish(self, payload, aborted):
        turn = payload.get("turn_id")
        if isinstance(turn, str) and self.turn and turn != self.turn:
            return
        if self.rows and not self.completed and not aborted:
            final = _visible(payload.get("last_agent_message"), _ANSWER_LIMIT) or self.pending
            if final:
                self.rows[-1] = Answer(self.rows[-1].number, self.rows[-1].question, final)
        self.completed = True
        self.pending = ""
        self.last_user = None
        self.choices.clear()
        self.input_calls.clear()

    def feed(self, kind, payload):
        item = _status(payload.get("type"))
        if kind == "event_msg":
            if item in {"task_started", "turn_started"}:
                turn = payload.get("turn_id")
                self.turn = turn if isinstance(turn, str) else ""
            elif item in {"task_complete", "turn_completed", "turn_aborted"}:
                self._finish(payload, item == "turn_aborted")
            elif item == "user_message":
                self._user(payload.get("message"), "event")
            elif item == "agent_message":
                self._agent(payload, payload.get("message"))
            elif item == "item_completed":
                self.feed("item", _mapping(payload.get("item")))
            elif item in {"request_user_input", "request_user_input_async"}:
                self._input_choices(payload)
            elif item in {"user_input_response", "user_input_reply", "async_user_input_response",
                          "request_user_input_response", "request_user_input_answered"}:
                self._input_replied(payload)
        elif kind == "item":
            if item == "user_message":
                self._user(_content(payload.get("content", payload.get("text")), {"text", "input_text"}), kind)
            elif item == "agent_message":
                self._agent(payload, _content(payload.get("content", payload.get("text")), {"text", "output_text"}))
            elif item == "mcp_tool_call" and _name(payload.get("name") or payload.get("tool")) in {
                "request_user_input", "request_user_input_async",
            }:
                self._input_choices(_decode(payload.get("arguments")))
                self._input_replied(_mapping(_decode(payload.get("result"))))
        elif kind == "response_item":
            if item == "message" and payload.get("role") == "user":
                self._user(_content(payload.get("content"), {"input_text"}), kind)
            elif item == "message" and payload.get("role") == "assistant":
                self._agent(payload, _content(payload.get("content"), {"output_text"}))
            elif item in {"function_call", "custom_tool_call"} and _name(payload.get("name")) in {
                "request_user_input", "request_user_input_async",
            }:
                self._input_choices(_decode(payload.get("arguments", payload.get("input"))),
                                    payload.get("call_id"))
            elif item in {"function_call_output", "custom_tool_call_output"}:
                call_id = payload.get("call_id")
                if isinstance(call_id, str):
                    for key in self.input_calls.pop(call_id, ()):
                        self.choices.pop(key, None)


class Reader:
    def __init__(self, root=None):
        if root is None:
            home = os.environ.get("CODEX_HOME") or Path.home() / ".codex"
            root = Path(home).expanduser() / "sessions"
        self.root = Path(os.path.abspath(root)).parts[1:]
        self.pin = ""
        self.relative = None
        self.scan = None
        self.match = None
        self.stamps = None
        self.revision = 0
        self._reset_stream()

    def _reset_stream(self):
        self.revision += 1
        self.turns = Turns()
        self.identity = None
        self.file_stamp = None
        self.offset = 0
        self.anchor = b""
        self.prefix = b""
        self.partial = b""
        self.dropping = False
        self.verified = False

    def _walk(self, fd, relative=()):
        if len(relative) == 3:
            yield from _scan_day(fd, relative, self.pin)
            return
        for name in _directories(fd, 4 if not relative else 2):
            yield None
            if name is None:
                continue
            try:
                child = os.open(name, _IO_FLAGS | os.O_DIRECTORY, dir_fd=fd)
            except OSError as error:
                if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    continue
                raise
            try:
                yield from self._walk(child, (*relative, name))
            finally:
                os.close(child)

    def _entries(self, days):
        for day in days or ((),):
            try:
                with _directory((*self.root, *day)) as fd:
                    if day:
                        yield from _scan_day(fd, day, self.pin)
                    else:
                        yield from self._walk(fd)
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    raise

    def _stamps(self, days):
        stamps = []
        for day in days:
            try:
                with _directory((*self.root, *day)) as fd:
                    info = os.fstat(fd)
                    stamps.append((info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
            except OSError as error:
                stamps.append(error.errno)
        return tuple(stamps)

    def close(self):
        if self.scan is not None:
            self.scan.close()
            self.scan = None

    def snapshot(self, title):
        pin = title_pin(title)
        if pin != self.pin:
            self.close()
            self.pin = pin
            self.relative = self.match = self.stamps = None
            self._reset_stream()
        if not pin:
            return self.revision, ()
        days = _uuid_days(pin)
        stamps = self._stamps(days)
        if stamps != self.stamps or (not days and self.scan is None):
            self.close()
            self.stamps = stamps
            self.match = None
            self.scan = self._entries(days)
        if self.scan is not None:
            try:
                for _ in range(_SCAN_STEPS):
                    match = next(self.scan)
                    if match is not None:
                        if self.match is not None:
                            self.close()
                            self.match = None
                            break
                        self.match = match
                else:
                    return self.revision, ()
            except StopIteration:
                self.close()
                if self._stamps(days) != stamps:
                    self.stamps = self.match = None
            except OSError:
                self.close()
                self.match = None
        if self.relative != self.match:
            self.relative = self.match
            self._reset_stream()
        if self.relative is not None:
            self._tail()
        return self.revision, tuple(self.turns.rows) if self.verified else ()

    def _tail(self):
        relative, thread = self.relative
        *day, name = relative
        try:
            with _directory((*self.root, *day)) as directory:
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError
                fd = os.open(name, _IO_FLAGS | os.O_NONBLOCK, dir_fd=directory)
                try:
                    opened = os.fstat(fd)
                    if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                            or (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino)):
                        raise ValueError
                    self._read(fd, opened, thread)
                finally:
                    os.close(fd)
        except (OSError, ValueError):
            if self.identity is not None:
                self._reset_stream()

    def _read(self, fd, info, thread):
        identity = info.st_dev, info.st_ino
        stamp = info.st_size, info.st_mtime_ns, info.st_ctime_ns
        rewritten = (self.file_stamp is not None and stamp[0] == self.file_stamp[0]
                     and stamp != self.file_stamp)
        if (identity != self.identity or info.st_size < self.offset
                or rewritten
                or os.pread(fd, len(self.prefix), 0) != self.prefix
                or os.pread(fd, len(self.anchor), self.offset - len(self.anchor)) != self.anchor):
            self._reset_stream()
            self.identity = identity
        self.file_stamp = stamp
        budget = min(_READ_BUDGET, info.st_size - self.offset)
        deadline = time.monotonic() + _POLL_SECONDS
        while budget > 0 and time.monotonic() < deadline:
            chunk = os.pread(fd, min(_READ_SIZE, budget), self.offset)
            if not chunk:
                break
            consumed = self._consume(chunk, thread, deadline)
            self.offset += consumed
            budget -= consumed
            self.prefix = (self.prefix + chunk[:min(256, consumed)])[:256]
            self.anchor = (self.anchor + chunk[max(0, consumed - 256):consumed])[-256:]

    def _consume(self, chunk, thread, deadline):
        start = 0
        lines = 0
        while start < len(chunk):
            end = chunk.find(b"\n", start)
            size = (len(chunk) if end < 0 else end) - start
            if not self.dropping and len(self.partial) + size <= _MAX_LINE:
                line = self.partial + chunk[start:start + size]
                if end < 0:
                    self.partial = line
                else:
                    self._line(line, thread)
            else:
                if not self.verified:
                    raise ValueError
                self.partial = b""
                self.dropping = end < 0
            if end < 0:
                return len(chunk)
            self.partial = b""
            start = end + 1
            lines += 1
            if lines % 64 == 0 and time.monotonic() >= deadline:
                break
        return start

    def _line(self, line, thread):
        if not line.strip():
            return
        entry = _mapping(_decode(line))
        kind = entry.get("type")
        payload = _mapping(entry.get("payload"))
        if not self.verified or kind == "session_meta":
            if kind != "session_meta" or _uuid(payload.get("id")) != thread:
                raise ValueError
            self.verified = True
        else:
            self.turns.feed(kind, payload)
