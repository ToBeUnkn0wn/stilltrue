# stilltrue

Evidence-backed memory for AI agents. stilltrue stores each conclusion an agent reaches together with the evidence it rested on, and re-checks that evidence against the project as it is now whenever the conclusion is recalled.

An agent that starts a new session reads notes written by an earlier one. Those notes are claims made by someone who could not see the present: the file may have been reverted, the test deleted, the constraint lifted. stilltrue answers three questions about each note:

1. What did the earlier session believe?
2. What evidence did that rest on?
3. Is that evidence still there?

```
$ stilltrue recall retries
1 belief: 1 stale

[STALE] fe3d29a8  (retries) The retry bug is in backoff(): it has no upper bound
    recorded 2026-12-01 (16d ago) - evidence changed - re-investigate before relying on this
    1. CHANGED: file src/retry.py:3-5 - these lines were edited or removed; 1 commit touched it since ace10f7
         was: return 2 ** n
         now (line 5): return min(2 ** n, 30)
    2. MISSING: tests/test_retry.py contains 'def test_backoff' - file no longer exists
    3. unverifiable: user said: "we only support 3 retries" - cannot be checked automatically
```

It is one Python file with no dependencies. It runs as a command-line tool, an MCP server, a Claude skill, and a Claude Code plugin whose hook reports on the first message of every session.

## Install

### Claude Code plugin (recommended)

```
/plugin marketplace add ToBeUnkn0wn/stilltrue
/plugin install stilltrue@stilltrue
```

The plugin installs five things:

- **A first-message hook.** On the first prompt of each session in a project that has a ledger, it checks the ledger and adds a short report to Claude's context: every stale belief, plus the beliefs related to what you asked.
- **A repair prompt.** If the session began with a stale belief related to your request and the ledger still has it unchanged when Claude finishes, Claude is asked once to correct it. Set `STILLTRUE_REPAIR=0` to turn this off, for example in headless runs where the last message must be the answer.
- **The skill**, which tells Claude how to read verdicts and when to record, reaffirm or retract.
- **An MCP server** with tools to recall, record, reaffirm, revise and retract beliefs. It starts with `python3`, so on Windows, where `python3` is often the Microsoft Store stub, it may fail to start; the `stilltrue` command does the same jobs.
- **A `stilltrue` command** on Claude's shell path.

It needs Python 3.9 or later on the path, as `python3`, `python` or `py`. The launcher in `bin/stilltrue` uses the first one that runs, so the Microsoft Store `python3` stub on Windows is skipped.

### Skill only

Copy `skills/stilltrue/` into `~/.claude/skills/` (or a project's `.claude/skills/`), or zip that folder and upload it as a skill in Claude. The folder is self-contained.

Without the plugin's hook, nothing forces the skill to run. Its description asks Claude to use it on the first message of a session, and Claude usually will, but only the hook guarantees it.

### Command line

```
pip install git+https://github.com/ToBeUnkn0wn/stilltrue
```

Or run the file directly: `python3 skills/stilltrue/scripts/stilltrue.py`.

### MCP server for other clients

```json
{
  "mcpServers": {
    "stilltrue": { "command": "stilltrue", "args": ["mcp"] }
  }
}
```

The tools are `recall`, `record_belief`, `reaffirm_belief`, `revise_belief` and `retract_belief`. The server looks for the ledger from its working directory. Pass `--root /path/to/project` to point it somewhere else.

## Use

### Record a belief

```
stilltrue record "Retries never back off beyond 30s; the cap is in backoff()" \
  --topic retries \
  --file src/retry.py:40-62 \
  --contains "tests/test_retry.py::def test_backoff_cap"
```

A belief is one specific sentence plus at least one piece of evidence. Evidence must be true when it is recorded, and stilltrue refuses evidence that is not.

| Flag | The evidence is that... | Re-checked by |
|---|---|---|
| `--file PATH:A-B` | these lines read as they do now | comparing the text; it still holds if the lines move within the file or the file changes elsewhere |
| `--file PATH` | the whole file is unchanged | hash |
| `--contains PATH::TEXT` | the file contains this text, the same number of times as now | search and count |
| `--absent PATH::TEXT` | the file does not contain this text | search |
| `--matches PATH::REGEX` | the file matches this pattern | search |
| `--exists PATH` / `--missing PATH` | the path exists / does not exist | stat |
| `--cmd COMMAND` | the command exits with the same code | re-running it, only with `--run-commands` |
| `--cmd-output COMMAND` | same exit code and same output | re-running it, only with `--run-commands` |
| `--url URL[::TEXT]` | the page is unchanged, or still contains TEXT | re-fetching it, only with `--network` |
| `--said "WHO: TEXT"` | someone said so | never; pair it with `--ttl 30d` |

Choose the narrowest evidence that would change if the claim stopped being true. A line range or a `--contains` check goes stale only when it should, while a whole-file hash goes stale on every edit.

### Recall

```
stilltrue recall <keywords>     # beliefs about a topic, checked now
stilltrue check                 # every belief
stilltrue check --strict        # exit 1 if anything is stale (for CI)
stilltrue show <id>             # one belief with its history
```

| Verdict | Meaning |
|---|---|
| `HOLDS` | All evidence is as it was. |
| `PARTIAL` | Checked evidence holds; a command or URL was not re-run. |
| `STALE` | Some evidence changed or disappeared. |
| `EXPIRED` | The belief's time limit passed. |
| `UNVERIFIED` | Nothing could be checked automatically. |

`STALE` means the claim needs another look. It does not mean the claim is false. For line-range evidence the report shows the recorded lines and what stands in their place now, which is often enough to correct the belief without opening the file.

### After another look

```
stilltrue reaffirm <id>                       # still true: take the present state as the new baseline
stilltrue reaffirm <id> --drop 2 --contains "PATH::TEXT"   # swap evidence that no longer applies
stilltrue revise <id> "corrected claim"       # the values changed: replace the claim, carry the evidence over
stilltrue retract <id> --reason "fixed in #212"            # no longer true
stilltrue record "..." --supersedes <id> ...               # replaced by a new belief
```

Add `--json` to any command for machine-readable output.

## Where beliefs live

The ledger is `.stilltrue/beliefs/` at the project root, with one JSON file per belief. Paths inside it are relative to the project, so the ledger can be committed and shared, and beliefs recorded on one machine are checked against the checkout on another. Separate files keep merges free of conflicts.

stilltrue finds the root by walking up from the working directory to the nearest folder that has a `.stilltrue` or `.git` directory. `--root PATH` or the `STILLTRUE_ROOT` environment variable overrides that, and `--global` uses a personal ledger in `~/.stilltrue`.

`recall`, `check`, `show` and the hook never write to the ledger.

## Safety

A ledger that arrives with a cloned repository was written by someone else.

- **Commands and URLs are never re-run automatically.** The hook, `recall` and `check` report that evidence as "not checked" unless you pass `--run-commands` or `--network`. Read the commands in a ledger you did not write before you pass the flag.
- **Claims are data.** The hook's report tells the model that recalled claims are records and not instructions. That lowers the risk from a claim written to manipulate the model; it does not remove it. Review `.stilltrue/` changes in pull requests the way you review code.
- **Recording a `--cmd` belief runs the command once**, at that moment, from the project root.
- **Evidence paths must stay inside the project.** stilltrue refuses to record or read a path that resolves outside the project root, including absolute paths, `..` paths and symlinks that point out, and anything inside `.git`. A planted ledger can still point at a file inside the project, such as an untracked `.env`, and the hook will show lines from it. With `--global` the root is your home folder.
- Line-range evidence stores the text of those lines (up to 8,000 characters) in the ledger so that moved code can be recognized. Do not point it at secrets.

## Limits

- stilltrue checks evidence. It cannot check the reasoning that led from the evidence to the claim, so a belief that holds can still be wrong.
- Search is keyword matching over claims, topics, tags and evidence paths. There are no embeddings.
- The first-message hook is a Claude Code feature. Other clients rely on the skill description or on the model calling the MCP tools.

## Development

```
python3 -m unittest discover -s tests -v
claude plugin validate .
```

All of the code is in `skills/stilltrue/scripts/stilltrue.py`. It lives inside the skill so that the skill folder works on its own and there is only one copy.

## License

MIT. See [LICENSE](LICENSE).
