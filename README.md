# Codex My Answers

A Codex CLI sidebar for reviewing questions, replies and unread answers in the current session.

Find an answer without scrolling past every command in a long terminal session. Expand a question to read its reply while keeping the prompt open.

```text
My answers · 1 unread
Question
Why does a prism split white light?

Answer
Each color bends by a slightly different
amount.

The colors spread out as they leave the prism.

↑↓ Scroll  e Close  Esc Codex
```

## Try it locally

Use macOS or Linux with Python 3.11+, a recent tmux and an installed, signed-in Codex CLI. Run the demo before starting a live session. It uses fictional data.

```sh
git clone https://github.com/Aragorn2046/codex-my-answers.git
cd codex-my-answers
python3 -m codex_my_answers --demo
```

## Install and launch

From the repository directory, install the command with [pipx](https://pipx.pypa.io/).

```sh
pipx install .
codex-my-answers
```

Run `codex-my-answers resume` to return to a conversation. Use `--help` for the available options. Start with a wide terminal and use one companion at a time.

F7 focuses the sidebar. Use the arrow keys to select a reply and Enter to expand it. F9 toggles the sidebar. Esc returns to Codex.

## Motion

The live terminal animates its highlights. To reduce motion, set `CODEX_DECK_MOTION=0` before launch. The offline demo stays still so you can inspect the layout.

## Optional Codex skill

The GitHub marketplace includes a companion skill for use inside a chat. Installing the skill leaves your terminal layout unchanged. Start the live panel with `codex-my-answers`.

```sh
codex plugin marketplace add Aragorn2046/codex-flightdeck
codex plugin add codex-my-answers@codex-terminal-tools
```

In a new conversation, try `$answer-index`. Build a question and answer index for the current conversation when the user asks to revisit earlier replies.

## Data and limits

The companion runs locally. It reads the active session and displays data in your terminal. Anyone who can see that terminal may see conversation content. Use care with screen sharing. Your normal Codex account and network settings still apply.

Codex can change its status format and session records between releases. If the panel has no data, check the terminal width and the active session. Launch `codex` directly to use the standard interface.

## Development

```sh
python3 -m unittest discover -s tests
```

Remove the command with `pipx uninstall codex-my-answers`.

## Credits

The interface takes inspiration from the Flightdeck, My Answers, Human in the Loop and Deck interfaces for Claude Code. The Codex implementation runs separately and needs no Claude installation.

## Related projects

- [Codex Flightdeck](https://github.com/Aragorn2046/codex-flightdeck)
- [Codex My Answers](https://github.com/Aragorn2046/codex-my-answers)
- [Codex My Tasks](https://github.com/Aragorn2046/codex-my-tasks)
- [Codex Usage Deck](https://github.com/Aragorn2046/codex-usage-deck)

Independent community software for Codex CLI. MIT licensed. See [LICENSE](LICENSE).
