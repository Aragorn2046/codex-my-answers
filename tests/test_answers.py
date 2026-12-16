import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

from codex_my_answers import launch
from codex_my_answers.session import Answer, Reader, Turns, title_pin
from codex_my_answers.sidebar import Keys, Mouse, Sidebar, cell_width, demo, run


def entry(kind, **payload):
    return json.dumps({"type": kind, "payload": payload}) + "\n"


def event(kind, **payload):
    return entry("event_msg", type=kind, **payload)


def item(role, text, **kwargs):
    part = "input_text" if role == "user" else "output_text"
    return entry("response_item", type="message", role=role,
                 content=[{"type": part, "text": text}], **kwargs)


class SessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.day = self.root / "1970" / "01" / "02"
        self.day.mkdir(parents=True)
        self.thread = str(uuid.UUID(int=(86400000 << 80) | (7 << 76) | (2 << 62) | 1))
        self.path = self.path_for(self.thread)
        self.reader = Reader(self.root)
        self.addCleanup(self.reader.close)

    def path_for(self, thread, time="00-00-00"):
        return self.day / f"rollout-1970-01-02T{time}-{thread}.jsonl"

    def read(self, title=None):
        return self.reader.snapshot(self.thread if title is None else title)[1]

    def test_exact_title_and_unique_prefix(self):
        self.path.write_text(entry("session_meta", id=self.thread) + event("user_message", message="Question?"))
        self.assertEqual(self.read(), (Answer(1, "Question?"),))
        prefix = self.thread[:29] + "..."
        self.assertEqual(self.read(prefix), (Answer(1, "Question?"),))
        self.assertFalse(title_pin(self.thread + " other"))
        self.assertFalse(self.read(self.thread + " "))
        collision = str(uuid.UUID(int=uuid.UUID(self.thread).int + 1))
        self.path_for(collision).write_text(entry("session_meta", id=collision))
        self.assertFalse(self.read(prefix))
        self.assertEqual(self.read(), (Answer(1, "Question?"),))
        self.path_for(self.thread, "00-00-01").write_text(entry("session_meta", id=self.thread))
        self.assertFalse(self.read())

    def test_non_v7_ambiguity(self):
        thread = str(uuid.UUID(int=(4 << 76) | (2 << 62)))
        self.path_for(thread).write_text(entry("session_meta", id=thread) + event("user_message", message="Other?"))
        self.assertEqual(self.read(thread), (Answer(1, "Other?"),))
        self.path_for(thread, "00-00-01").write_text(entry("session_meta", id=thread))
        self.assertFalse(self.read(thread))

    def test_metadata_and_symlink_are_checked(self):
        other = self.day / "unrelated.jsonl"
        other.write_text(entry("session_meta", id=self.thread) + event("user_message", message="Hidden"))
        self.path.symlink_to(other)
        self.assertFalse(self.read())
        self.path.unlink()
        self.path.write_text(entry("session_meta", id="wrong") + event("user_message", message="Hidden"))
        self.assertFalse(self.read())
        self.path.write_text(other.read_text())
        self.assertEqual(self.read(), (Answer(1, "Hidden"),))

    def test_incremental_transcript_and_replacement(self):
        question = "Which color?\n\nGive a reason."
        long_text = "A long paragraph. " * 800
        answer = "\x1b[31mBlue.\x1b[0m\n\n" + long_text.strip()
        source = (entry("session_meta", id=self.thread)
                  + item("user", question)
                  + event("user_message", message=question)
                  + item("developer", "Hidden instructions")
                  + entry("response_item", type="function_call", arguments="Hidden tool")
                  + item("assistant", "Hidden commentary", phase="commentary")
                  + item("user", "<send_user_message_question_reply>[]</send_user_message_question_reply>")
                  + item("assistant", answer, phase="final_answer"))
        finish = event("task_complete")
        self.path.write_text(source + finish[:-1])
        self.assertEqual(self.read(), (Answer(1, question),))
        with self.path.open("a") as stream:
            stream.write("\n")
        self.assertEqual(self.read(), (Answer(1, question, "Blue.\n\n" + long_text.strip()),))
        replacement = self.day / "new.jsonl"
        replacement.write_text(entry("session_meta", id=self.thread) + event("user_message", message="New?"))
        replacement.replace(self.path)
        self.assertEqual(self.read(), (Answer(1, "New?"),))

    def test_abort_discards_pending_final_and_next_turn_pairs(self):
        turns = Turns()
        for data in (
            {"type": "user_message", "message": "First?"},
            {"type": "agent_message", "phase": "final_answer", "message": "Discard."},
            {"type": "turn_aborted"},
            {"type": "user_message", "message": "Second?"},
            {"type": "task_complete", "last_agent_message": "\x1b]0;Hidden\x07Second answer."},
        ):
            turns.feed("event_msg", data)
        self.assertEqual(tuple(turns.rows), (Answer(1, "First?"), Answer(2, "Second?", "Second answer.")))

    def test_input_replies_do_not_replace_the_question(self):
        turns = Turns()
        turns.feed("event_msg", {"type": "user_message", "message": "Estimate the distance."})
        turns.feed("response_item", {
            "type": "function_call", "name": "request_user_input", "call_id": "sample-call",
            "arguments": json.dumps({"questions": [{"id": "units", "options": [{"label": "Meters"}]}]}),
        })
        turns.feed("event_msg", {"type": "user_message", "message": "Meters"})
        turns.feed("response_item", {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "Meters"}],
        })
        turns.feed("response_item", {"type": "function_call_output", "call_id": "sample-call"})
        turns.feed("event_msg", {"type": "user_message", "message": '{"answers":{"units":"Meters"}}'})
        turns.feed("event_msg", {"type": "task_complete", "last_agent_message": "About two meters."})
        self.assertEqual(tuple(turns.rows), (Answer(1, "Estimate the distance.", "About two meters."),))


class SidebarTests(unittest.TestCase):
    def test_unread_navigation_and_detail_scroll(self):
        side = Sidebar()
        side.update(1, (Answer(1, "Old?", "Yes"), Answer(2, "New?", "Line\n\n" * 20)))
        self.assertIn("2 unread", side.render(40, 8)[0])
        side.key("down", 6)
        side.key("m", 6)
        side.key("up", 6)
        side.key("open", 6)
        self.assertIn("0 unread", side.render(40, 8)[0])
        side.key("pagedown", 6)
        side.render(40, 8)
        self.assertEqual(side.offset, 6)
        side.update(2, (Answer(1, "Different thread?", "Yes"),))
        self.assertIn("1 unread", side.render(40, 8)[0])

    def test_split_keyboard_input_and_bracketed_paste(self):
        keys = Keys()
        self.assertEqual(keys.feed(b"\x1b[", 1), [])
        self.assertEqual(keys.feed(b"Bjke\rm", 1.01), ["down", "down", "up", "open", "open", "m"])
        self.assertEqual(keys.feed(b"\x1b[200~jm\x1b[20", 2), [])
        self.assertEqual(keys.feed(b"1~e", 2.01), ["open"])
        self.assertEqual(keys.feed(b"\x1b", 3), [])
        self.assertEqual(keys.feed(b"", 3.06), ["escape"])

    def test_mouse_reports_and_pasted_controls(self):
        keys = Keys()
        self.assertEqual(keys.feed(b"\x1b[<0;22;", 1), [])
        self.assertEqual(keys.feed(b"4M\x1b[<0;22;4m\x1b[<65;4;3M", 1.1),
                         [Mouse("press", 22, 4), Mouse("release", 22, 4),
                          Mouse("wheeldown", 4, 3)])
        self.assertEqual(keys.feed(b"\x1b[<32;22;4M\x1b[<64;4;3M", 2),
                         [Mouse("cancel"), Mouse("wheelup", 4, 3)])
        self.assertEqual(keys.feed(b"\x1b[200~duM\x1b[<0;22;4M\x1b[201~duM", 3),
                         ["hide", "undo", "seen_all"])

    def test_dismiss_undo_and_seen_state_follow_the_pinned_revision(self):
        side = Sidebar()
        rows = (Answer(1, "First?", "Yes"), Answer(2, "Second?", "No"), Answer(3, "Third?"))
        side.update(1, rows)
        self.assertIn("2 unread", side.render(38, 12)[0])
        side.key("hide", 10, 2)
        side.key("hide", 10, 3)
        side.update(1, rows)
        self.assertIn("1 unread", side.render(38, 12)[0])
        self.assertEqual([row.number for row in side.visible_rows()], [1])
        side.key("seen_all", 10)
        side.key("undo", 10)
        self.assertEqual(side.selected, 3)
        side.key("undo", 10)
        self.assertEqual(side.selected, 2)
        self.assertIn("0 unread", side.render(38, 12)[0])
        side.update(1, (*rows[:2], Answer(3, "Third?", "Yes")))
        self.assertIn("1 unread", side.render(38, 12)[0])
        side.key("hide", 10)
        side.update(2, rows)
        self.assertIn("2 unread", side.render(38, 12)[0])
        self.assertEqual(len(side.visible_rows()), 3)

    def test_wheel_scrolls_list_and_detail_and_keeps_hit_targets_in_view(self):
        side = Sidebar()
        side.update(1, tuple(Answer(n, f"Question {n}?", "Line\n" * 20) for n in range(1, 7)))
        side.render(32, 7)
        self.assertEqual(side.hit(1, 2).target, 6)
        side.key("wheeldown", 5)
        frame = side.render(32, 7)
        self.assertEqual(side.offset, 3)
        self.assertIn("Question 5?", frame[1])
        self.assertEqual(side.hit(32, 2).action, "hide")
        self.assertEqual(side.hit(1, 3).target, 5)
        side.key("open", 5, 5)
        self.assertIn("Question 5?", side.render(32, 7)[2])
        side.key("wheeldown", 5)
        self.assertEqual(side.render(32, 7)[1], "Answer")
        side.key("open", 5, 5)
        self.assertIn("Question 5?", side.render(32, 7)[1])

    def test_terminal_mouse_hides_and_undoes_and_escape_returns_focus(self):
        incoming = (
            b"\x1b[<0;32;2m",                     # Release without a press.
            b"\x1b[<0;32;2M\x1b[<0;32;2m",       # Hide.
            b"\x1b[<0;2;8M\x1b[<0;2;8m",         # Undo.
            b"\x1b[<0;2;2M\x1b[<0;2;2m",         # Expand.
            b"\x1b", b"",                        # Esc, then terminal EOF.
        )
        tmux = Mock()
        tmux.call.return_value = "synthetic title"
        stdin, stdout = Mock(), Mock()
        stdin.fileno.return_value = 7
        stdout.fileno.return_value = 8
        with (patch.dict(os.environ, {"CODEX_DECK_MOTION": "0"}),
              patch("codex_my_answers.sidebar.Reader") as reader,
              patch("sys.stdin", stdin), patch("sys.stdout", stdout),
              patch("termios.tcgetattr"), patch("termios.tcsetattr"), patch("tty.setraw"),
              patch("os.get_terminal_size", return_value=os.terminal_size((32, 8))),
              patch("time.monotonic", side_effect=iter(range(100))),
              patch("select.select", side_effect=[([7], [], [])] * 5 + [([], [], []), ([7], [], [])]),
              patch("os.read", side_effect=incoming)):
            reader.return_value.snapshot.return_value = (1, (Answer(1, "A question?", "An answer."),))
            self.assertEqual(run(tmux, "%0"), 0)
        screen = "".join(call.args[0] for call in stdout.write.call_args_list)
        self.assertIn("All answers hidden.", screen)
        self.assertIn("[Undo]", screen)
        self.assertIn("Question", screen)
        self.assertNotIn("\x1b[1;38;5;", screen)
        self.assertIn("\x1b[?1006h", screen)
        self.assertIn("\x1b[?1006l", screen)
        tmux.call.assert_any_call("select-pane", "-t", "%0")

    def test_animation_only_changes_the_accent(self):
        side = Sidebar()
        side.update(1, (Answer(1, "Question?", "Answer."),))
        first = side.render(32, 8, styled=True, phase=0)
        hits = side.hits
        second = side.render(32, 8, styled=True, phase=2)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(first[1:], second[1:])
        self.assertEqual(hits, side.hits)

    def test_demo_uses_sidebar_and_fits(self):
        rendered = demo()
        self.assertIn("2 unread", rendered)
        self.assertIn("1 unread", rendered)
        self.assertIn("The colors spread out", rendered)
        self.assertTrue(all(cell_width(line) <= 46 for line in rendered.splitlines()))


class LaunchTests(unittest.TestCase):
    def test_routes_machine_commands_and_native_help_directly(self):
        for args in (["exec", "--json"], ["-p", "profile", "mcp"], ["resume", "--help"],
                     ["--config=model='example'", "completion", "bash"], ["--unknown"]):
            self.assertFalse(launch.interactive_arguments(args), args)
        for args in ([], ["-m", "example", "Explain rainbows"], ["resume", "--last"],
                     ["--profile=sample", "resume", "fictional-session", "Continue"],
                     ["--", "--a literal prompt"]):
            self.assertTrue(launch.interactive_arguments(args), args)

    def test_native_config_defaults_and_overrides(self):
        command = launch.native_command("codex", ["resume", "--last"])
        self.assertEqual(command.count("-c"), 2)
        self.assertEqual(command[2].count("model-with-reasoning"), 1)
        self.assertNotIn('"model-name"', command[2])
        for arg in ("--config=tui.status_line=[]", '-c"tui".status_line=[]'):
            self.assertNotIn(launch.STATUS, launch.native_command("codex", [arg]))
        self.assertEqual(launch.native_command("codex", ["-c", "tui={}"]),
                         ["codex", "-c", "tui={}"])

    def test_demo_is_offline_and_missing_codex_is_an_error(self):
        with patch("shutil.which", side_effect=AssertionError), patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(launch.main(["--demo"]), 0)
        with patch("shutil.which", return_value=None), patch("sys.stderr", new=io.StringIO()) as errors:
            self.assertEqual(launch.main([]), 127)
            self.assertIn("PATH", errors.getvalue())

    def test_disabled_wrapper_passes_original_argv(self):
        with (patch.dict(os.environ, {launch.ENABLE: "0"}, clear=True),
              patch("shutil.which", side_effect=["codex", None]),
              patch("os.execve", side_effect=OSError) as execute,
              patch("sys.stderr", new=io.StringIO())):
            self.assertEqual(launch.main(["resume", "--last"]), 126)
        self.assertEqual(execute.call_args.args[1][1:], ["resume", "--last"])

    def test_interactive_resume_passes_literal_arguments_to_private_socket_launcher(self):
        args = ["resume", "00000000-0000-4000-8000-000000000001", "A '$note'\nwith `marks`"]

        def verify(tmux, size, command):
            self.assertEqual(size, os.terminal_size((100, 30)))
            self.assertEqual(command[-len(args):], args)
            self.assertEqual(tmux.directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(tmux.command[1:3], ["-S", str(tmux.directory / "tm")])
            self.assertNotIn(args[-1], tmux.helper_args("pane"))
            return 0

        with (patch.dict(os.environ, {"TMPDIR": tempfile.gettempdir()}, clear=True),
              patch("shutil.which", side_effect=lambda name: name if name != "codex-my-answers" else None),
              patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
              patch("sys.stdout.fileno", return_value=8),
              patch("os.get_terminal_size", return_value=os.terminal_size((100, 30))),
              patch("signal.signal"), patch.object(launch, "serve", side_effect=verify) as serve):
            self.assertEqual(launch.main(args), 0)
        serve.assert_called_once()

    def test_toggle_preserves_sidebar_and_returns_focus_to_codex(self):
        tmux = Mock()
        tmux.call.side_effect = ["%0|%1|0|0|100|30", "%0\n%1", "", "", ""]
        launch.layout(tmux, "toggle")
        self.assertEqual(
            [call.args for call in tmux.call.call_args_list[-3:]],
            [("set-option", "-g", "@cma_hidden", "1"), ("select-pane", "-t", "%0"),
             ("resize-pane", "-Z", "-t", "%0")],
        )
        tmux.reset_mock()
        tmux.call.side_effect = ["%0|%1|1|1|100|30", "%0\n%1", "", "", ""]
        launch.layout(tmux, "focus")
        self.assertEqual(tmux.call.call_args.args, ("select-pane", "-t", "%1"))
