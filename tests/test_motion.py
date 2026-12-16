import io
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_my_answers import sidebar


class MotionTests(unittest.TestCase):
    def test_idle_accent_is_confined_to_unread_separator(self):
        side = sidebar.Sidebar()
        side.update(1, (sidebar.Answer(1, "A wide 🗺️ question", "e\u0301 and 🧭"),))
        for width, cell in ((20, "\x1b[1;12H"), (9, "\x1b[1;3H")):
            original = side.render(width, 5, styled=True)
            screen = sidebar.Screen()
            screen.draw(original, width, 5)
            first = screen.animate(0)
            self.assertTrue(first.startswith(cell))
            self.assertEqual(screen.animate(0), "")
            self.assertNotEqual(first, screen.animate(2))
            self.assertEqual(screen.previous, original)
            self.assertEqual(screen.draw(original, width, 5), "")

    def test_motion_interleaves_with_split_arrow_and_escape(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                tick = 0.0
                writes, focus = [], []
                inputs = [(0.0625, b"\x1b"), (0.09375, b"[B"), (0.3125, b"\x1b"), (1.0625, b"")]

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

                side = sidebar.Sidebar()
                side.render = Mock(wraps=side.render)
                reader, tmux = Mock(), Mock()
                reader.snapshot.return_value = (1, (sidebar.Answer(1, "First", "One"),
                                                    sidebar.Answer(2, "Second", "Two")))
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
                self.assertEqual(reader.snapshot.call_count, 3)
                self.assertEqual(side.render.call_count, 2)
                self.assertEqual(side.selected, 1)
                self.assertEqual(focus, [0.3125 + 0.045])
                self.assertTrue(any(when == 0.09375 and "› ● First" in output for when, output in writes))
                self.assertTrue(all("\x1b[2J" not in output for _, output in writes))
                accents = [when for when, output in writes if "\x1b[1;12H" in output]
                if enabled:
                    self.assertGreaterEqual(len(accents), 7)
                    self.assertTrue(all(b - a >= 0.125 for a, b in zip(accents, accents[1:])))
                else:
                    self.assertEqual(accents, [])
