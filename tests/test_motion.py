import io
import os
import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_my_answers import sidebar

STYLE = re.compile(r"\x1b\[[0-9;]*m")
HEADER = "\x1b[1;1H\x1b[2K"


class MotionTests(unittest.TestCase):
    def test_status_colors_and_dividers_keep_cell_and_hit_positions(self):
        side = sidebar.Sidebar()
        side.update(1, (
            sidebar.Answer(1, "Read e\u0301", "Yes"),
            sidebar.Answer(2, "Waiting 山 👩‍💻?"),
            sidebar.Answer(3, "Unread 🧭?", "Yes"),
        ))
        side.key("m", 10, 1)
        for width in (1, 12, 38):
            with self.subTest(width=width):
                plain = side.render(width, 12)
                hits = side.hits
                styled = side.render(width, 12, styled=True)
                self.assertEqual(plain, [STYLE.sub("", line) for line in styled])
                self.assertTrue(all(sidebar.cell_width(line) <= width for line in plain))
                self.assertEqual(side.hits, hits)
        self.assertIn("1 unread · 1 waiting", plain[0])
        self.assertIn("\x1b[7;38;5;81m› ● Unread", styled[1])
        self.assertIn("\x1b[38;5;221m?\x1b[0m Waiting", styled[4])
        self.assertIn("\x1b[38;5;250m○\x1b[0m Read", styled[7])
        self.assertIn("──", styled[3])
        self.assertIsNone(side.hit(1, 4))
        self.assertEqual(side.hit(38, 5).action, "hide")
        for phase in range(len(sidebar.ACCENT_COLORS)):
            frame = side.render(38, 12, styled=True, phase=phase)
            self.assertIn("\x1b[1;36m · 1 unread\x1b[0m", frame[0])
            self.assertEqual(frame[1:], styled[1:])

    def test_idle_accent_is_confined_to_unread_header(self):
        side = sidebar.Sidebar()
        side.update(1, (sidebar.Answer(1, "A wide 🗺️ question", "e\u0301 and 🧭"),))
        for width in (20, 9):
            with self.subTest(width=width):
                original = side.render(width, 5, styled=True)
                hits = side.hits
                screen = sidebar.Screen()
                screen.draw(original, width, 5)
                updates = []
                for phase in range(len(sidebar.ACCENT_COLORS)):
                    frame = side.render(width, 5, styled=True, phase=phase)
                    self.assertEqual(frame[1:], original[1:])
                    self.assertEqual(STYLE.sub("", frame[0]), STYLE.sub("", original[0]))
                    self.assertTrue(all(sidebar.cell_width(STYLE.sub("", line)) <= width
                                        for line in frame))
                    self.assertEqual(side.hits, hits)
                    self.assertEqual(len(frame), 5)
                    update = screen.draw(frame, width, 5)
                    self.assertEqual(update, HEADER + frame[0])
                    updates.append(update)
                    self.assertEqual(screen.previous, frame)
                    self.assertEqual(screen.draw(frame, width, 5), "")
                self.assertGreaterEqual(len(set(updates)), 3)

        side.key("m", 3)
        seen = side.render(24, 5, styled=True)
        self.assertIn("0 unread", seen[0])
        for phase in range(len(sidebar.ACCENT_COLORS)):
            self.assertEqual(side.render(24, 5, styled=True, phase=phase), seen)

    def test_motion_interleaves_with_split_arrow_and_escape(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                tick = 0.0
                writes, focus, polls = [], [], []
                inputs = [(0.0625, b"\x1b"), (0.09375, b"[B"), (0.3125, b"\x1b"), (2.0625, b"")]

                def wait(fds, _, __, delay):
                    nonlocal tick
                    if inputs[0][0] <= tick + delay:
                        tick = inputs[0][0]
                        return fds, [], []
                    tick += delay
                    return [], [], []

                def call(action, *_):
                    if action == "select-pane":
                        focus.append(tick)
                    return "pane"

                def snapshot(title):
                    polls.append((tick, title))
                    return 1, (sidebar.Answer(1, "First", "One"),
                               sidebar.Answer(2, "Second", "Two"))

                side = sidebar.Sidebar()
                side.key = Mock(wraps=side.key)
                reader, tmux = Mock(), Mock()
                reader.snapshot.side_effect = snapshot
                tmux.call.side_effect = call
                stdout = Mock(spec=io.TextIOBase)
                stdout.write.side_effect = lambda value: writes.append((tick, value))
                terminal = SimpleNamespace(
                    environ={} if enabled else {"CODEX_DECK_MOTION": "0"},
                    get_terminal_size=lambda _: os.terminal_size((40, 8)),
                    read=lambda *_: inputs.pop(0)[1],
                )
                with patch.multiple(sidebar, os=terminal, sys=SimpleNamespace(stdin=Mock(), stdout=stdout),
                                    time=SimpleNamespace(monotonic=lambda: tick),
                                    select=SimpleNamespace(select=wait), termios=Mock(), tty=Mock(),
                                    Reader=Mock(return_value=reader), Sidebar=Mock(return_value=side)):
                    self.assertEqual(sidebar.run(tmux, "%1"), 0)
                self.assertEqual(polls, [(n / 2, "pane") for n in range(5)])
                reader.close.assert_called_once()
                side.key.assert_called_once_with("down", 6)
                self.assertEqual(side.selected, 1)
                self.assertEqual(focus, [0.3125 + 0.045])
                self.assertTrue(any(when == 0.09375 and "› ● First" in output for when, output in writes))
                self.assertEqual(sum(output.count("\x1b[2J") for _, output in writes), 1)
                headers = [(when, output) for when, output in writes if HEADER in output]
                self.assertEqual(headers[0][0], 0)
                if enabled:
                    self.assertEqual(len(headers), 6)
                    for (when, output), phase in zip(headers[1:], (1, 2, 3, 4, 6)):
                        self.assertAlmostEqual(when, phase * sidebar.MOTION_INTERVAL)
                        self.assertEqual(STYLE.sub("", output), HEADER +
                                         "My answers · 2 unread")
                    self.assertGreaterEqual(len({output for _, output in headers[1:]}), 3)
                else:
                    self.assertEqual(len(headers), 1)
                    self.assertIn("\x1b[1;36mMy answers · 2 unread", headers[0][1])
