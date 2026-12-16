---
name: answer-index
description: Build a question and answer index for the current conversation when the user asks to revisit earlier replies.
---

Pair each substantive user question with the final answer it received. Skip tool traffic, setup instructions and interim updates. Keep the newest question first. Mark unanswered questions clearly. If a later turn corrected an answer, mention the correction.

Use information already available to the user in this conversation. Do not scan other sessions or open local history to fill gaps. If the user asks for the live terminal panel, explain that the separate command is `codex-my-answers` and point to [the setup guide](https://github.com/Aragorn2046/codex-my-answers). Never start a nested interactive client inside a tool call.
