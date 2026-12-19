# Codex My Answers

A Codex CLI sidebar for reviewing questions, replies and unread answers in the current session.

Find an answer without scrolling past every command in a long terminal session. Expand a question to read its reply while keeping the prompt open.

```text
My answers · 2 unread · 1 waiting
› ● Why does a prism split white light? [Hide]
    Each color bends by a slightly different a
──────────────────────────────────────────────
  ● Why do shadows change length?       [Hide]
    When the Sun is low, an object casts a lon
──────────────────────────────────────────────
  ? What makes a sundial work?          [Hide]
    Waiting for Codex to answer
──────────────────────────────────────────────
[Seen all] e Open  d Hide  Esc Codex

My answers · 1 unread · 1 waiting
Question                                [Hide]
Why does a prism split white light?
──────────────────────────────────────────────
Answer
Each color bends by a slightly different
amount.

The colors spread out as they leave the prism.

[Seen all] e Close  Esc Codex
```

My Answers separates unread replies from questions still waiting for an answer. Colored markers and dividers make long lists easier to scan.

## Install the terminal tool

Use Python 3.11 or later, modern tmux and a signed-in Codex CLI on macOS or Linux. Install with [pipx](https://pipx.pypa.io/) from the tagged source.

```sh
pipx install git+https://github.com/Aragorn2046/codex-my-answers.git@v0.3.0
codex-my-answers --demo
codex-my-answers
```

The offline demo uses fictional data. To resume an existing conversation, run `codex-my-answers resume`. Use one companion at a time.

Click an answer to read it. Hide dismisses the card and Undo brings it back. F7 focuses the sidebar, F9 toggles it and Esc returns to Codex.

## Optional Codex skill

This companion skill works inside chat. Start the terminal command above for the live interface.

```sh
codex plugin marketplace add Aragorn2046/codex-flightdeck
codex plugin add codex-my-answers@codex-terminal-tools
```

In a new conversation, try `$answer-index`. Build a question and answer index for the current conversation when the user asks to revisit earlier replies.

## Privacy and compatibility

The panel reads local data for the current thread. Anyone who can see your screen may see conversation content. Your normal Codex account settings still apply. The tool adds no telemetry. Session records and terminal behavior can change between Codex releases. Some information appears only after the first turn.

Launch `codex` directly for the standard interface. Run `pipx uninstall codex-my-answers` to remove the terminal command.

## Run from source

```sh
git clone https://github.com/Aragorn2046/codex-my-answers.git
cd codex-my-answers
python3 -m unittest discover -s tests
python3 -m codex_my_answers --demo
```

The interface takes inspiration from the Flightdeck, My Answers, Human in the Loop and Deck interfaces for Claude Code. The Codex implementation runs separately and needs no Claude installation.

## Related projects

- [Codex Flightdeck](https://github.com/Aragorn2046/codex-flightdeck)
- [Codex My Answers](https://github.com/Aragorn2046/codex-my-answers)
- [Codex My Tasks](https://github.com/Aragorn2046/codex-my-tasks)
- [Codex Usage Deck](https://github.com/Aragorn2046/codex-usage-deck)
- [Codex Tabs](https://github.com/Aragorn2046/codex-tabs)
- [Codex History](https://github.com/Aragorn2046/codex-history)

Independent community software for Codex CLI. MIT licensed. See [LICENSE](LICENSE).
