# Claude connector: save work back to Dieter and keep tools current (Studio #62)

A plan only: nothing here is built until Curtis merges this. Related: #55, #56, #61.

## What Curtis wants

Work done in a Claude chat (the Claude app or Claude Code) should land in Dieter the way ChatGPT's requests
already do. When he checks:

- In a Claude chat he says "log this on the Trainer project", and a note shows on that project with what was done
  and what's next; the Board shows it too (who it's waiting on, and a "Claude lately" line).
- `studio_request_change` and `assistant_board` show up directly in Claude's tool list.
- `data_tables` lists his tables instead of failing.
- Nothing changes for ChatGPT.

## What I found

### 1. data_tables: "not authorized" (a real bug, small and safe to fix)

`data_tables` counts the rows in each of his tables. It fails on one table, **`tr_settings`** (Trainer's settings),
and one failure stops the whole list. I checked every table on the live site with `data_query`: the other 60 or
so count fine; `tr_settings` is the only one that fails.

Why: in `tr_settings` the owner column `user_id` is also the table's row number (`user_id INTEGER PRIMARY KEY`).
When SQLite counts rows of "his" view of that table, it only needs the row number, so it skips reading the table's
columns and asks permission to touch the table in a way the safety check (`lookup.py`'s authorizer) can't tell
apart from someone counting *everyone's* rows. The check says no, correctly, so the count fails. Every other table
has `user_id` as an ordinary column, which SQLite has to read, and that read is allowed. The same thing makes
`data_query` fail for `SELECT COUNT(*) FROM tr_settings`, though `SELECT * FROM tr_settings` works.

Fix (tried on a copy, not built yet): his views make SQLite read one ordinary column of every row
(`... WHERE <his rows> AND typeof(<a column>) <> ''`, which is always true). Then counting works, and counting the
real table directly is still refused. Plus: `data_tables` shouldn't lose the whole list to one bad table; it skips
that table and says so. This doesn't loosen the "his rows only" rule.

### 2. Why Claude's tool list is older or shorter than ChatGPT's

Dieter gives every assistant the same list (about 90 tools plus `dieter_find_tools` and `dieter_use_tool`), the
same way, from the same code (`core/connector/server.py`). The difference is in how each assistant keeps it:

- **The Claude app and claude.ai** fetch the list when he connects and keep it. Dieter tells them "my list doesn't
  change" (`listChanged: false`) and has no way to ping them when it does (`/mcp` answers questions but keeps no
  open line back to Claude). So a tool added after he connected, like `studio_request_change`, stays invisible until
  the connector is reconnected. The server version does change with every deploy, but Claude doesn't use that to
  fetch the list again. That's why Claude sessions had to reach `studio_request_change` through `dieter_use_tool`.
- **ChatGPT** has a Refresh button in its connector settings, and Curtis has used it, so its list is newer.
- **Claude Code** isn't actually missing anything: with this many tools it lists them by name and loads a tool's
  details on demand ("deferred" tools). In this session `studio_request_change` and `assistant_board` were both
  there. It only looks missing if a session doesn't search for the tool first.
- I couldn't confirm whether the Claude app also trims long tool lists. If it does, the order matters: today the
  picture tool comes first (for ChatGPT), then the rest in app order, so Studio and Assistant tools sit in the
  middle. Step 5 checks this.

The `dieter_find_tools` / `dieter_use_tool` pair already lets any Claude reach any tool, so nothing is truly out of
reach; the problem is that Claude has to know to look.

### 3. Logging a Claude session on a project

Everything needed already exists and is shared with the scheduled Claude runs (`docs/claude_runs.md`):
`assistant_add_project_note` (the note), `assistant_add_project_action` (the next step), `assistant_set_waiting`
(you / claude / nobody) and `assistant_claude_report` (the "Claude lately" line on the Board). A chat Claude could
call all four, but it won't reliably remember to, and he has to give it a project number. One tool that does all of
it from a project *name* makes "log this on the Trainer project" a single step.

## The plan, in small steps

1. **Fix data_tables** (`core/connector/lookup.py`, `tests/test_data_lookup.py`). The view change above, plus "skip
   a table that won't count, and say which". Test: a table whose owner column is the row number (like
   `tr_settings`) counts in `data_tables` and `data_query`, and counting the real table is still refused. A small,
   clearly safe bug fix: it could go first, on its own, before the rest is agreed.
2. **One "log this" tool for Claude: `assistant_log_session`** (`apps/assistant/connector.py`, test in
   `tests/test_assistant_board.py` or similar). Takes: `project` (a name like "Trainer", or its id), `done` (what
   was done), `next` (what's next, optional), `waiting_on` (you / claude / nobody, optional), `question` (optional:
   if set, it goes to his For you list like `assistant_ask`). It:
   - finds the project by name; if two match, it answers with both and asks Claude to pick (it doesn't guess);
   - adds one note: "From a Claude chat, Dec 4: Done: ... Next: ...";
   - adds "next" as the project's next action, if given;
   - sets who it's waiting on, if given (otherwise leaves it as it was);
   - adds the "Claude lately" line on the Board (the same store the scheduled runs use).
   No new tables: it calls the store functions the existing tools already use.
3. **Claude-only tools and notes, so ChatGPT doesn't change** (`core/connector/server.py`, `core/connector/tools.py`).
   Dieter already knows which assistant each sign-in belongs to (ChatGPT's sign-in comes back to chatgpt.com;
   `oauth.py`'s `app_name`). A tool can be marked "Claude only"; `tools/list`, `dieter_find_tools` and
   `dieter_use_tool` leave it out for ChatGPT. `assistant_log_session` is Claude-only, and a Claude-only line joins
   the connector's instructions: "When he says 'log this on <project>', call assistant_log_session; at the end of a
   piece of work, offer to." ChatGPT's tool list and instructions stay exactly as they are today (a test checks
   that ChatGPT's list is unchanged).
4. **Tell Claude when its list is out of date** (`core/connector/server.py`, `oauth.py`'s tables, additive). When a
   Claude sign-in fetches the list, Dieter notes which tools it got. Two things follow:
   - when that Claude calls `dieter_use_tool` for a tool that wasn't in its list, the answer works as today and adds
     one line: "Your Dieter tool list is older than Dieter: ask Curtis to reconnect Dieter in Claude's settings";
   - after a deploy that adds tools, Curtis gets one For you item: "Claude's Dieter tools are out of date:
     Settings, Connectors, Dieter, reconnect" (once per deploy, not every time), with the new tool names.
   This is the honest fix: Claude only fetches a new list when the connector is reconnected, so Dieter's job is to
   make sure he knows when that's worth doing. Nothing here changes what ChatGPT sees.
5. **Make the important tools hard to miss.** Put Studio and Assistant's work tools (`assistant_board`,
   `assistant_log_session`, `studio_request_change`, `studio_list_reports`) near the top of Claude's list, after the
   two finder tools (ChatGPT's order stays as is). Then check in the Claude app, after reconnecting, that all of
   them show up directly. If the app turns out to trim long lists, the fallback is a Claude-only shorter list
   (decision 3).
6. **Claude Code's instructions** (`CLAUDE.md`, `docs/claude_runs.md`): one line each: "Dieter's tools are
   deferred; search for the tool (e.g. `studio_request_change`) before deciding it's missing", and "at the end of a
   session on a project, `assistant_log_session`". The scheduled runs keep working as they do now; they may switch
   from four calls to the one tool.
7. **Check it live** (the usual way, no checks for Curtis): after deploy, from a Claude session: `data_tables` lists
   his tables; `assistant_log_session` on a test project shows the note and the Board line, then remove the test
   note; `studio_recent_errors` is clean. Mark #62 done with what was checked and what wasn't (the Claude app on his
   phone, which only he can reconnect).

Each step is its own small pull request; 1 can go any time, 2 and 3 go together.

## Decisions for Curtis

1. **"Log this" as one new Claude-only tool (my pick), or no new tool?** The other option is only a line in the
   instructions telling Claude to call the four existing tools; no code, but Claude will sometimes skip a step and
   it needs the project number.
2. **For you nudge to reconnect Claude after deploys that add tools: yes (my pick) or no?** It's one tap in Claude's
   settings when it shows up; without it, new tools stay hidden in the Claude app until you happen to reconnect.
3. **If the Claude app turns out to cut long tool lists:** give Claude a shorter list of its own (Studio, Assistant,
   Kitchen shopping, memory; the rest through `dieter_find_tools`), or leave it full? I'd decide once step 5 shows
   whether it's needed.
4. **Should ChatGPT get "log this" later?** This plan keeps ChatGPT exactly as it is, as asked. The same tool would
   work for ChatGPT by switching off "Claude only".

## Decided (Curtis, Dec 5)

1. **One new tool**, `assistant_log_session` (Claude-only).
2. **Yes**: a For you reminder to reconnect Claude after a deploy that adds tools.
3. Not asked yet; decide after step 5 shows whether the Claude app trims long lists.
4. **ChatGPT gets "log this" later**, by switching off "Claude only" once it works for Claude.

Added after the audit (Dec 5): logging back shouldn't depend on him saying "log this". The Claude-only line in the
connector's instructions (step 3) becomes: "At the end of a piece of work on one of his projects or a Studio
report, log it with assistant_log_session (or studio_set_status with a note for a report) without being asked, and
say so in one line." Step 6's line in `CLAUDE.md` says the same for Claude Code sessions, wherever they run (his PC,
his phone, the cloud): a session that changes Dieter for a Studio report ends with a note on that report.
