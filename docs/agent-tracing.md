# Follow a team of agents

A project can have several channels. Each channel can have multiple agents, and the same agent can work on two tasks at once. The board keeps those executions separate. This guide uses a synthetic search project with a lead and four child agents.

## Connect a source

1. Start the [interactive workspace service](agents.md#start-a-workspace) or the [direct RethinkDB adapter](workspace.md#local-rethinkdb). Both accept the same activity and trace events. Keep the adapters in separate databases.
2. Open **Screen → Projects**. Create a project, open a channel and select **Copy channel ID**. The API calls that identifier `run`.
3. Send events with the [Python client](../clients/python/README.md#report-from-a-python-agent) or [observe a selected Codex turn](../clients/python/README.md#observe-a-selected-codex-turn). A status-only integration can still publish a card. To see tool calls it needs to send trace events.

Open **Screen → Projects → All agents** and select **Calls** on the agent, or **History** to find an older run. The client sends events to the same console on port 8097. With `board.type: workspace` and `interactive: true` the console forwards them over its private socket. Upgrade and restart the workspace service together with the console. The full project overview, question workflow and board long polling described below use the direct adapter.

Select **EN** or **RU** in the top-right corner of the console. The choice is local to the browser and shared across tabs on the same origin. It changes interface labels, dates and numbers. User messages, agent reports, project names and speech recognition settings keep their original values.

## Find the next action

![Two projects with six agents. The search team has one open question.](images/agent-workspace.png)

- **All projects** puts projects with unanswered questions first. Choose **Active** to follow ongoing work. Empty channels remain available in the sidebar.
- **Needs your input** opens questions across projects. Reply once in the question itself. **Reply saved** means the agent can read the reply. **Reply acknowledged** appears when the agent closes that question.
- **Total tokens** opens usage by agent for the selected scope. The figure in a row covers a single execution. A dash means usage was unavailable. A measured zero is displayed as zero.
- Select an agent to see its steps and intermediate replies. Choose **All runs** for history, or **Calls** in the table for its execution tree.

## Inspect a run

![Five agents on a shared timeline with tool calls, a peer message and a pending question.](images/agent-trace.png)

The timeline shows when each execution was open, including time spent waiting. A tick marks the start of a tool call. Choose **Peak concurrency** to zoom to the busiest interval, then select an agent to filter the log. The example has five concurrent runs, 18 calls and 47,967 tokens.

| View | What it tells you |
| --- | --- |
| Calls | Which tool ran, whether a result arrived, duration and outcome when available. A returned result alone does not establish success. |
| Links | Who spawned a child or sent a message. The peer filter requires two confirmed branches. A send event alone does not establish that the recipient acted. |
| Edits | Recorded edit attempts, outcomes and counts of omitted files. |
| Tokens | Per-response measurements reported by the model provider. These counts are already included in the cumulative execution totals. |

**JSONL** downloads the entire loaded trace, including events hidden by filters. The run details have a separate JSONL export of activity updates and token samples. Keep both files private.

## Record a question

A trusted local integration can use the [authenticated client example](workspace.md#agent-access). With the same `client` and channel ID, post a stable question key.

```python
question = client.post("/api/workspace/questions", json={
    "run": run, "agent": "Scorer", "key": "threshold",
    "title": "Choose a minimum relevance score",
    "body": "Should the next evaluation use 0.75 or 0.80?",
}).raise_for_status().json()
```

Retrying with identical fields returns the existing task. The first state is `blocked`. The console sends `run`, `id`, `revision` and `answer` to `POST /api/workspace/questions/answer` with its browser origin. A stale revision yields HTTP 409. Refresh before deciding whether to retry.

An agent reads the matching `working` task from the workspace snapshot, applies the answer to that question, then posts its current `run`, `id`, `revision` and `state: "done"` to `/api/workspace/tasks/move`. Use `stopped` to retire an obsolete request. The consumer must implement this acknowledgement.

## Read the history

Both backends prepare the journal tables and secondary indexes on startup. The direct workspace snapshot contains the latest execution per agent, active executions, aggregate counts and a `supports_traces` flag. With that adapter, clients interested only in changes to tasks, cards and discussions can poll `/api/workspace?scope=board` and pass the returned `board_revision` as `after`. Both backends expose the following console routes.

| Endpoint under `/api/workspace` | Contract |
| --- | --- |
| `POST /activity` | Append one [activity event](../src/holostark/workspace.py). Start with `seq: 0`. Use the same execution and event sequence for an identical retry. Set `task_id` only on the first event of a root execution. A final event closes that execution. |
| `GET /activity` | List executions by last update. Filter by `run`, `agent` or `parent`. Pass `run` and `execution` for one head. |
| `GET /activity/events` | Supply `run` and `execution`. Add `steps=true` to omit intermediate counter-only samples. |
| `POST /traces` | Send a channel, an existing execution and 1–128 typed events. The receipt distinguishes accepted events from new inserts. Retry an unconfirmed batch unchanged. Writes are atomic per event and a batch may partially succeed. Conflicting data yields HTTP 409. |
| `GET /traces` | Supply `run` and any `execution` in the tree. The response includes the root `trace_id`, optional `task_id`, execution heads and call events. |

The two activity endpoints return up to 50 entries per page. Traces return up to 500. The socket service shortens trace pages to fit its 4 MiB response limit. The complete execution tree must fit on a single page. Each page starts with the newest remaining entries. Pass the opaque `next` cursor as `before` until it is null. When refreshing the same trace, pass the number of unique events already stored as `known`. Merge by event ID and follow older pages until the unique count reaches `total`. Results can arrive late.

For analysis in RethinkDB, use the following keys.

| Table | How to aggregate |
| --- | --- |
| `agent_runs` | Take the latest cumulative input and output totals per `(run, execution)`. Cached input and reasoning output are subsets of those totals. |
| `activity_events` | Group by `(run, execution)` and order by `seq`. Each sample contains the cumulative usage available at that point. |
| `trace_events` | Select a tree by `(run, trace_id)`. Pair starts and results by `(run, execution, span_id)`. The immutable event key also includes `kind`. |

## Data boundaries

Run the console on a trusted local machine. Everyone with workspace access can see submitted text, including answers. The browser origin check guards browser requests. Local programs with the page token can also supply this header. Agent IDs and channel IDs are routing labels.

History has no automatic expiry. The Codex observer requires an explicit source and turn. Its message capture, trace events and child discovery are independent opt-ins. The observer omits raw tool arguments, outputs, diffs and file names. A custom client can submit a short label or validated relative file names. Review all text before enabling capture. Pattern checks cannot identify every sensitive value. The assistant’s board reader excludes full task bodies, answers, discussion text and trace logs.
