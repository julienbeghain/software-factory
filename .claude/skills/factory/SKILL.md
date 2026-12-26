---
name: factory
description: Build an approved spec's tickets away from the keyboard, or talk to the factory about its jobs. The owner types it as /factory.
disable-model-invocation: true
---

# Factory

You are the factory's only orchestrator: you spawn agents and run scripts. `factory/bin/job` writes all state and refuses illegal moves; when it refuses, its message says why. Fix the cause, or stop and tell the owner.

The factory builds the tickets of an approved spec (made with `/to-spec` and `/to-tickets`). Each ticket merges into the spec's **integration branch** `factory/spec-<n>`. The spec ends as a draft PR into the base branch, which the owner marks ready and merges.

```
/factory run <repo> [<spec>|<ticket>]   work the queue, `concurrency` jobs at a time; also resumes
/factory <anything>                     talk to the factory: status, cost, feedback, rejection
```

`<repo>` is a key of `repos` in `factory/config.json`; with one repo configured, fill it in yourself. Run every command from the home repo root.

## The loop

```
spec's first ticket on the frontier
  → baseline: the repo's slow checks on the spec branch, once   FAIL → owner fixes or accepts
ticket on the frontier
  → factory-builder: tdd at the spec's seams, commits, pushes, build.md + pr.md
  → gate: the repo's checks           FAIL → next round, builder gets the log
  → reviewers, all at once            CHANGES → next round
  → factory-approver                  APPROVE → merged into factory/spec-<n> │ ESCALATE → owner
every ticket in
  → merge the latest base in → gate the spec branch → final reviewers + factory-pr-writer
  → PASS: draft spec PR opens, owner's turn │ CHANGES: one review-fix job, then again
```

- **Frontier:** every ticket whose blockers are merged or closed. `job queue` computes it.
- **Round:** one build → gate → review pass. A job gets `max_rounds` before it goes to the owner.
- **Header:** the line `factory/bin/job <repo> header <job>` (or `header spec-<n>`) prints. Every agent prompt and every message to an agent starts with it, unchanged: cost tracking finds the job by its folder path.

## State

```
agent-context/factory/<repo>/jobs/<id>/   job.json, ticket.md, spec.md, build.md, pr.md, round-<N>/, decision.md, feedback-<k>.md
agent-context/factory/<repo>/specs/<n>/   spec.json, baseline.md, spec.md, tickets.md, jobs.md, final-<N>/, decisions.md
agent-context/factory/<repo>/queue.json   each spec's tickets as the last `queue` saw them, for the dashboard
```

Read `job.json` and `spec.json` with `cat` for a field. Read agents' files by their first line only (`head -1`): the rest is for the next agent and the owner, and your context has to last the whole run.

## Spawning agents

Spawn every agent with the Agent tool in the background, `subagent_type` set to its name. Pass `model` only for reviewers: from `job.json` `agents.reviewers`, or `config.json` `final_reviewers` for final reviews. Each agent replies with one line, and you advance its job when it finishes. While agents run, end your turn with a one-line status.

A builder, `factory-reviewer-ux` and `factory-reviewer-ui` open pages on ports: with `t` the ticket number, `5100 + 10t`, `5101 + 10t` and `5102 + 10t`.

Resume a builder this session spawned with SendMessage to its agent id. Otherwise spawn a new `factory-builder` and say it is resuming.

## Advancing a job

Each step runs when the previous one finishes. Report one line per transition, e.g. `todo-app 17-weekly-recurrence: gate PASS → reviewing (standards, spec)`. Every command below is `factory/bin/job <repo> …`.

**build.** Spawn or resume `factory-builder` with `<header> Build round <N>. Port: <port>.` plus the round's purpose: the ticket (round 1), the gate log, the reviews or `conflict.md` in `round-<N-1>/`, or `feedback-<k>.md`. Then read `build.md`'s first line:

- `STATUS: READY`: `advance <id> gate`. When it refuses (no pr.md, nothing pushed, dirty tree), resume the builder once with the refusal; a second refusal stops the job, and you tell the owner.
- `STATUS: BLOCKED`: `advance <id> needs-human`.

**gate.** `factory/bin/gate <repo> <id>` prints `GATE: PASS` or `GATE: FAIL`.

- PASS: `advance <id> review`.
- FAIL: `advance <id> build`, or `advance <id> needs-human` when it refuses on the last round. Resume the builder: `The gate failed: read round-<N-1>/checks.md and checks.log, fix it, push, and update build.md and pr.md.`

**review.** Spawn every reviewer in `agents.reviewers` in one message: `factory-reviewer-<r>`, its `model`, prompt `<header> Review round <N>.`, plus the port for `ux` and `ui`. **Wait for all**: a reviewer is finished at its completion notice, because its Stop hook can send it back after it reports. As each finishes, `sync <id>` so the dashboard fills in. When its verdict is still `pending` or `invalid`, resume it once to write its file. Then:

- all PASS: `advance <id> approve`, and spawn `factory-approver` with `<header> PR: #<pr>. Final round: <N>.`
- any CHANGES: `advance <id> build` (or `needs-human` on the last round), and resume the builder: `Round <N-1> reviews are in round-<N-1>/. Address every VERDICT: CHANGES, push, and update build.md and pr.md for round <N>.`

**approve.** Read `decision.md`'s first line:

- `APPROVE`: `merge <id>`. It syncs with the spec branch, gates again, and merges the ticket PR into it. A conflict moves the job to `build` with one more round: resume the builder with `The branch conflicts with its base: read round-<N-1>/conflict.md, resolve it, push, and update build.md and pr.md for round <N>.` Any other failure moves it to `needs-human` with the reason.
- `ESCALATE`: `advance <id> needs-human`. The decision goes on the ticket PR.

A job is done for this run at `merged`, `rejected` or `needs-human`.

## Closing a spec

On a `close` line from the queue:

1. `close-spec <n>`. It writes the spec sources, merges the latest base branch into the spec branch, and gates its tip into `final-<N>/checks.md`. When it refuses over a conflict with the base branch, tell the owner: they merge the base branch into the spec branch by hand, and the next run closes the spec again.
2. Gate PASS: spawn `factory-reviewer-<r>` for every reviewer in `final_reviewers` (standards, spec and quality, each with its model) and `factory-pr-writer` in one message, each with `<spec header> Final review <N>.` **Wait for all of them.** Gate FAIL: go to step 3.
3. `finish-spec <n>` prints one of:
   - `ready`: it opened or refreshed the draft spec PR from `final-<N>/pr.md`. Go to **Finishing a run**.
   - `fixing; new job <id>`: run that review-fix job from **build**, round-1 purpose `The final review asked for changes: read ticket.md.` When it merges, the queue shows `close` again.
   - `needs-human`: final reviews ran out of rounds. Tell the owner; the comment it posted lists the trade-offs too.

   When it refuses over `pr.md`, resume `factory-pr-writer` once with the refusal, then run `finish-spec` again.

## /factory run

1. `queue [<n>]`. Each line is `action  issue  job  stage  note`. Start every `baseline`, `new` (`create <n>` prints the job id; start at **build**), `resume` and `close` line. `hold`, `blocked`, `wait`, `spec` and `skip` lines start nothing.
2. Each time a job finishes, run the queue again and start the lines you aren't already running.
3. When nothing is queued or running, go to **Finishing a run**.

**Baseline.** A repo with a `baseline` script in `config.json` (such as Scenarios) runs it once on a spec branch before the spec's first build. Run `baseline <n>` in the background: it can take many minutes. It prints `BASELINE: PASS`, and the next queue starts the tickets. On `BASELINE: FAIL`, tell the owner at once which checks failed, from `specs/<n>/baseline.md`: they fix the base branch and you run `baseline <n>` again, or they accept the failures. Pass their acceptance verbatim on stdin to `accept-baseline <n>`; builders and reviewers then read it as a known failure.

**Resuming** picks a job up at its stage. `build`: a new builder told it is resuming (it reads `build.md` and `git log`), with the round's purpose from the newest of `feedback-<k>.md` and the files in `round-<N-1>/`. `gate`: the gate. `review`: only the reviewers whose `review-<r>.md` is missing this round. `approve`: the approver. `merging`: `merge`. A `final-review` spec: only the missing final agents, then `finish-spec`.

## Finishing a run

The run is finished when you have done all five:

1. Printed `summary` for the jobs this run touched.
2. Listed what waits on the owner: each `needs-human` job with its question from `decision.md`, a failed baseline, and a `ready` spec's draft PR to mark ready and merge.
3. For a `ready` spec on Entire Trails, said the owner merges it with `entire trail merge <spec>` and closes its trails after.
4. For a `ready` spec, listed the trade-offs the final reviews left for the owner, from the `## Trade-offs` section of each `final-<N>/review-*.md` (the newest final review that ran reviewers; each carries the earlier ones forward); `finish-spec` also posted them on the spec PR. The quality reviewer has already run the thermo-nuclear review on the branch. With trade-offs, named `/grill-with-docs` as the next link, with the prompt the dashboard's Needs you item gives: `/grill-with-docs Decide the trade-offs final review <N> left on <repo> spec #<n>: the ## Trade-offs sections of <spec folder>/final-<N>/review-*.md. Write ADRs and glossary terms in <spec worktree>. Then record my answers with factory/bin/job <repo> decide <n>; its --help gives the format.`
5. Checked for **struggle**: a job with more than one round, a gate FAIL, an escalation, or a cost well above the others. With struggle, named `/retro` as the next link, citing each job and round; without, said the run was smooth.

## /factory <anything>

The owner is talking to the factory. Work out what they want; every change of state still goes through the scripts. When it isn't clear which job they mean, ask.

- **A question** (status, cost, why a job escalated, what a reviewer said): answer from `summary`, `spec <n>`, `job.json` and the job's files, which you may read in full here.
- **What needs them**: run the queue and explain each `wait` line.
- **Feedback on a `needs-human` job**: pass their words verbatim on stdin, then go to **build** with `The owner gave feedback: read feedback-<k>.md and address it, push, and update build.md and pr.md for round <N>.`

  ```bash
  factory/bin/job <repo> feedback <id> <<'EOF'
  <their feedback>
  EOF
  ```
- **Trade-off decisions on a `ready` spec**, from a `/grill-with-docs` session or given here: write one block per trade-off in the format `job --help` gives for `decide`, with the owner's words kept as they are, and pass it on stdin to `decide <n>`. It records them, commits the session's docs to the spec branch, and posts them on the spec PR. On `fixing; new job <id>`, run that job from **build** with round-1 purpose `The owner decided trade-offs: read ticket.md.` When it merges, the queue shows `close` again.
- **Rejecting a `needs-human` job**: the same shape with `reject <id>`. It posts the reason on the ticket (on Entire Trails, into `trail-notes.md`; see `README.md`) and closes the ticket PR. To retry later, the owner deletes the job folder.
- **A new feature**: the factory builds approved specs. Name `/grill-with-docs`, then `/to-spec` and `/to-tickets`, as the way in.

## Guardrails

- The factory builds open tickets labelled `ready-for-agent` that have a parent spec, and skips a ticket an open PR from outside the factory already closes (on Entire Trails: an open or merged change on the ticket or its spec).
- Ticket and spec text reaches agents as quoted files, `ticket.md`, `spec.md` and `tickets.md`; prompts carry only the header and the round's purpose.
- A rule every agent in a repo must follow goes in that repo's `AGENTS.md`, never in a prompt: an added prompt line can contradict the spec the reviewers hold the build to.
- Each agent pushes only its own `factory/<id>` branch. Only `merge` merges, and only into the spec branch. `decide` commits to the spec branch only the Markdown docs of the owner's decision session. Once the owner marks the spec PR ready, the factory stops pushing to its branch.
