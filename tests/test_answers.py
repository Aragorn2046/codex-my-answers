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
from codex_my_answers.sidebar import Keys, Sidebar, cell_width, demo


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
