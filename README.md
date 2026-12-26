# Software factory

I write the spec and approve the result. In between, AI agents build each ticket, run the checks, and review the work until it passes.

`/factory run <repo> <spec>`, typed in [Claude Code](https://claude.com/claude-code), builds the tickets of an approved spec with no one at the keyboard. "The owner" below is the person who runs it.

It started from zazencodes' [Software Factory for Claude Code v2](https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code-v2). [Origin](#origin) lists what I changed.

Each ticket goes through a fixed loop. Agents do the judgement; scripts move state, run the checks and merge.

```
ticket (ready-for-agent, parent = spec, blockers merged or closed)
  → builder (opus, tdd at the spec's seams) → gate (the repo's checks)
  → reviewers: standards + spec, plus ux/ui/security by surface → approver
  → ticket PR merged into factory/spec-<n>
every ticket in → merge the latest base in → gate + final review of the whole spec branch → draft PR into the base branch
```

The final review adds a **quality** reviewer (opus) to standards and spec. It runs `thermo-nuclear-code-quality-review` on the whole branch, with the spec as its behaviour lock. Its blockers go to a review-fix job. Its trade-offs, which would change locked behaviour or cut against an ADR, go to the owner on the spec PR and are never fixed automatically. Each final review carries forward the earlier trade-offs that still apply, and the comment for a spec that needs a human lists them too.

The owner decides a ready spec's trade-offs in a `/grill-with-docs` session, which the dashboard's Needs you strip starts with a prompt to copy. Each one gets **take it now**, **keep as is** or **later**, and the session writes its ADRs and glossary terms in the spec worktree. `job <repo> decide <spec>` then records the answers in `specs/<n>/decisions.md`, commits the session's docs to the spec branch, and posts the decisions on the spec PR, with the "later" items for the owner to file. A "take it now" answer makes one fix job, and the next final review does not count toward `max_rounds`. Nothing builds that job until the owner says yes in the decision session or runs `/factory run <repo>`. Builders and reviewers treat each decision as a change to the spec, and a later review does not raise a decided trade-off again.

Every PR body is written with the `/pr` skill: the builder writes each ticket PR's `pr.md`, and `factory-pr-writer` writes the spec PR's. The job script checks the references and closing lines, then publishes it.

The owner marks the spec's draft PR ready and merges it. When the PR is no longer a draft, the factory stops pushing to its branch.

Tickets built at the same time can conflict. Each builder merges the spec branch before its checks, and a conflict that appears at merge time sends the job back to its builder for one more full round. The owner is asked only when the two sides want different behaviour.

## What it needs

This is my working setup, not a package. To run it you need:

- Claude Code, Python 3.9 or later, `git` and the `gh` CLI, signed in;
- your project cloned under `repos/`, with an entry in `factory/config.json` and a checks script (see [Repos](#repos)); the entry for [rocky](https://github.com/julienbeghain/rocky) is there as an example;
- skills the agents call, which are not included: `tdd`, `pr`, `code-review`, `thermo-nuclear-code-quality-review`, and `grill-with-docs`, `to-spec` and `to-tickets` for the planning before a run;
- `agent-browser`, for tickets that change a page.

## Pieces

| Piece | Path |
|---|---|
| Orchestrator skill | `.claude/skills/factory/SKILL.md` |
| Agents | `.claude/agents/factory-*.md` |
| State writer | `factory/bin/job` (the only writer of `job.json`, `spec.json` and `queue.json`) |
| Gate | `factory/bin/gate` |
| Shared code and the tracker seam | `factory/bin/factory_lib.py` |
| Config | `factory/config.json` |
| Checks per repo | `factory/checks/<repo>.sh`, and an optional `factory/checks/<repo>-baseline.sh` |
| Dashboard | `factory/bin/dashboard`, then open the URL it prints. Run it from your own terminal: an agent's background command stops at its time limit. Restart it after a change to it: the page says when the server is older than the page. A card shows as running only while an agent of its job has not stopped or a `job` or `gate` command holds its lock; a job that nothing picks up within a minute shows as not running, in Needs you |
| State | `agent-context/factory/<repo>/` (gitignored) |

The checks live here, outside the project repos, so a job branch cannot change the checks that judge it.

## Repos

The factory serves every repo in `config.json` `repos`. A repo needs:

- a tracker the factory has an adapter for, set by `tracker` in its entry (`TRACKERS` in `factory_lib.py`):
  - `github`: GitHub Issues with sub-issues for spec → ticket, native "blocked by" links and the `ready-for-agent` label (what `/to-tickets` makes);
  - `entire`: Entire Trails, read from the body conventions in the repo's `docs/agents/issue-tracker.md` (below);
- a GitHub repo (`github`) for its PRs, whatever the tracker;
- a checks script that passes on its base branch.

To add one, add its entry to `repos` and write `factory/checks/<repo>.sh` with the same steps as its CI.

Checks too slow or costly for every gate, such as tests that call a real model, go in an optional **baseline** script (`baseline` in the repo's entry). `job <repo> baseline <spec>` runs it once on the spec branch before the first build. A failure there predates the spec, so the owner fixes the base branch or accepts it (`accept-baseline`) before any builder spends a round on it; each job gets a copy as `baseline.md`.

### Entire Trails

Trails have no labels, sub-issues or dependency links, so the adapter reads the body: the `Triage: ready-for-agent` first line is the label, `Part of trail <n>` names the spec, `Blocked by: <n>, <n>` the blockers (words such as "the owner's go-ahead" block too), and the spec's `## Tickets` list its tickets. PR bodies name trails as `trail <n>`; they have no closing lines, because trails don't close from a PR.

- **Ticket PRs** into `factory/spec-<n>` are plain GitHub PRs, as for `github` repos.
- **The spec PR** is Entire's shadow PR: the factory links `factory/spec-<n>` to the spec trail, then sets the PR's title and body. The owner merges it with `entire trail merge <spec>`, through the trail's gates, and closes the trails once their "Done when" boxes are ticked.
- **Built elsewhere:** a ticket is skipped when it, or its spec trail, has an open or merged change from outside the factory. A merge leaves trails open, so a merged change counts.
- **Notes:** the factory writes nothing to a trail. Trail bodies can come back partial, so a rewrite could lose text, and comment writes refuse in agent sessions. A note goes on the ticket's or spec's PR when it has one, and otherwise into `agent-context/factory/<repo>/trail-notes.md`.
- **Agent history:** Entire records a commit's reasoning only when it saw the agent session. Its Claude Code hooks live in the project repo's `.claude/settings.json`, and the orchestrator runs from the home repo, so check that a factory builder's commit carries an `Entire-Checkpoint` trailer on the first run.

## Origin

Adapted from zazencodes' [Software Factory for Claude Code v2](https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code-v2) (commit `7704596`), under GPLv3 ([`LICENSE`](LICENSE)). Changed by Julien Beghain in December 2026:

- The queue is Matt Pocock's `ready-for-agent` tickets, not a `factory` label. The Fable intake and the spec writer are gone: grilling and `/to-spec` already settled scope, and `/to-tickets` sets risk and surfaces.
- The builder works test-first with `tdd` at the spec's agreed seams.
- PR bodies follow the `/pr` skill; the spec PR closes the merged tickets and leaves the spec issue open.
- The Haiku code reviewer is replaced by `code-review`'s two axes, Standards and Spec, on Sonnet or Opus, plus a Quality axis from `thermo-nuclear-code-quality-review` at final review.
- Ticket PRs merge into an integration branch, in dependency order. The base branch stays the owner's.
- One install serves every repo under `repos/`.

This is a snapshot of the factory as it runs in a private repo, under the same licence.
