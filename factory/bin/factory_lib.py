"""Shared code for factory/bin/job and factory/bin/gate.

Adapted from zazencodes' Software Factory for Claude Code v2 (GPLv3, see
LICENSE):
https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code-v2

Runs on the system Python 3.9, standard library only.
"""

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(__file__).resolve().parents[2]
FACTORY = HOME / "factory"
BIN = FACTORY / "bin"
# FACTORY_CONFIG points at another config file, for tests. Relative paths in
# the config are relative to the home repo; absolute paths stay as they are.
CONFIG = json.loads(Path(os.environ.get("FACTORY_CONFIG", FACTORY / "config.json")).read_text())
STATE = HOME / CONFIG["state_dir"]
MARKER = "<!-- factory -->"

GH_TIMEOUT = 60  # seconds; a gh call once hung for minutes while GitHub answered

TERMINAL = {"merged", "rejected"}
WAITING = {"needs-human"}


class Refused(Exception):
    pass


def require(cond, msg):
    if not cond:
        raise Refused(msg)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(cmd, cwd, check=True, stdin=None, timeout=None):
    try:
        res = subprocess.run([str(c) for c in cmd], cwd=str(cwd), capture_output=True, text=True, input=stdin,
                             timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Refused(f"`{' '.join(str(c) for c in cmd[:3])} …` gave no answer in {timeout}s. "
                      "A write may still have gone through: check GitHub, then run the command again.")
    if check and res.returncode != 0:
        raise Refused(f"`{' '.join(str(c) for c in cmd)}` failed: {(res.stderr or res.stdout).strip()}")
    return res


# ---- Repos -----------------------------------------------------------------


class Repo:
    """One project repo from config.json `repos`."""

    def __init__(self, name):
        repos = CONFIG["repos"]
        require(name in repos, f"no repo {name!r} in factory/config.json (have: {', '.join(repos)})")
        c = repos[name]
        self.name = name
        self.path = (HOME / c["path"]).resolve()
        self.tracker = c["tracker"]
        self.github = c.get("github")
        self.entire = c.get("entire")  # forge/owner/repo on Entire, e.g. gh/owner/repo
        self.base = c["base_branch"]
        self.checks = (HOME / c["checks"]).resolve()
        # Optional: slow checks (such as Scenarios) run once on a spec branch before its first build.
        self.baseline = (HOME / c["baseline"]).resolve() if c.get("baseline") else None
        self.worktrees = self.path / c.get("worktrees", ".claude/worktrees")
        self.protected = c.get("protected_paths", [])
        self.state = STATE / name
        self.jobs = self.state / "jobs"
        self.specs = self.state / "specs"
        require(self.tracker in TRACKERS,
                f"{name}: tracker {self.tracker!r} has no adapter; have: {', '.join(TRACKERS)}")
        require(self.github, f"{name}: config.json needs `github` (owner/repo): PRs go through GitHub")
        require(self.tracker != "entire" or self.entire,
                f"{name}: config.json needs `entire` (forge/owner/repo) for the entire tracker")
        require(self.path.is_dir(), f"{name}: {self.path} doesn't exist; clone it first")

    def git(self, *args, check=True):
        return run(["git", *args], self.path, check)


def spec_branch(spec_number):
    return f"factory/spec-{spec_number}"


# ---- Tracker: GitHub Issues ------------------------------------------------
#
# Every tracker call goes through this class. A repo on another tracker
# (Entire Trails) needs a class with the same methods.

ISSUE_FIELDS = """
  number title body url state
  author { login }
  labels(first: 30) { nodes { name } }
  parent { number }
  subIssues(first: 100) { nodes { number state } }
  blockedBy(first: 50) { nodes { number state } }
  closedByPullRequestsReferences(first: 10, includeClosedPrs: false) { nodes { number state headRefName } }
"""


def section_refs(body, heading):
    """Issue numbers under a `## <heading>` section of a markdown body."""
    m = re.search(rf"^#+\s*{re.escape(heading)}\s*$(.*?)(?=^#+\s|\Z)", body or "", re.M | re.S | re.I)
    if not m:
        return []
    return [int(n) for n in re.findall(r"(?<![\w/])#(\d+)\b", m.group(1))]


CLOSING_WORDS = r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)"


class GitHub:
    """GitHub Issues as the tracker, and GitHub for every PR."""

    source = "GitHub"
    # A spec PR's `Closes #n` lines close the tickets when it merges.
    closes_on_merge = True

    def __init__(self, repo):
        self.repo = repo
        self.owner, self.name = repo.github.split("/")
        self._login = None

    @staticmethod
    def ref(number):
        """How a PR body or a message names this tracker's issue."""
        return f"#{number}"

    @staticmethod
    def mentions(body, number):
        return bool(re.search(rf"(?<![\w/])#{number}\b", body))

    @staticmethod
    def closed_by(body):
        """Issue numbers a PR body closes with a closing line (`Closes #n`)."""
        return {int(n) for n in re.findall(rf"^\s*{CLOSING_WORDS}\s+#(\d+)\b", body, re.I | re.M)}

    def _gh(self, *args, stdin=None):
        return run(["gh", *args], self.repo.path, stdin=stdin, timeout=GH_TIMEOUT).stdout

    def _r(self):
        return ["--repo", self.repo.github]

    def _graphql(self, query, **variables):
        args = ["api", "graphql", "-f", f"query={query}"]
        for k, v in variables.items():
            args += ["-F" if isinstance(v, int) else "-f", f"{k}={v}"]
        data = json.loads(self._gh(*args))
        require(not data.get("errors"), f"GitHub GraphQL error: {data.get('errors')}")
        return data["data"]

    @staticmethod
    def _issue(node):
        body = node.get("body") or ""
        parent = (node.get("parent") or {}).get("number")
        if parent is None:
            refs = section_refs(body, "Parent")
            parent = refs[0] if refs else None
        blocked = {n["number"]: n["state"] for n in node["blockedBy"]["nodes"]}
        for n in section_refs(body, "Blocked by"):
            blocked.setdefault(n, None)  # only in the body; state unknown until asked
        return {
            "number": node["number"],
            "title": node["title"],
            "body": body,
            "url": node["url"],
            "state": node["state"],
            "author": (node.get("author") or {}).get("login"),
            "labels": [l["name"] for l in node["labels"]["nodes"]],
            "parent": parent,
            "sub_issues": {n["number"]: n["state"] for n in node["subIssues"]["nodes"]},
            "blocked_by": blocked,
            "closing_prs": [{"number": p["number"], "head": p["headRefName"]}
                            for p in node["closedByPullRequestsReferences"]["nodes"] if p["state"] == "OPEN"],
        }

    def issue(self, number):
        q = f"query($owner: String!, $name: String!, $n: Int!) {{ repository(owner: $owner, name: $name) {{ issue(number: $n) {{ {ISSUE_FIELDS} }} }} }}"
        node = self._graphql(q, owner=self.owner, name=self.name, n=int(number))["repository"]["issue"]
        require(node is not None, f"no issue #{number} in {self.repo.github}")
        return self._issue(node)

    def queue(self, label):
        q = (f"query($owner: String!, $name: String!, $label: String!) {{ repository(owner: $owner, name: $name) {{"
             f" issues(states: OPEN, labels: [$label], first: 100, orderBy: {{field: CREATED_AT, direction: ASC}}) {{ nodes {{ {ISSUE_FIELDS} }} }} }} }}")
        nodes = self._graphql(q, owner=self.owner, name=self.name, label=label)["repository"]["issues"]["nodes"]
        return [self._issue(n) for n in nodes]

    def issue_state(self, number):
        return json.loads(self._gh("issue", "view", str(number), *self._r(), "--json", "state"))["state"]

    def comments(self, number):
        data = json.loads(self._gh("issue", "view", str(number), *self._r(), "--json", "comments"))
        return [{"author": (c.get("author") or {}).get("login"), "body": c["body"], "created": c["createdAt"]}
                for c in data["comments"]]

    def login(self):
        if self._login is None:
            self._login = self._gh("api", "user", "--jq", ".login").strip()
        return self._login

    def comment(self, kind, number, body):
        self._gh(kind, "comment", str(number), *self._r(), "--body-file", "-", stdin=f"{MARKER}\n{body}")

    def pr_view(self, number):
        return json.loads(self._gh("pr", "view", str(number), *self._r(), "--json", "number,url,state,isDraft,baseRefName"))

    def pr_for_head(self, branch):
        prs = json.loads(self._gh("pr", "list", *self._r(), "--head", branch, "--state", "open",
                                  "--json", "number,url,baseRefName"))
        require(len(prs) <= 1, f"more than one open PR from {branch}")
        return prs[0] if prs else None

    def pr_create(self, base, head, title, body, draft, spec=None):
        """Open a PR. `spec` is set for a spec's PR into the base branch."""
        args =["pr", "create", *self._r(), "--base", base, "--head", head, "--title", title, "--body-file", "-"]
        if draft:
            args.append("--draft")
        url = self._gh(*args, stdin=body).strip().splitlines()[-1]
        m = re.search(r"/pull/(\d+)$", url)
        require(m, f"gh pr create printed no PR URL: {url}")
        return {"number": int(m.group(1)), "url": url}

    def pr_edit_body(self, number, body):
        self._gh("pr", "edit", str(number), *self._r(), "--body-file", "-", stdin=body)

    def pr_merge(self, number, method):
        self._gh("pr", "merge", str(number), *self._r(), f"--{method}")

    def pr_close(self, number):
        self._gh("pr", "close", str(number), *self._r())


# ---- Tracker: Entire Trails ------------------------------------------------
#
# Issues are trails; code and PRs stay on GitHub. A trail has no labels,
# sub-issues or dependency links, so they come from body conventions
# (docs/agents/issue-tracker.md in the repo):
#
#   Triage: ready-for-agent      first line: the label
#   Part of trail 49 (...)       a ticket's spec
#   Blocked by: 51, 52           blockers; `none` for none
#   ## Tickets                   in a spec: one `- [ ] 51 Title` line per ticket
#
# Ticket PRs into factory/spec-<n> are plain GitHub PRs. The spec branch is
# linked to the spec trail as its change, so its PR is Entire's shadow PR and
# the owner merges it with `entire trail merge`, through the trail's gates.
#
# The factory writes nothing to a trail itself: trail bodies can come back
# partial (`isPossiblyPartial`), so a rewrite could lose text, and comment
# writes refuse in agent sessions. Notes for a trail go to a PR when there is
# one, and otherwise to <state>/trail-notes.md.

SHADOW_MARKER = re.compile(r"<!--\s*entire-shadow-pr.*?-->", re.S)


def triage_role(body):
    for line in (body or "").splitlines():
        if line.strip():
            m = re.match(r"\s*Triage\s*:\s*([\w-]+)", line, re.I)
            return m.group(1).lower() if m else None
    return None


def trail_parent(body):
    m = re.search(r"^\s*Part of trail (\d+)\b", body or "", re.I | re.M)
    if m:
        return int(m.group(1))
    m = re.search(r"^#+\s*Parent\s*$\s*Trail (\d+)\b", body or "", re.I | re.M)
    return int(m.group(1)) if m else None


UNNUMBERED = -1  # a blocker the line names in words, such as the owner's go-ahead


def trail_blockers(body):
    """{trail number: None} from the `Blocked by:` line; None = state unknown."""
    m = re.search(r"^\s*Blocked by\s*:\s*(.*)$", body or "", re.I | re.M)
    if not m:
        return {}
    text = re.split(r"[.(;]", m.group(1), maxsplit=1)[0]
    blockers = {int(n): None for n in re.findall(r"\b(\d+)\b", text)}
    words = re.sub(r"\b(?:trails?|and|none|\d+)\b|[#,\s]", "", text, flags=re.I)
    if words:
        blockers[UNNUMBERED] = "OPEN"
    return blockers


def trail_tickets(body):
    """Ticket trail numbers in a spec's `## Tickets` section, sub-headings included."""
    m = re.search(r"^##\s+Tickets\s*$(.*?)(?=^##?\s|\Z)", body or "", re.M | re.S)
    if not m:
        return []
    return [int(n) for n in re.findall(r"^\s*[-*]\s*(?:\[[ xX]\]\s*)?(?:trail\s*)?#?(\d+)\b", m.group(1), re.M | re.I)]


class Entire(GitHub):
    source = "Entire"
    # Trails don't close from a PR body; the owner closes them after the merge.
    closes_on_merge = False

    def __init__(self, repo):
        super().__init__(repo)
        self.forge_repo = repo.entire
        self.project = "/".join(repo.entire.split("/")[:2])
        self._trails = None  # open trails of this repo, by number, from one list
        self._shown = {}     # `trail show` answers, by number

    @staticmethod
    def ref(number):
        return "an unnumbered blocker" if number == UNNUMBERED else f"trail {number}"

    @staticmethod
    def mentions(body, number):
        return bool(re.search(rf"\btrails?\s+(?:\d+\s*,\s*|\d+\s+and\s+)*{number}\b", body, re.I))

    @staticmethod
    def closed_by(body):
        return set()

    def _entire(self, *args):
        return run(["entire", "trail", *args], self.repo.path).stdout

    def _open_trails(self):
        if self._trails is None:
            self._trails, token = {}, None
            while True:
                args = ["list", "--project", self.project, "--repo", self.forge_repo,
                        "--status", "open", "--limit", "100", "--json"]
                if token:
                    args += ["--page-token", token]
                page, _ = json.JSONDecoder().raw_decode(self._entire(*args).lstrip())
                for t in page.get("items") or []:
                    self._trails[t["number"]] = t
                token = page.get("nextPageToken")
                if not token:
                    break
        return self._trails

    def _full(self, number):
        """`trail show` of one trail, once per run."""
        if number not in self._shown:
            try:
                self._shown[number] = json.loads(
                    self._entire("show", str(number), "--project", self.project, "--json"))
            except Refused as e:
                raise Refused(f"no trail {number} in {self.project}: {e}")
        return self._shown[number]

    def _show(self, number):
        return self._open_trails().get(number) or self._full(number)

    def _changes(self, number):
        """This repo's changes on a trail. `list` leaves out merged ones; `show` has them all."""
        return [c for c in self._full(number).get("changes") or []
                if c.get("repository") == self.forge_repo.split("/")[-1]]

    def _state(self, number):
        if number == UNNUMBERED:
            return "OPEN"
        if number in self._open_trails():
            return "OPEN"
        return "OPEN" if self._show(number).get("status") == "open" else "CLOSED"

    def _issue(self, t):
        body = t.get("body") or ""
        role = triage_role(body)
        tickets = trail_tickets(body)
        parent = trail_parent(body)
        # A change on the ticket or its spec builds the ticket outside the
        # factory. A merged one counts too: a merge leaves its trails open.
        builders = []
        if parent and not tickets:
            builders = [c for n in (t["number"], parent) for c in self._changes(n)
                        if c.get("status") in {"open", "merged"}]
        return {
            "number": t["number"],
            "title": t["title"],
            "body": body,
            "url": t.get("url") or f"https://entire.com/{self.project}/-/trails/{t['number']}",
            "state": "OPEN" if t.get("status") == "open" else "CLOSED",
            "author": None,
            "labels": [role] if role else [],
            "parent": None if tickets else parent,
            "sub_issues": {n: self._state(n) for n in tickets},
            "blocked_by": trail_blockers(body),
            "closing_prs": [{"number": c.get("number"), "head": c.get("branch") or "",
                             "ref": f"trail change {c.get('repository')}/{c.get('number')} ({c.get('status')})"}
                            for c in builders],
        }

    def issue(self, number):
        return self._issue(self._show(int(number)))

    def queue(self, label):
        trails = sorted(self._open_trails().values(), key=lambda t: t.get("createdAt") or "")
        return [self._issue(t) for t in trails if triage_role(t.get("body")) == label]

    def issue_state(self, number):
        return self._state(int(number))

    def comments(self, number):
        # Trail discussions are for people, and their JSON names no login to
        # trust, so the factory doesn't quote them.
        return []

    def comment(self, kind, number, body):
        if kind == "pr":
            return super().comment(kind, number, body)
        notes = self.repo.state / "trail-notes.md"
        notes.parent.mkdir(parents=True, exist_ok=True)
        with notes.open("a") as f:
            f.write(f"\n## {now()}: trail {number}\n\n{body.strip()}\n")
        print(f"note for trail {number} in {notes}", file=sys.stderr)

    def pr_create(self, base, head, title, body, draft, spec=None):
        if spec is None:
            return super().pr_create(base, head, title, body, draft)
        # A spec branch becomes the spec trail's change; Entire opens its
        # draft shadow PR on GitHub.
        require(draft, "an Entire spec PR opens as a draft shadow PR")
        self._entire("link", str(spec), "--branch", head)
        pr = None
        for _ in range(12):
            pr = self.pr_for_head(head)
            if pr:
                break
            time.sleep(5)
        require(pr, f"Entire linked {head} to trail {spec}, but no shadow PR showed up within a minute")
        self._gh("pr", "edit", str(pr["number"]), *self._r(), "--title", title)
        self.pr_edit_body(pr["number"], body)
        return {"number": pr["number"], "url": pr["url"]}

    def pr_edit_body(self, number, body):
        """Keep Entire's hidden shadow-PR marker when replacing a body."""
        current = json.loads(self._gh("pr", "view", str(number), *self._r(), "--json", "body"))["body"] or ""
        marker = SHADOW_MARKER.search(current)
        if marker and marker.group(0) not in body:
            body = body.rstrip() + "\n\n" + marker.group(0) + "\n"
        super().pr_edit_body(number, body)


TRACKERS = {"github": GitHub, "entire": Entire}


def tracker(repo):
    return TRACKERS[repo.tracker](repo)


# ---- Files -----------------------------------------------------------------

_locks = {}


def _lock(directory):
    key = str(directory)
    if key not in _locks:
        _locks[key] = open(directory / ".lock", "w")
        fcntl.flock(_locks[key], fcntl.LOCK_EX)


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def job_dir(repo, job_id):
    return repo.jobs / job_id


def read_job(repo, job_id):
    """A job's current state, without taking its lock. For reading only."""
    d = job_dir(repo, job_id)
    require((d / "job.json").exists(), f"no job {job_id} in {repo.name}")
    return json.loads((d / "job.json").read_text())


def load_job(repo, job_id):
    """Read a job to change it, holding its lock until this process exits."""
    d = job_dir(repo, job_id)
    require((d / "job.json").exists(), f"no job {job_id} in {repo.name}")
    _lock(d)
    return json.loads((d / "job.json").read_text())


def save_job(repo, job):
    save_json(job_dir(repo, job["id"]) / "job.json", job)


def all_jobs(repo):
    """A snapshot of every job in the repo, without locks."""
    if not repo.jobs.exists():
        return []
    return [read_job(repo, p.name) for p in sorted(repo.jobs.iterdir()) if (p / "job.json").exists()]


def running_everywhere():
    """Job ids holding a concurrency slot, across every repo's state."""
    busy = []
    if not STATE.exists():
        return busy
    for path in sorted(STATE.glob("*/jobs/*/job.json")):
        job = json.loads(path.read_text())
        if job["stage"] not in TERMINAL | WAITING:
            busy.append(f"{job['repo']}/{job['id']}")
    return busy


def resolve_job(repo, arg):
    """A job by id or ticket number, locked for changing."""
    if arg.isdigit():
        matches = [j for j in all_jobs(repo) if j["issue"] == int(arg) and j["kind"] == "ticket"]
        require(matches, f"no ticket job for #{arg} in {repo.name}")
        arg = matches[0]["id"]
    return load_job(repo, arg)


def spec_dir(repo, number):
    return repo.specs / str(number)


def load_spec(repo, number):
    d = spec_dir(repo, number)
    require((d / "spec.json").exists(), f"no spec #{number} in {repo.name}'s factory state")
    _lock(d)
    return json.loads((d / "spec.json").read_text())


def save_spec(repo, spec):
    save_json(spec_dir(repo, spec["spec"]) / "spec.json", spec)


def first_line(path):
    return path.read_text().split("\n", 1)[0].strip() if path.exists() else None


def header(path):
    """KEY: value lines at the top of an agent's file, up to the first blank line."""
    fields = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            break
        key, _, value = line.partition(":")
        fields[key.strip().upper()] = value.strip()
    return fields


def section(path, heading):
    """Body of a `## heading` section, or None."""
    m = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", path.read_text(), re.M | re.S)
    return m.group(1).strip() if m else None


def verdict(path):
    line = first_line(path)
    if line is None:
        return "pending"
    m = re.fullmatch(r"VERDICT:\s*(PASS|CHANGES)", line)
    return m.group(1) if m else "invalid"


def quote(text):
    return "\n".join("> " + line for line in (text.strip() or "(empty)").splitlines())


# ---- Cost from Claude Code transcripts -------------------------------------


def transcripts_dir():
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    return config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(HOME))


def _prompt_text(line):
    content = json.loads(line)["message"]["content"]
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in content if isinstance(b, dict))


def cost_of(needle):
    """API-equivalent cost of every subagent whose first prompt contains `needle`.

    Claude Code writes each subagent's messages, with model and token usage, to
    <config>/projects/<project>/<session>/subagents/agent-<id>.jsonl. Every
    factory prompt starts with `Job folder: <path>/` or `Spec folder: <path>/`.
    The transcript format isn't a documented interface. Returns
    (usd, [models with no price in config.json]).
    """
    prices = CONFIG["prices_usd_per_mtok"]
    total, unpriced = 0.0, set()
    for path in transcripts_dir().glob("*/subagents/agent-*.jsonl"):
        with path.open() as f:
            first = f.readline()
            try:
                if not first or needle not in _prompt_text(first):
                    continue
            except (ValueError, KeyError, TypeError):
                continue
            usage_by_message = {}
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                msg = entry.get("message")
                if entry.get("type") == "assistant" and isinstance(msg, dict) and msg.get("usage"):
                    usage_by_message[msg.get("id")] = (msg.get("model", ""), msg["usage"])
        for model, u in usage_by_message.values():
            tokens = (u.get("input_tokens", 0) + u.get("output_tokens", 0)
                      + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0))
            if tokens == 0:
                continue
            model = re.sub(r"\[.*\]$", "", model)
            if model not in prices:
                unpriced.add(model)
                continue
            p = prices[model]
            split = u.get("cache_creation") or {}
            write_1h = split.get("ephemeral_1h_input_tokens", 0)
            write_5m = u.get("cache_creation_input_tokens", 0) - write_1h
            total += (u.get("input_tokens", 0) * p["input"]
                      + u.get("output_tokens", 0) * p["output"]
                      + write_5m * p["cache_write_5m"]
                      + write_1h * p["cache_write_1h"]
                      + u.get("cache_read_input_tokens", 0) * p["cache_read"]) / 1e6
    return round(total, 2), sorted(unpriced)


def fail(prog, msg, code=1):
    print(f"{prog}: {msg}", file=sys.stderr)
    sys.exit(code)
