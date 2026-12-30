# Parallel work in HoloStark

For complex TTS tasks, use up to three subagents for independent work. Assign
separate files to each writer. Use `audio-evaluator` for listening and voice
comparisons, `experimenter` for benchmark design and analysis, and `engineer`
for implementation as needed. The primary agent checks the combined result.

Only the primary agent starts or stops GPU workloads, including training,
synthesis, GPU-backed evaluation and requests that trigger them. Subagents
can inspect existing artifacts and run CPU checks within their assignments.

## Adding a project agent

For a new local integration, follow [the agent guide](docs/agents.md#your-first-agent).
Start with `uv run --locked holostark-agent list` and use `new ID --run CHANNEL`
for an unused ID. The `--template telegram` option includes sample posts.
Implement the user's checks in `agents/ID/agent.py` and keep API clients beside
it. Use relative imports. The SDK handles the board and lifecycle.

Keep credentials and provider data local. Test with sample input first.
Report which calls actually reached the provider. Only the Telegram sample
has a built-in offline mode. A custom `run` executes the user's code even
without `--publish`.
