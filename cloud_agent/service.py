import fcntl
import hashlib
import json
import os
import posixpath
import re
import textwrap
import shlex
import threading
import time
import uuid
from contextlib import contextmanager, suppress

from dbos import DBOS, SetWorkflowID

from . import changes, insights, jobs, loop, reading, repos
from .github import Reconnect
from .automations import Automations
from .projects import MAX_GOAL, Projects
from .connectors import ConnectorView
from .context import CAPS, TaskView, task_scope
from .events import EventLog
from .git import git, patch_since, paths
from .live import LiveView
from .testing import Testing

# what a repository says to agents, read at the start of each stretch of work (at most this many characters each)
NOTE_FILES = ("AGENTS.md", "CLAUDE.md")
NOTE_LIMIT = 20_000
SETUP_SCRIPT = ".cloud-agent/setup.sh"
SETUP_TIMEOUT = 600
# how often a Task is taken up again by itself after a fault
RESUMES = 2
# seconds before the first of these, twice that before the second, so that a passing fault can pass
RETRY_WAIT = 15
# seconds of a Sandbox's life after which nothing new is started; it removes itself at 90 minutes
HAND_OFF_AFTER = 80 * 60
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")  # whose comments count on a public repository
TIME_UP = "the Sandbox reached its time limit; Continue to carry on in a new one"
# what begins a new stretch of work, with its own resumes
_NEW_WORK = ("continued", "followup")
# how many Tasks work at once; the others queue (a Sandbox is heavy for the Host)
MAX_RUNNING = 3
# a finished Task's Sandbox stays usable this long once nobody uses it, and never past this age
KEEP_IDLE = 30 * 60
PR_POLL, PR_WATCH = 10 * 60, 30 * 86400  # how often an open pull request is asked about, and until when
KEEP_MAX = 90 * 60
_ACTIVE = ("queued", "running")
_RESULT = ("pull_request_opened", "no_changes")  # endings a dependent Task may start after
# DBOS is one per process, so one service at a time is the live one
_live = None


def _joined(events, repo=None):
    """The Track branch this Task commits to in a repository, else None: it works there on a branch of its own."""
    primary = events[0]["repo"]
    return next((e["branch"] for e in reversed(events)
                 if e["type"] == "joined" and e.get("repo", primary) == (repo or primary)), None)


def _waiting(events):
    """Whether the latest work asked of a Task in a Track has not had its turn yet."""
    if not events[0].get("track"):
        return False
    for event in reversed(events):
        if event["type"] in ("released", "finished"):
            return False
        if event["type"] in ("submitted", "followup"):
            return True
    return False


def _folders(names):
    """[(repository, folder)] for a Coordinator, whose repositories may have different owners; "" when there is one."""
    if len(names) == 1:
        return [(names[0], "")]
    short = [name.rstrip("/").split("/")[-1] for name in names]
    return [(name, end if short.count(end) == 1 else name.strip("/").replace("/", "__")) for name, end in zip(names, short)]


@DBOS.workflow(name="cloud-agent-task")
def _task_workflow(task_id):
    # DBOS runs this again after the Host was stopped; the Event log says where to carry on.
    # Only the workflow of the latest stretch of work may do so
    if DBOS.workflow_id == _live._workflow_id(task_id):
        _live._drive(task_id)


class TaskService(LiveView):
    """The one public way to submit Tasks and see what happened to them."""

    def __init__(self, db_path, provider, new_sandbox, github, clock=time.monotonic, max_running=MAX_RUNNING,
                 providers=None, risky=None, keep=False, output_limits=None, context=None, connectors=None, prices=None, alerts=None, exporter=None, failures=None):
        self.log = EventLog(db_path, **(output_limits or {}))
        self.log.prune_outputs()
        self.automations = Automations(db_path)
        self.projects = Projects(db_path)
        self.context = context  # the Context items, when this Host can search them
        self.alerts = alerts  # the Alert rules, when this Host has them
        self.failures = failures  # the Failure log, when this Host has one
        self.exporter = exporter  # the OTLP export of the Insights, when set
        if alerts:
            alerts.probe = self.probe
        self.connectors = connectors  # the Connectors (remote MCP servers), when this Host has a registry
        self.provider = provider  # for Tasks that name none
        self.providers = providers  # each person's own
        self.prices = prices
        self.risky = risky  # each person's own list of Risky commands
        self.new_sandbox = new_sandbox
        self.github = github
        self.clock = clock
        if max_running < 1:
            raise ValueError("at least one Task must be allowed to run")
        self.max_running = max_running
        self.keep = keep  # whether a Sandbox outlives its work, for the editor
        self._boxes = {}  # Task id -> its Sandbox, while it is kept
        self._boxes_lock = threading.Lock()
        self._opening = set()  # Tasks whose Sandbox is being started for looking around
        self._pushing = set()  # Tasks whose Hand edits are being pushed
        self._closing = threading.Event()
        self._deciding = threading.Lock()
        self._talking = threading.RLock()  # a person and a finished Task may both ask the Coordinator for a turn
        self._tracks = threading.RLock()  # one decision at a time about whose turn it is in a Track
        if keep:
            threading.Thread(target=self._sweeper, daemon=True).start()
        self._activate()

    def submit(self, repo, request, wait=True, creator=None, provider=None, review=False, ask=False, attach=(), items=(),
               from_branch=None, direct=False, project=None, track=None, needs=(), merge=None):
        """Queue a Task and return its id once it has ended, or at once with wait=False.

        Failures are recorded, not raised."""
        self._activate()
        self._owned(creator, provider)
        attach = list(attach)
        repos.plan(repo, attach)  # refuses what cannot work, before anything starts
        if project:
            found = self.projects.get(project)
            if not found or found["creator"] != creator:
                raise ValueError("no such Project")
            if found["archived"]:
                raise ValueError("this Project is archived")
            if ask:
                raise ValueError("a question is not part of a Project")
            outside = [r for r in [repo, *attach] if r not in found["repos"]]
            if outside:
                raise ValueError(f"not in this Project's repositories: {', '.join(outside)}")
            if direct:
                raise ValueError("a Task in a Project works on its Track's branch")
        needs = list(dict.fromkeys(needs))
        if needs:  # it sees their work on the branch they share, so it joins their Track
            firsts = [next(iter(self.events(n)), {}) for n in needs]
            if not project or any((f.get("project"), f.get("repo")) != (project, repo) or not f.get("track") for f in firsts):
                raise ValueError("a Task can wait only for Tasks of its own Project and repository")
            if any(self.task(n)["dropped"] for n in needs):
                raise ValueError("a Task cannot wait for a dropped one")
            tracks = {f["track"] for f in firsts} | ({track} if track else set())
            if len(tracks) > 2:
                raise ValueError("a Task can bring together two Tracks at most")
            if len(tracks) > 1 and attach:
                raise ValueError("a Task that needs two Tracks works on one repository")
            track = track or firsts[0]["track"]  # the other's branch is merged into this one before it starts
        if track:
            if not project:
                raise ValueError("a Track is for a Project's Tasks")
            if from_branch:
                raise ValueError("a Task that joins a Track starts from the Track's branch")
            if not merge and not any((e["project"], e["repo"]) == (project, repo) for e in self._track(track).values()):
                raise ValueError("no such Track in this Project for that repository")
        elif project:
            track = uuid.uuid4().hex[:10]
        github = self.github.as_(creator)
        try:
            refused = github.unreachable([repo, *attach])
        except Reconnect as error:
            raise ValueError(str(error)) from None
        if refused:
            raise ValueError(f"your GitHub sign-in cannot read: {', '.join(refused)}")
        if from_branch:
            if ask:
                raise ValueError("a question reads the default branch")
            if not re.fullmatch(r"(?!-)(?!.*\.\.)[A-Za-z0-9._/-]+", from_branch):
                raise ValueError(f"{from_branch!r} is not a branch name")
            try:
                github.head(repo, from_branch)
            except Exception as error:
                raise ValueError(f"cannot start from branch {from_branch} of {repo}: is it pushed?") from error
        if direct:
            if not from_branch:
                raise ValueError("committing to a branch takes the branch to commit to")
            for each in (repo, *attach):  # the same branch in every repository
                try:
                    default = github.branches(each)["default"]
                    github.head(each, from_branch)
                except Exception as error:
                    raise ValueError(f"cannot commit to branch {from_branch} of {each}: is it pushed?") from error
                if default == from_branch:
                    raise ValueError("the agent does not commit straight to the default branch: it opens a pull request")
        task_id = uuid.uuid4().hex[:12]
        if items and self.context is None:
            raise ValueError("this Host does not keep Context items")
        for item in items:  # refused whole, before the Task exists, if any is not acceptable
            self.context.check(item.get("name"), item.get("title", ""), item.get("text"), item.get("data"))
        for item in items:
            self.context.add(repo, item.get("title", ""), item.get("text"), creator, name=item.get("name"), task=task_id,
                             data=item.get("data"))
        self.log.append(task_id, "submitted", repo=repo, request=request, creator=creator, provider=provider,
                        **({"kind": "ask"} if ask else {}), **({"attach": attach} if attach else {}),
                        **({"from_branch": from_branch} if from_branch else {}), **({"direct": True} if direct else {}),
                        **({"project": project} if project else {}), **({"track": track} if track else {}), **({"needs": needs} if needs else {}), **({"merge": merge} if merge else {}))
        if review:
            self.log.append(task_id, "mode", mode="review")
        self._start(task_id, task_id, wait)
        return task_id

    def follow_up(self, task_id, message, wait=True):
        """Ask for more work on a Task at rest: further commits on its pull request, another go at work that ended
        without one (its saved changes come along), or a further question."""
        self._activate()
        task = self.task(task_id)
        if task["status"] in (*_ACTIVE, "paused"):
            raise ValueError(f"Task {task_id} is not at rest")
        self._not_pushing(task_id)
        if not message.strip():
            raise ValueError("say what the follow-up should do")
        self.log.append(task_id, "followup", text=message)
        self._start(task_id, self._workflow_id(task_id), wait)

    def _lost(self, task_id):
        """The Task, if it ended without a result and the Owner has not yet said to drop it."""
        self._activate()
        task = self.task(task_id)
        if not task["project"] or task["status"] in (*_ACTIVE, "paused", *_RESULT) or task["dropped"]:
            raise ValueError("only a Project's Task that ended without a result can be retried or dropped")
        return task

    def retry(self, task_id, wait=True):
        task = self._lost(task_id)
        self.follow_up(task_id, f"Try again: the last run ended {task['status']}, without a result. {task['reason'] or ''}", wait)

    def drop(self, task_id):
        """Give up a Task and all that needs it, directly or not. What already delivered keeps its work."""
        project = self._lost(task_id)["project"]
        with self._tracks:
            chain = {task_id}
            # a Task needs only earlier ones, so one pass in the order they were made finds them all
            for task in sorted((t for t in self.tasks() if t["project"] == project), key=lambda t: t["created"]):
                if chain.intersection(task["needs"]):
                    chain.add(task["id"])
            for other in chain:
                task = self.task(other)
                if other != task_id and (task["status"] in _RESULT or task["dropped"]):
                    continue
                self.log.append(other, "dropped")
                if task["status"] in _ACTIVE:
                    self.stop(other)
                elif task["status"] == "paused":
                    self._finish(other, "stopped", reason="dropped with a Task it needs")

    def _track_at_rest(self, project_id, person, track):
        """For the Owner, when nothing in a Track is active: (its Tasks, [(repo, Task, branch)] of open pull requests)."""
        self._activate()
        project = self.projects.get(project_id)
        if not project or project["creator"] != person:
            raise ValueError("no such Project")
        if project["archived"]:
            raise ValueError("this Project is archived")
        tasks = [t for t in self.tasks() if t["project"] == project_id and t["track"] == track]
        if not tasks:
            raise ValueError("no such Track in this Project")
        if any(t["status"] in (*_ACTIVE, "paused") for t in tasks):
            raise ValueError("a Task in this Track is still working, waiting or paused")
        latest = {}  # repository -> (when, Task, branch) of the pull request the Track has there now
        for t in tasks:
            events = self.events(t["id"])
            for repo, _ in repos.of(events[0]):
                if self._has_pr(events, repo):
                    found = (self.log.last_time(t["id"], "finished") or 0, t["id"], self._branch(t["id"], repo, events))
                    latest[repo] = max(latest.get(repo, found), found)
        github = self.github.as_(person)
        try:
            found = [(repo, task_id, branch) for repo, (_, task_id, branch) in latest.items()
                     if github.pull_request_info(repo, branch)["state"] == "open"]
        except Reconnect as error:
            raise ValueError(str(error)) from None
        if not found:
            raise ValueError("this Track has no open pull request")
        return tasks, found

    def update_track(self, project_id, person, track, wait=False):
        """Bring the default branch into a Track. GitHub merges what merges cleanly; a conflict starts a Task that
        resolves it. Return the ids of those Tasks."""
        tasks, found = self._track_at_rest(project_id, person, track)
        github, started = self.github.as_(person), []
        newest = max(tasks, key=lambda t: t["created"])
        for repo, _, branch in found:
            try:
                state, default, commit = github.merge_default(repo, branch)
            except Reconnect as error:
                raise ValueError(str(error)) from None
            if state != "conflict":
                continue
            started.append(self.submit(
                repo, f"Resolve the conflicts from merging {default} into this Track's branch\n\nThe merge is already "
                "in your working copy. Find every conflict (lines starting <<<<<<<, and files one side deleted) and "
                "resolve it, keeping what both sides meant. Change nothing else, and do not commit.",
                wait=wait, creator=person, provider=newest["provider"], project=project_id, track=track,
                merge={"branch": default, "commit": commit}))
        return started

    def ready_track(self, project_id, person, track):
        """The Owner says a Track is done: it is brought up to date, and its pull requests are taken out of draft.
        Return their URLs."""
        if self.update_track(project_id, person, track):
            raise ValueError("the default branch conflicts with this Track: a Task is resolving it. "
                             "Mark it ready again once that is done.")
        _, found = self._track_at_rest(project_id, person, track)
        github, urls = self.github.as_(person), []
        try:
            for repo, task_id, branch in found:
                urls.append(github.mark_ready(repo, branch))
                self.log.append(task_id, "marked_ready", pull_request=urls[-1])
        except Reconnect as error:
            raise ValueError(str(error)) from None
        return urls

    def _not_pushing(self, task_id):
        if task_id in self._pushing:
            raise ValueError("your changes are being pushed: try again in a moment")

    def switch_provider(self, task_id, name):
        """Carry on a paused Task with another of its creator's Providers (then resume it)."""
        self._activate()
        task = self.task(task_id)
        if task["status"] != "paused":
            raise ValueError(f"Task {task_id} is not paused")
        self._owned(task["creator"], name)
        self.log.append(task_id, "provider_switched", name=name)

    def _owned(self, person, name):
        if name is not None and not (self.providers and any(
                p["name"] == name for p in self.providers.names(person))):
            raise ValueError(f"Add a model provider in Settings first" if not name else f"{person} has no Provider named {name}")

    def _gh(self, task_id):
        """GitHub as the Task's Owner: their token, nobody else's."""
        return self.github.as_(self.events(task_id)[0].get("creator"))

    def _risky_for(self, task_id):
        creator = self.events(task_id)[0].get("creator")
        return self.risky.get(creator) if self.risky and creator else None

    def _provider_for(self, task_id):
        events = self.events(task_id)
        name = events[0].get("provider")
        for event in events:
            if event["type"] == "provider_switched":
                name = event["name"]
        if name is None:
            if self.provider is None:
                raise loop.NeedsPerson("this Task has no Provider: switch to one of yours")
            return self.provider
        try:
            return self.providers.build(events[0]["creator"], name)
        except KeyError:
            raise loop.NeedsPerson(f"the Provider {name} no longer exists: switch to another") from None
        except RuntimeError as error:
            raise loop.NeedsPerson(str(error)) from None

    def approve(self, task_id, allow, wait=False):
        """Answer the Risky command a Task is waiting to run; a Task paused by waiting carries on."""
        self._activate()
        task = self.task(task_id)
        if not task["pending_approval"]:
            raise ValueError(f"Task {task_id} is not waiting for approval")
        self.log.append(task_id, "approval", id=task["pending_approval"]["id"], allow=bool(allow))
        if task["status"] == "paused":
            self.resume(task_id, wait=wait)

    def set_mode(self, task_id, mode):
        """Switch a working Task between review mode (edits are summarised for you) and auto."""
        self._at_work(task_id)
        if mode not in ("review", "auto"):
            raise ValueError("the mode is review or auto")
        self.log.append(task_id, "mode", mode=mode)

    def review(self, task_id, path, decision):
        """Accept an edit made in review mode, or reject it: the agent's file is reverted and tests rerun."""
        self._at_work(task_id)
        everything = self.events(task_id)
        events = loop.since_followup(everything)
        open_paths = {f["path"] for e in events if e["type"] == "change" for f in e["files"]}
        for e in events:
            if e["type"] == "review" and e["decision"] == "accept" or e["type"] == "reverted":
                open_paths.discard(e["path"])
            elif e["type"] == "change":
                open_paths |= {f["path"] for f in e["files"]}
        open_paths -= {e["path"] for _, e in loop.pending_rejects(everything)}  # already decided
        if decision not in ("accept", "reject") or path not in open_paths:
            raise ValueError("accept or reject an edit that is listed and not yet decided")
        self.log.append(task_id, "review", path=path, decision=decision)

    def stop(self, task_id):
        """End a Task that is queued or working; it stops before its next step."""
        self._at_work(task_id)
        with self._tracks:  # so that it is not given its turn while it is being stopped
            self.log.append(task_id, "stop_requested")
            if _waiting(self.events(task_id)):  # nothing runs it, so nothing else would end it
                self._finish(task_id, "stopped", reason="stopped by the person who created it")

    def trash(self, task_id, deleted=True):
        """Put a Task in the trash, or take it out again; nothing of it is removed."""
        if deleted and self.task(task_id)["status"] in _ACTIVE:
            raise ValueError("stop the Task first")
        self.log.append(task_id, "trashed" if deleted else "restored")
        self._next_in_track(task_id)

    def background(self, task_id):
        """The commands of a Task that went to the background, newest first, with what the running ones print now."""
        live = self.task(task_id)["status"] in _ACTIVE
        events = self.events(task_id)
        ended = {e["job"]: e for e in events if e["type"] == "job_ended"}
        with self._boxes_lock:
            box = self._boxes.get(task_id)
        found = []
        for job in (e for e in events if e["type"] == "job"):
            end = ended.get(job["job"])
            status = end["status"] if end else "running" if live else "lost"
            output = end.get("output", "") if end else ""
            if status == "running" and box:
                with suppress(Exception):  # it may be ending, or the Sandbox with it
                    output = jobs.output(box["sandbox"], job, 20_000)
            # bytes that are not text cannot be sent
            found.append({"job": job["job"], "command": job["command"], "status": status,
                          "exit_code": end.get("exit_code") if end else None,
                          "output": output.encode("utf-8", "replace").decode()})
        return found[::-1]

    def stop_job(self, task_id, number):
        """Stop one background command; the Task carries on, and the agent is told."""
        self._at_work(task_id)
        job = next((e for e in loop.open_jobs(self.events(task_id)) if e["job"] == number), None)
        with self._boxes_lock:
            box = self._boxes.get(task_id)
        if job is None or box is None:
            raise ValueError("that command is not running")
        self.log.append(task_id, "job_stop_requested", job=number)  # first, so that its end is known to be this
        jobs.kill(box["sandbox"], job)

    def message(self, task_id, text):
        """Tell a Task that is queued or working something; it reads it before its next step."""
        self._at_work(task_id)
        if not text.strip():
            raise ValueError("say something")
        self.log.append(task_id, "message", text=text)

    def _at_work(self, task_id):
        self._activate()
        if self.task(task_id)["status"] not in _ACTIVE:
            raise ValueError(f"Task {task_id} is not queued or working")

    def _stopped(self, task_id):
        events = self.events(task_id)
        since = events[max((i for i, e in enumerate(events) if e["type"] in _NEW_WORK), default=0):]
        return any(e["type"] == "stop_requested" for e in since)

    def resume(self, task_id, wait=True):
        """Continue a paused Task in a new Sandbox, once a person has dealt with the reason."""
        self._activate()
        if self.task(task_id)["status"] != "paused":
            raise ValueError(f"Task {task_id} is not paused")
        self._not_pushing(task_id)
        self.log.append(task_id, "continued")
        self._start(task_id, self._workflow_id(task_id), wait)

    def wait(self):
        """Wait for the Tasks that were interrupted when the Host last stopped; return their ids."""
        self._activate()
        interrupted, self._interrupted = self._interrupted, []
        for task_id in interrupted:
            workflow_id = self._workflow_id(task_id)
            if DBOS.get_workflow_status(workflow_id) is None:  # stopped before DBOS heard of it
                self._start(task_id, workflow_id, wait=False)
        for task_id in interrupted:
            self._await(task_id, self._workflow_id(task_id))
        return interrupted

    def editor(self, task_id, person):
        """(port on this machine, headers the Host must send) of a Task's editor; only its creator may ask."""
        return self._inside(task_id, person, "editor")[:2]

    def viewer(self, task_id, person):
        """(port, headers, query) of the live view of a Task's browser; only its creator may ask."""
        return self._inside(task_id, person, "viewer")

    def _inside(self, task_id, person, kind):
        if self.task(task_id)["creator"] != person:
            raise PermissionError(f"only the person who created a Task can open its {kind}")
        with self._boxes_lock:
            box = self._boxes.get(task_id)
            if box is None:
                raise KeyError(f"Task {task_id} has no Sandbox in use")
            box["last"] = self.clock()
            if not hasattr(box["sandbox"], kind):
                raise ValueError(f"this Sandbox has no {kind}")
            starting = box.setdefault("starting", threading.Lock())
        with starting:  # starting it can take a while: nothing else waits for this
            if kind not in box:
                box[kind] = box["sandbox"].__getattribute__(kind)()
        return box[kind]

    def has_editor(self, task_id):
        with self._boxes_lock:
            box = self._boxes.get(task_id)
        return box is not None and hasattr(box["sandbox"], "editor")

    def has_viewer(self, task_id):
        with self._boxes_lock:
            box = self._boxes.get(task_id)
        return box is not None and hasattr(box["sandbox"], "viewer")

    def take_over(self, task_id, on):
        """Take the browser from the agent (its calls are then refused), or give it back."""
        self._at_work(task_id)
        self.log.append(task_id, "browser_taken" if on else "browser_returned")

    def touch(self, task_id):
        with self._boxes_lock:
            if task_id in self._boxes:
                self._boxes[task_id]["last"] = self.clock()

    def sweep(self):
        """Remove the kept Sandboxes that have been idle too long, or are too old."""
        now = self.clock()
        with self._boxes_lock:
            gone = [t for t, b in self._boxes.items() if not b["working"]
                    and (now - b["last"] >= KEEP_IDLE or now - b["born"] >= KEEP_MAX)]
            boxes = [self._boxes.pop(t) for t in gone]
        for box in boxes:
            with suppress(Exception):  # one that will not go must not keep the rest
                box["manager"].__exit__(None, None, None)

    def _sweeper(self):
        turns = 0
        while not self._closing.wait(30):
            turns += 1
            if turns % 120 == 0:  # hourly: on a quiet Host nothing else removes what has expired
                with suppress(Exception):
                    self.log.prune_outputs()
                    if self.failures:
                        self.failures.prune()
            with suppress(Exception):
                self.sweep()
            with suppress(Exception):
                self.run_due()
            with suppress(Exception):
                self.poll_pull_requests()
            if self.alerts:
                with suppress(Exception):
                    self.alerts.tick()
            if self.exporter:
                with suppress(Exception):  # a vendor that is away must not stop the rest
                    self.exporter.tick()

    def probe(self, now):
        """What the alerts need that the counters do not hold: the Tasks that are at work, and how full storage is. Only
        Tasks with an event in the last hour are looked at, so that the cost does not grow with every Task there has been."""
        tasks, running = [], 0
        for task_id in self.log.recent(now - 3600):
            task = self.task(task_id)
            if task["status"] == "running":
                running += 1
            if task["status"] not in _ACTIVE and not task["pending_approval"]:
                continue
            figures = self.figures(task_id)
            asked = self.log.last_time(task_id, "approval_requested")
            tasks.append({"id": task_id, "owner": task["creator"], "steps": figures["steps"],
                          "compactions": figures["tokens"]["compactions"],
                          "usd": (figures["cost"] or {}).get("usd"),
                          "approval_wait": now - asked if task["pending_approval"] and asked else None})
        stored = max(self.log.stored_bytes() / self.log.output_host_bytes,
                     self.context._host_bytes() / CAPS["host_bytes"] if self.context else 0)
        return {"running": running, "max": self.max_running, "tasks": tasks, "storage": stored}

    def poll_pull_requests(self, now=None):
        """Ask GitHub about each open pull request, as the person whose Task it is: every 10 minutes at first, hourly
        after two days, and no more after a month. A merge or a close is recorded, and counted without the person."""
        now = time.time() if now is None else now
        for task_id, repo, branch, since, checked in self.log.watched():
            if now - since > PR_WATCH:
                self.log.unwatch(task_id, repo)
            elif now - checked >= (PR_POLL if now - since < 2 * 86400 else 3600):
                self.log.checked(task_id, repo, now)
                try:
                    with insights.working_for(self.events(task_id)[0].get("creator"), task_id):
                        info = self._gh(task_id).pull_request_state(repo, branch)
                except Exception:  # GitHub away, or the person must sign in again: the next round asks again
                    continue
                events = self.events(task_id)
                if info["state"] in ("merged", "closed"):
                    self.log.unwatch(task_id, repo)
                if info["state"] == "merged":
                    # a Hand edit is pushed as a commit by the agent's name, but it is a person's
                    human = info["human_commits"] + sum(e["type"] == "hand_edits_pushed" and e.get("repo", events[0]["repo"]) == repo
                                                       for e in events)
                    self.log.append(task_id, "pr_merged", repo=repo, human_commits=human)
                    insights.record("task", "pr", 0, "merged_edited" if human else "merged_clean", who=events[0].get("creator"))
                    self._pr_ended(task_id, events, "merged_edited" if human else "merged_clean")
                elif info["state"] == "closed":
                    self.log.append(task_id, "pr_closed", repo=repo)
                    insights.record("task", "pr", 0, "closed", who=events[0].get("creator"))
                    self._pr_ended(task_id, events, "closed")

    def _pr_ended(self, task_id, events, outcome):
        if self.alerts:
            self.alerts.notify("pr_ended", events[0].get("creator"), task_id, outcome)

    def _release(self, task_id):
        with self._boxes_lock:
            box = self._boxes.pop(task_id, None)
        if box:
            box["manager"].__exit__(None, None, None)

    def close(self):
        global _live
        if _live is self:
            self._closing.set()
            for task_id in list(self._boxes):
                self._release(task_id)
            with self._talking, self._tracks:
                DBOS.destroy()
                _live = None
            self._lock.close()

    @staticmethod
    def close_live():
        if _live:
            _live.close()

    def _activate(self):
        """Become the live service: from here on, interrupted Tasks are taken up again."""
        global _live
        if _live is self:
            return
        self.close_live()
        path = os.path.realpath(self.log.path)
        lock = open(f"{path}.lock", "w")
        try:
            # two services on one log would each run the other's Tasks as interrupted ones
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise RuntimeError(f"another service is already running on {path}") from None
        self._lock, _live = lock, self
        # noted before DBOS starts taking them up again, which may be quickly done
        self._interrupted = [t for t in self.log.tasks() if self.task(t)["status"] in _ACTIVE]
        # a fixed version, or changing the code would strand the Tasks that were running
        DBOS(config={"name": "cloud-agent", "system_database_url": f"sqlite:///{path}.dbos",
                     "application_version": "1", "log_level": "WARNING",
                     "notification_listener_polling_interval_sec": 0.1})  # also how long closing takes
        DBOS.launch()
        self._queue = DBOS.register_queue("tasks", worker_concurrency=self.max_running, polling_interval_sec=0.1)
        # their own, so that a Question never waits behind coding Tasks
        self._questions = DBOS.register_queue("questions", worker_concurrency=self.max_running, polling_interval_sec=0.1)
        for track in {self.log.read(t)[0].get("track") for t in self._interrupted} - {None}:
            self._advance(track)  # a Task may have ended just before the Host stopped
        for project in self.projects.list():
            self._wake_later(project["id"])

    def _workflow_id(self, task_id):
        times = sum(e["type"] in _NEW_WORK for e in self.events(task_id))
        return f"{task_id}.{times}" if times else task_id

    def _start(self, task_id, workflow_id, wait=True):
        self._activate()
        track = self.events(task_id)[0].get("track")
        if track:
            self._advance(track)  # queued now if the Track is free, and otherwise when its turn comes
        else:
            self._enqueue(task_id, workflow_id)
        if wait:
            self._await(task_id, workflow_id)

    def _enqueue(self, task_id, workflow_id):
        with SetWorkflowID(workflow_id):
            queue = self._questions if self.events(task_id)[0].get("kind") in ("ask", "coordinator") else self._queue
            queue.enqueue(_task_workflow, task_id)

    def _await(self, task_id, workflow_id):
        while _waiting(self.events(task_id)):
            if self.task(task_id)["status"] not in _ACTIVE:  # stopped before its turn
                return
            time.sleep(0.1)
        DBOS.retrieve_workflow(workflow_id).get_result()

    def _track(self, track):
        """{Task id: its first event} of a Track's Tasks."""
        # shortcut: every Task's first event is read; keep a table of Tracks once there are thousands of Tasks
        found = {t: self.log.read(t)[0] for t in self.log.tasks()}
        return {t: first for t, first in found.items() if first.get("track") == track}

    def _advance(self, track):
        """One Task of a Track works at a time: if none does, queue the one that has waited longest.

        A paused Task keeps the Track, having work of its own to finish; putting it in the trash gives it up."""
        with self._tracks:
            if _live is not self:
                return
            waiting = []
            for task_id in self._track(track):
                task = self.task(task_id)
                if task["status"] not in (*_ACTIVE, "paused") or task["deleted"]:
                    continue
                if not task["waiting"]:
                    return
                if self._held(task_id):
                    continue
                asked = max(self.log.last_time(task_id, kind) or 0 for kind in ("submitted", "followup"))
                waiting.append((asked, task_id))
            if waiting:
                task_id = min(waiting)[1]
                # queued before it is noted: a Host that dies between the two only queues it again, under the same id
                self._enqueue(task_id, self._workflow_id(task_id))
                self.log.append(task_id, "released")

    def _held(self, task_id):
        """Whether a Task still waits for one it needs. Once it has had a turn, its needs were met."""
        events = self.events(task_id)
        if any(e["type"] == "released" for e in events):
            return False
        return any(self.task(n)["status"] not in _RESULT for n in events[0].get("needs", ()))

    def _next_in_track(self, task_id):
        track = self.events(task_id)[0].get("track")
        if track:  # on a thread of its own, so that the next Task is not queued as a child of this one's workflow
            threading.Thread(target=self._advance, args=(track,), daemon=True).start()

    def _join(self, task_id, repo):
        """Before work starts: the branch of the Track's open pull request, if it is not this Task's own."""
        events = self.events(task_id)
        if not events[0].get("track"):
            return
        delivered = self._delivered(events[0]["track"], repo)
        branch = None
        if delivered:
            other, theirs = delivered
            latest = self._branch(other, repo, theirs)
            own = latest == f"agent/{task_id}" or latest.startswith(f"agent/{task_id}-")
            if not own and self._gh(task_id).pull_request_info(repo, latest)["state"] == "open":
                branch = latest
        if branch != _joined(events, repo):
            self.log.append(task_id, "joined", repo=repo, branch=branch)

    def _delivered(self, track, repo):
        """(Task id, its events) of the Track's latest Task to have a pull request in a repository, else None."""
        found = [(self.log.last_time(other, "finished") or 0, other, self.events(other)) for other in self._track(track)]
        found = [each for each in found if self._has_pr(each[2], repo)]
        return max(found, key=lambda each: each[0])[1:] if found else None

    def _across(self, task_id, repo):
        """What to merge in first for a Task that needs another Track's work: an "across" event, or None.

        Chosen once, so that a resumed Task merges the same commit."""
        events = self.events(task_id)
        chosen = next((e for e in events if e["type"] == "across"), None)
        other = next((t for t in (self.events(n)[0]["track"] for n in events[0].get("needs", ()))
                      if t != events[0].get("track")), None)
        if chosen or not other:
            return chosen
        delivered = self._delivered(other, repo)
        if not delivered:
            return None  # it found nothing to change
        theirs, their_events = delivered
        github, branch = self._gh(task_id), self._branch(theirs, repo, their_events)
        state = github.pull_request_info(repo, branch)["state"]
        if state == "open":
            url = next(p["url"] for p in self.task(theirs)["pull_requests"] if p["repo"] == repo)
        elif state == "merged":
            branch, url = None, None  # it is in the default branch now
        else:
            return None
        self.log.append(task_id, "across", commit=github.head(repo, branch), branch=branch, url=url)
        return self._across(task_id, repo)

    def _drive(self, task_id):
        """Attempt the Task until it ends, or has been resumed as often as it may be."""
        while self.task(task_id)["status"] in _ACTIVE:
            if self._stopped(task_id):
                self._finish(task_id, "stopped", reason="stopped by the person who created it")
                return
            events = self.events(task_id)
            since = events[max((i for i, e in enumerate(events) if e["type"] in _NEW_WORK), default=0):]
            attempts = [i for i, e in enumerate(since) if e["type"] == "attempt"]
            if len(attempts) > RESUMES:
                why = [e["reason"] for e in since[attempts[-1]:] if e["type"] == "interrupted"]
                self._finish(task_id, "paused", reason=f"resumed {RESUMES} times without finishing: "
                             + (why[-1] if why else "the Host stopped during the work"))
                return
            self.log.append(task_id, "attempt")
            if not any(e["type"] == "config" for e in events):
                with suppress(Exception):  # a Task without a Provider yet has none to record; the next attempt tries again
                    self.log.append(task_id, "config", **loop.config(self._provider_for(task_id)))
            try:
                with insights.working_for(events[0].get("creator"), task_id):
                    self._work(task_id)
            except loop.Stopped:
                self._finish(task_id, "stopped", reason="stopped by the person who created it")
            except loop.NeedsPerson as error:
                if self._stopped(task_id):  # pressed while it was handing off
                    self._finish(task_id, "stopped", reason="stopped by the person who created it")
                else:
                    self._finish(task_id, "paused", reason=str(error))
            except loop.Interrupted as error:
                self.log.append(task_id, "interrupted", reason=str(error))
                insights.fail("task", "run", "interrupted", error, events[0].get("creator"), task_id)
                if self.alerts:
                    self.alerts.notify("sandbox_lost", events[0].get("creator"), task_id, "resuming", mute=600)
                if len(attempts) < RESUMES:
                    time.sleep(RETRY_WAIT * (len(attempts) + 1))
            except Exception as error:
                self._finish(task_id, "failed", reason=f"{type(error).__name__}: {error}")

    def _finish(self, task_id, status, **data):
        self.log.append(task_id, "finished", status=status, **data)
        owner = self.events(task_id)[0].get("creator")
        if self.events(task_id)[0].get("kind") == "coordinator":  # a turn of a conversation: no Task finished
            if status == "failed":
                insights.fail("task", "run", "failed", data.get("reason", ""), owner, task_id)
            self._wake_later(self.events(task_id)[0]["coordinates"])  # for what ended during this turn
            return
        insights.record("task", "finished", 0, status, who=owner)
        if status == "failed":
            insights.fail("task", "run", "failed", data.get("reason", ""), owner, task_id)
        if self.alerts:
            self.alerts.notify("task_finished", owner, task_id, status)
        if status == "pull_request_opened":
            self._rest(task_id)
        self._next_in_track(task_id)
        project = self.events(task_id)[0].get("project")
        if project and self.events(f"project-{project}") and not self.task(task_id)["dropped"]:  # the Owner's own doing
            self.log.append(f"project-{project}", "news", task=task_id, status=status)
            self._wake_later(project)

    def open_draft(self, task_id):
        """Open a draft pull request from the saved work of a Task that could not finish."""
        task = self.task(task_id)
        if not task["draft_available"]:
            raise ValueError(f"Task {task_id} has no saved work to open as a draft")
        if self._direct(self.events(task_id)):  # a draft is never put on the chosen branch itself
            self.log.append(task_id, "separated")
        events = self.events(task_id)
        submitted = events[0]
        patch = [e for e in events if e["type"] == "changes"][-1]["patch"]
        commit = [e for e in events if e["type"] == "sandbox_ready"][-1]["commit"]
        url = self._open(task_id, submitted["repo"], commit, submitted["request"],
                         f"Unfinished work.\n\n{task['reason']}", patch, draft=True,
                         branch=self._branch(task_id, submitted["repo"], events))
        added, removed = changes.size(patch)
        self._finish(task_id, "draft_opened", pull_request=url, draft_available=False, added=added, removed=removed)
        return url

    def events(self, task_id):
        return self.log.read(task_id)

    def task(self, task_id):
        events = self.events(task_id)
        if not events:
            raise KeyError(f"no Task {task_id}")
        fresh = {"status": "running", "reason": None, "pull_request": None, "draft_available": False,
                 "added": 0, "removed": 0}
        submitted = events[0]
        task, started, pending = dict(fresh), False, None
        for event in events:
            if event["type"] == "approval_requested":
                pending = {"id": event["id"], "command": event["command"], "reason": event["reason"]}
            elif event["type"] == "approval" or (event["type"] == "finished" and event["status"] != "paused") \
                    or (event["type"] == "tool_result" and pending and event["id"] == pending["id"]):
                pending = None
            if event["type"] in _NEW_WORK:  # the pull request outlives the work that opened it
                task, started = {**fresh, "pull_request": task["pull_request"]}, False
            elif event["type"] == "attempt":
                started = True
            elif event["type"] == "finished":
                task.update({k: v for k, v in event.items() if k != "type"})
        if task["status"] == "running" and not started:
            task["status"] = "queued"
        switched = [e["name"] for e in events if e["type"] == "provider_switched"]
        marks = [e["type"] for e in events if e["type"] in ("trashed", "restored")]
        created, updated = self.log.span(task_id)
        opened = {}
        for e in events:
            if e["type"] == "pr_opened":
                opened[e["repo"]] = {"repo": e["repo"], "url": e["pull_request"], "added": e["added"],
                                     "removed": e["removed"]}
        if opened:
            task.update(pull_request=opened.get(submitted["repo"], {}).get("url"),
                        added=sum(p["added"] for p in opened.values()),
                        removed=sum(p["removed"] for p in opened.values()))
        pull_requests = list(opened.values()) or ([{"repo": submitted["repo"], "url": task["pull_request"],
                                                    "added": task["added"], "removed": task["removed"]}]
                                                  if task["pull_request"] else [])
        return {**task, "deleted": marks[-1:] == ["trashed"], "pull_requests": pull_requests, "attach": submitted.get("attach", []), "from_branch": _joined(events) or submitted.get("from_branch"),
                "track": submitted.get("track"), "waiting": _waiting(events), "needs": submitted.get("needs", []),
                "direct": bool(self._direct(events)),
                "dropped": next((e["type"] == "dropped" for e in reversed(events) if e["type"] in ("dropped", "followup")), False),
                "ready": [e["pull_request"] for e in events if e["type"] == "marked_ready"],
                "project": submitted.get("project"),
                "branch": None if submitted.get("kind") == "ask" else self._branch(task_id, submitted["repo"], events), "created": created, "updated": updated, "kind": submitted.get("kind", "task"),
                "id": task_id, "repo": submitted["repo"], "request": submitted["request"],
                "creator": submitted.get("creator"), "pending_approval": pending, "mode": "review" if loop.reviewing(events) else "auto", "tokens": loop.token_use(events), "browser": loop.has_browser(events), "provider": (switched or [submitted.get("provider")])[-1]}

    def figures(self, task_id):
        """What the Task did and cost, from its Event log. Cost is an estimate, and None where no price is known."""
        events = self.events(task_id)
        figures = loop.task_figures(events, self.log.span(task_id))
        switched = [e["name"] for e in events if e["type"] == "provider_switched"]
        creator, name = events[0].get("creator"), (switched or [events[0].get("provider")])[-1]
        model = next((p["model"] for p in self.providers.names(creator) if p["name"] == name), None) \
            if self.providers and creator else None
        return {**figures, "model": model,
                "cost": self.prices.cost(creator, model, figures["tokens"]) if self.prices and model else None}

    def project(self, project_id):
        """A Project with its Tasks and what they cost together. Trashed Tasks are not listed, but their cost counts."""
        found = self.projects.get(project_id)
        if not found:
            raise KeyError(f"no Project {project_id}")
        tasks = [t for t in self.tasks() if t["project"] == project_id]
        costs = [self.figures(t["id"])["cost"] for t in tasks]
        talk = f"project-{project_id}"
        talked = self.figures(talk)["cost"] if self.events(talk) else None  # the Coordinator spends the same key
        return {**found, "tasks": [t for t in tasks if not t["deleted"]],
                "usd": sum(c["usd"] for c in [*costs, talked] if c), "unpriced": sum(not c for c in costs)}

    def changes(self, task_id):
        """The patch most recently saved for the Task's primary repository, or an empty one."""
        return (self.changes_by_repo(task_id) or [{"patch": ""}])[0]["patch"]

    def changes_by_repo(self, task_id):
        """[{repo, patch}] for each repository that has saved changes, primary first."""
        events = self.events(task_id)
        latest = {e.get("repo", events[0]["repo"]): e["patch"] for e in events if e["type"] == "changes"}
        order = [repo for repo, _ in repos.of(events[0])]
        return [{"repo": repo, "patch": latest[repo]} for repo in order if repo in latest]

    def run_due(self, now=None, wait=False):
        """Start a Task for each schedule that is due; return their ids."""
        now = time.time() if now is None else now
        started = []
        for auto in self.automations.due(now):
            with suppress(Exception):  # one schedule that cannot start must not stop the rest
                started.append(self.submit(auto["repo"], auto["request"], wait=wait, creator=auto["creator"],
                                           provider=auto["provider"], review=auto["review"],
                                           attach=auto["attach"]))
                self.automations.ran(auto["id"], now, started[-1])
                continue
            self.automations.ran(auto["id"], now, None)
        return started

    def tasks(self):
        """Every Task, oldest first. A Coordinator's conversation is kept like one but is not one."""
        return [task for task in map(self.task, self.log.tasks()) if task["kind"] != "coordinator"]

    def _work(self, task_id):
        """One attempt in a new Sandbox, carrying on from what the Event log says was done before."""
        if self.events(task_id)[0].get("kind") in ("ask", "coordinator"):
            return self._answer(task_id)
        with self._sandbox(task_id) as (sandbox, born):

            def check_time():
                if self._stopped(task_id):
                    raise loop.Stopped()
                if self.clock() - born >= HAND_OFF_AFTER:
                    raise loop.OutOfTime(TIME_UP)

            try:
                self._work_in(task_id, sandbox, check_time)
            except loop.Interrupted as error:
                # a Sandbox that dies of old age is not a fault to resume from by itself
                if self.clock() - born >= HAND_OFF_AFTER:
                    raise loop.NeedsPerson(f"{TIME_UP} ({error})") from None
                raise

    def _answer(self, task_id):
        """A Question: read the latest code from the Host's copy. No Sandbox, and nothing is run (ADR 0013)."""
        events = self.events(task_id)
        parts, project = [], None
        if events[0].get("kind") == "coordinator":
            project = self.projects.get(events[0]["coordinates"])
        for repo, folder in _folders(project["repos"]) if project else repos.of(events[0]):
            try:
                found = self._gh(task_id).copy(repo)
            except (ValueError, loop.NeedsPerson):
                raise
            except Exception as error:
                raise loop.Interrupted(f"{type(error).__name__}: {error}") from None
            log = repos.Tagged(self.log, repo) if folder else self.log
            log.append(task_id, "source", **{k: found[k] for k in ("commit", "branch", "stale")})
            parts.append((folder, found["path"], found["commit"]))
        reader = reading.Reader(parts)
        if project:
            reader.propose = lambda args: self._propose(project, task_id, args)
            self.log.append(task_id, "project_note", text=self._project_note(project))
        self._read_notes(task_id, repos.Folder(reader, parts[0][0]) if parts[0][0] else reader, events)
        self._find_context(task_id, self.events(task_id), reader)

        def check_stopped():
            if self._stopped(task_id):
                raise loop.Stopped()

        reply = loop.run(task_id, self.log, self._provider_for(task_id), reader, reading.NoTesting(),
                         check_time=check_stopped, context=self._context_of(task_id))
        self._finish(task_id, "answered", reason=reply)

    def say(self, project_id, person, text, provider=None, wait=True):
        """Tell a Project's Coordinator something; it answers after reading what it needs. Its Owner alone may."""
        self._activate()
        project = self.projects.get(project_id)
        if not project or project["creator"] != person:
            raise ValueError("no such Project")
        if project["archived"]:
            raise ValueError("this Project is archived")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_GOAL:
            raise ValueError(f"say something, in at most {MAX_GOAL} characters")
        self._owned(person, provider)
        talk = f"project-{project_id}"
        with self._talking:
            events = self.events(talk)
            if not events:
                self.log.append(talk, "submitted", repo=project["repos"][0], request=text, creator=person,
                                provider=provider, kind="coordinator", coordinates=project_id)
                self._start(talk, talk, wait=False)
            else:
                task = self.task(talk)
                if provider and provider != task["provider"]:
                    self.log.append(talk, "provider_switched", name=provider)
                if task["status"] in _ACTIVE:
                    return self.message(talk, text)  # read before its next step
                if task["status"] == "paused":
                    self.log.append(talk, "message", text=text)
                    self.resume(talk, wait=False)
                else:
                    self.follow_up(talk, text, wait=False)
        if wait:
            self._await(talk, self._workflow_id(talk))

    def _wake(self, project_id):
        """Give the Coordinator a turn about the Tasks that ended or paused since it last heard, all of them at once.

        Only where the Owner has talked to it: that is when they chose to spend their key on it."""
        talk = f"project-{project_id}"
        with self._talking:
            project = self.projects.get(project_id)
            events = self.events(talk)
            if _live is not self or not events or not project or project["archived"]:
                return
            told = max((i for i, e in enumerate(events) if e.get("news")), default=-1)
            news = [e for e in events[told + 1:] if e["type"] == "news"]
            if not news or self.task(talk)["status"] in (*_ACTIVE, "paused"):
                return  # a turn under way or paused is followed by another, for what it has not heard
            ended = [{"task": e["task"], "status": e["status"]} for e in news]
            self.log.append(talk, "followup", news=ended, text="From the Host, not the person: since your last turn, "
                            + "; ".join(f"Task {e['task']} became {e['status']}" for e in ended)
                            + ". Say what happened and what you suggest next.")
            self._start(talk, self._workflow_id(talk), wait=False)

    def _wake_later(self, project_id):
        # on a thread of its own, so that the turn is not queued as a child of the workflow that asks for it
        threading.Thread(target=self._wake, args=(project_id,), daemon=True).start()

    def proposals(self, project_id):
        """(those still waiting for the Owner, {proposal id: its "decided" event}) of a Project."""
        events = self.events(f"project-{project_id}")
        decided = {e["item"]: e for e in events if e["type"] == "decided"}
        return [i for e in events if e["type"] == "proposal" for i in e["items"] if i["id"] not in decided], decided

    def _propose(self, project, talk, args):
        """Keep what the Coordinator proposes, all of it or none, and say what is wrong so that it can be put right."""
        tasks = {t["id"]: t for t in self.tasks() if t["project"] == project["id"] and not t["deleted"]}
        tracks = {t["track"]: t["repo"] for t in tasks.values() if t["track"]}
        pending, _ = self.proposals(project["id"])
        # what can be needed, by the names it can be needed by
        known = {t: (tasks[t]["repo"], tasks[t]["track"]) for t in tasks if tasks[t]["track"] and not tasks[t]["dropped"]}
        known.update({i["id"]: (i["repo"], i["track"]) for i in pending if not (i.get("follow_up") or i.get("ready"))})
        number = sum(len(e["items"]) for e in self.events(talk) if e["type"] == "proposal")
        asked, items = args.get("tasks"), []
        if not isinstance(asked, list) or not 0 < len(asked) <= 20 or not all(isinstance(a, dict) for a in asked):
            return "error: give tasks as a list of 1 to 20"
        keys = {}
        for n, a in enumerate(asked, 1):
            number += 1
            item, brief = {"id": f"p{number}"}, a.get("brief")
            if not isinstance(brief, str) or not brief.strip() or len(brief) > MAX_GOAL:
                return f"error: task {n} needs a brief of at most {MAX_GOAL} characters"
            item["brief"] = brief.strip()
            if a.get("ready"):
                if a["ready"] not in tracks:
                    return f"error: task {n}: there is no Track {a['ready']} in this Project"
                items.append({**item, "ready": a["ready"], "repo": tracks[a["ready"]]})
                continue
            if a.get("follow_up"):
                if a["follow_up"] not in tasks:
                    return f"error: task {n}: there is no Task {a['follow_up']} in this Project"
                items.append({**item, "follow_up": a["follow_up"], "repo": tasks[a["follow_up"]]["repo"]})
                continue
            repo = a.get("repo") or (project["repos"][0] if len(project["repos"]) == 1 else None)
            if repo not in project["repos"]:
                return f"error: task {n}: repo must be one of {', '.join(project['repos'])}"
            needs, track = a.get("needs") or [], a.get("track")
            if not isinstance(needs, list) or not all(isinstance(x, str) for x in needs) or not isinstance(track or "", str):
                return f"error: task {n}: needs is a list of names and track a name"
            needs = [keys.get(x, x) for x in needs]
            if any(x not in known or known[x][0] != repo for x in needs):
                return f"error: task {n}: needs may name only earlier Tasks or proposals of the same repository"
            needed = {known[x][1] for x in needs}
            if len(needed | ({track} if track and needs else set())) > 2:
                return f"error: task {n}: a Task can bring together two Tracks at most"
            across = bool(needs and track and track not in needed)  # it joins a Track none of its needs is in
            track = track or (known[needs[0]][1] if needs else item["id"])
            if tracks.get(track, repo) != repo:
                return f"error: task {n}: that Track is another repository's"
            items.append({**item, "repo": repo, "track": track, "needs": needs, **({"across": True} if across else {})})
            known[item["id"]] = (repo, track)
            if isinstance(a.get("key"), str):
                keys[a["key"]] = item["id"]
        self.log.append(talk, "proposal", items=items)
        return (f"proposed as {', '.join(i['id'] for i in items)}. The person now sees them; "
                "nothing starts unless they approve.")

    def decide(self, project_id, person, decisions, provider=None):
        """The Owner's answer to proposals: [{id, approve, brief?, track?}]. Return {proposal id: Task id} started.

        Declining one declines what needs it too. A Task that cannot start leaves it and the rest waiting."""
        self._activate()
        project = self.projects.get(project_id)
        if not project or project["creator"] != person:
            raise ValueError("no such Project")
        if project["archived"]:
            raise ValueError("this Project is archived")
        self._owned(person, provider)
        talk = f"project-{project_id}"
        with self._deciding:  # so that two clicks cannot start a proposal twice
            pending, decided = self.proposals(project_id)
            said = {d["id"]: d for d in decisions}
            if not said or set(said) - {i["id"] for i in pending}:
                raise ValueError("that proposal is no longer waiting: reload the page")
            declined = {i for i, e in decided.items() if not e["approved"]} | {i for i, d in said.items() if not d["approve"]}
            for item in pending:
                if declined & set(item.get("needs", ())):
                    declined.add(item["id"])
            waiting = {i["id"] for i in pending}
            for item in pending:
                unmet = [n for n in item.get("needs", ()) if n in waiting and not (n in said and said[n]["approve"])]
                if item["id"] in said and item["id"] not in declined and unmet:
                    raise ValueError(f"{item['id']} needs {', '.join(unmet)}: approve that too")
            started = {}
            for item in pending:  # in the order proposed, so that what is needed is started first
                key = item["id"]
                if key in declined:
                    self.log.append(talk, "decided", item=key, approved=False)
                elif key in said:
                    started[key] = self._approve(project, talk, item, said[key], provider)
            return started

    def _approve(self, project, talk, item, say, provider):
        brief = say.get("brief") or item["brief"]
        if item.get("ready"):
            self.ready_track(project["id"], project["creator"], item["ready"])
            task_id = None
        elif item.get("follow_up"):
            task_id = item["follow_up"]
            self.follow_up(task_id, brief, wait=False)
        else:
            _, decided = self.proposals(project["id"])
            tasks = {e.get("label"): e["task"] for e in decided.values() if e["approved"]}
            needs = [decided[n]["task"] if n in decided else n for n in item["needs"]]
            label = item["id"] if say.get("track") == "new" else say.get("track") or item["track"]
            existing = any(t["track"] == label for t in self.tasks() if t["project"] == project["id"])
            track = label if existing else self.task(tasks[label])["track"] if label in tasks else None
            if needs and not say.get("track") and not item.get("across"):
                track = None  # what it needs decides, wherever the Owner has put that
            task_id = self.submit(item["repo"], brief, wait=False, creator=project["creator"], provider=provider,
                                  project=project["id"], track=track, needs=needs)
        self.log.append(talk, "decided", item=item["id"], approved=True, task=task_id,
                        **({} if item.get("follow_up") or item.get("ready") else {"label": label}))
        return task_id

    def _project_note(self, project):
        """The goal, where the repositories are, and how each Task stands."""
        folders = ", ".join(f"{repo} in {folder}/" if folder else repo for repo, folder in _folders(project["repos"]))
        tasks = [t for t in self.tasks() if t["project"] == project["id"] and not t["deleted"]][-50:]
        lines = []
        for t in tasks:
            said = [e["text"] for e in self.events(t["id"]) if e["type"] == "reply" and e.get("text")]
            lines.append(json.dumps({
                "task": t["id"], "status": "dropped" if t["dropped"] else "waiting" if t["waiting"] else t["status"], "repo": t["repo"],
                "track": t["track"], "needs": t["needs"], "request": t["request"][:500],
                "marked_ready": bool(t["ready"]), "result": (t["reason"] or (said[-1] if said else ""))[:800], "pull_request": t["pull_request"]}))
        waiting = [json.dumps({**i, "brief": i["brief"][:300]}) for i in self.proposals(project["id"])[0]]
        return (("Proposals still waiting for the person:\n" + "\n".join(waiting) + "\n\n" if waiting else "")
                + f"The Project's goal:\n{project['goal']}\n\nIts repositories: {folders}\n\n"
                f"Its Tasks, oldest first, one per line:\n" + ("\n".join(lines) or "none yet"))

    def _work_in(self, task_id, sandbox, check_time):
        events = self.events(task_id)
        if len(repos.of(events[0])) > 1:
            return self._work_in_many(task_id, sandbox, check_time, events)
        repo, request = events[0]["repo"], events[0]["request"]
        followups = [e for e in events if e["type"] == "followup"]
        since = loop.since_followup(events)
        earlier = [e for e in since if e["type"] == "sandbox_ready"]
        delivered_before = self._has_pr(events, repo)
        try:
            self._join(task_id, repo)
        except loop.NeedsPerson:
            raise
        except Exception as error:
            raise loop.Interrupted(f"{type(error).__name__}: {error}") from None
        events = self.events(task_id)
        clone = self._approach(task_id, repo, events, followups, self.log)
        try:
            # so that the clone below holds the commit to merge
            if events[0].get("merge"):
                self._gh(task_id).copy(repo)
            elif wanted := self._across(task_id, repo):
                self._gh(task_id).copy(repo, wanted["branch"])
            with self._gh(task_id).checkout(repo, clone, **({} if clone else self._from(self.events(task_id), repo))) as source:
                sandbox.upload(source)
        except (ValueError, loop.Interrupted, loop.NeedsPerson):  # a repository named wrongly stays wrong
            raise
        except Exception as error:
            raise loop.Interrupted(f"{type(error).__name__}: {error}") from None
        start = git(sandbox, "rev-parse HEAD").strip()
        events = self.events(task_id)
        pr_branch = self._branch(task_id, repo, events)
        merge, merged, resolved = events[0].get("merge"), None, None
        if merge and not self._direct(events, repo):
            self._finish(task_id, "failed", reason="the Track's pull request is no longer open")
            return
        other = None if merge else self._across(task_id, repo)
        if merge or other:
            merged = _merge_into(sandbox, (merge or other)["commit"])  # None where the branch holds it already
            if merged:
                git(sandbox, "add -A")
                resolved = git(sandbox, "write-tree").strip()  # as merged, markers and all, before setup
                if other:
                    self.log.append(task_id, "project_note", text="Another Track of this Project, whose work you "
                                    "need, has been merged into your working copy and is not yet committed. Resolve any "
                                    "conflicts (lines starting <<<<<<<), keeping what both meant, and do not commit.")
        self._set_up(task_id, sandbox)
        git(sandbox, "add -A")
        base = git(sandbox, "write-tree").strip()
        self.log.append(task_id, "sandbox_ready", base=base, commit=start)
        self._read_notes(task_id, sandbox, events)
        self._note_connectors(task_id, self.events(task_id))
        self._find_context(task_id, self.events(task_id), sandbox)
        testing = Testing(task_id, self.log, sandbox, base, start)
        testing.recall(events)
        carried = self._carry(events, repo)
        if carried:
            testing.saved = carried
        moved = bool(earlier) and earlier[0]["commit"] != start
        if moved:
            testing.outdated = True  # the baseline was measured on other code
        testing.use_repository_script()
        testing.measure_again()
        self._restore(task_id, testing, self.log, followups, earlier, moved or bool(carried))

        def save_work():
            testing.remove_check_tests()
            return self._save(task_id, sandbox, resolved or start, base, patch_since(sandbox, base))

        offer_draft = not delivered_before and not merged  # a draft of half a merge would be no use
        try:
            final_reply = loop.run(task_id, self.log, self._provider_for(task_id), sandbox, testing,
                                   resumed=bool(earlier), check_time=check_time,
                                   risky=self._risky_for(task_id), context=self._context_of(task_id))
            if self._stopped(task_id):  # pressed during the tests
                raise loop.Stopped()
        except loop.Stopped:
            saved = save_work()
            self._finish(task_id, "stopped", reason="stopped by the person who created it",
                         draft_available=saved and offer_draft)
            return
        except loop.Unfinished as unfinished:
            saved = save_work()
            # with a pull request already open there is nothing separate to offer as a draft
            self._finish(task_id, "unfinished", reason=str(unfinished), draft_available=saved and offer_draft)
            return
        except Exception:
            with suppress(Exception):  # keep what we can, but report the original failure
                save_work()
            raise
        if merged:
            git(sandbox, "add -A")
            changed = " ".join(shlex.quote(path) for path in sorted(paths(sandbox, start)))  # not the whole repository
            code, left_in = sandbox.run(f"git grep -I -l -E '^(<<<<<<<|>>>>>>>)( |$)' -- {changed}") if changed else (1, "")
            if code == 0:
                save_work()
                self._finish(task_id, "unfinished", reason=f"conflict markers are still in: {left_in.strip()[:500]}")
                return
        elif not testing.patch:
            self._finish(task_id, "no_changes", reason=final_reply or "the agent made no changes")
            return
        if testing.patch and not self._save(task_id, sandbox, resolved or start, base, testing.patch):
            raise RuntimeError("no pull request: the agent changed files that the setup script also changed: "
                               + ", ".join(sorted(_clash(sandbox, resolved or start, base))))
        body = f"{final_reply}\n\n{testing.report}"
        left = changes.unreviewed(loop.since_followup(self.events(task_id)), testing.patch)
        if left:
            body += "\n\n## Not reviewed\n" + "\n".join(f"- {path} (+{add} −{gone})" for path, add, gone in left)
        first = other and other["url"]
        if first:
            body += f"\n\n## Merge first\n- {first}"
        direct = self._direct(self.events(task_id), repo)
        if not clone:
            self._check_head(task_id, repo, start)
        message = f"{_title(followups[-1]['text'] if delivered_before else request)}\n\n{body}"
        try:
            patch, more = testing.patch, {}
            if merged:  # what the other side brought, then what the agent did about it: one merge commit
                patch = patch_since(sandbox, start) if resolved == base else _between(sandbox, start, resolved) + patch
                more = {"merged": merged}
            if direct:
                # shortcut: a Host that dies between this push and its record redoes the work and finds nothing to
                # change; record the commit before pushing if that happens
                url = self._gh(task_id).commit_to(repo, direct, commit=start, message=message, patch=patch, **more)
                if first:  # its description was written by an earlier Task
                    try:
                        self._gh(task_id).relate(repo, url, [first], heading="Merge first")
                    except Exception as error:
                        self.log.append(task_id, "relate_failed", repo=repo, reason=str(error))
            elif clone:
                url = self._gh(task_id).push(repo, clone, commit=start, message=message, patch=testing.patch)
            else:
                url = self._open(task_id, repo, start, request, body, patch, branch=pr_branch, **more,
                                 draft=bool(events[0].get("track")))  # a Track is not done until its Owner says so
        except loop.NeedsPerson:  # GitHub no longer accepts the Owner's token: paused until they sign in again
            raise
        except Exception as error:  # the work is saved: as a draft, or for the next follow-up
            self._finish(task_id, "failed", reason=f"{type(error).__name__}: {error}",
                         draft_available=bool(direct) or not delivered_before)
            return
        added, removed = changes.size(testing.patch)
        self._finish(task_id, "pull_request_opened", pull_request=url, added=added, removed=removed)
        if not direct:
            self.log.watch(task_id, repo, pr_branch)

    def _work_in_many(self, task_id, sandbox, check_time, events):
        """The work of a Task with attached repositories: each in its own folder, its own tests, its own pull request."""
        request = events[0]["request"]
        followups = [e for e in events if e["type"] == "followup"]
        since = loop.since_followup(events)
        clones, pr_branches = {}, {}
        parts, resumed = [], False
        for repo, folder in repos.of(events[0]):
            log = repos.Tagged(self.log, repo)
            earlier = [e for e in since if e["type"] == "sandbox_ready" and e.get("repo") == repo]
            try:
                self._join(task_id, repo)
            except loop.NeedsPerson:
                raise
            except Exception as error:
                raise loop.Interrupted(f"{type(error).__name__}: {error}") from None
            events = self.events(task_id)
            clones[repo] = self._approach(task_id, repo, events, followups, log)
            try:
                start_at = {} if clones[repo] else self._from(self.events(task_id), repo)
                with self._gh(task_id).checkout(repo, clones[repo], **start_at) as source:
                    sandbox.upload(source, into=folder)
            except (ValueError, loop.Interrupted, loop.NeedsPerson):
                raise
            except Exception as error:
                raise loop.Interrupted(f"{type(error).__name__}: {error}") from None
            box = repos.Folder(sandbox, folder)
            start = git(box, "rev-parse HEAD").strip()
            now = self.events(task_id)
            pr_branches[repo] = self._branch(task_id, repo, now)
            self._set_up(task_id, box, log)
            git(box, "add -A")
            base = git(box, "write-tree").strip()
            log.append(task_id, "sandbox_ready", base=base, commit=start)
            testing = Testing(task_id, log, box, base, start)
            testing.recall(repos.events_of(events, repo))
            carried = self._carry(now, repo)
            if carried:
                testing.saved = carried
            moved = bool(earlier) and earlier[0]["commit"] != start
            if moved:
                testing.outdated = True
            testing.use_repository_script()
            testing.measure_again()
            self._restore(task_id, testing, log, followups, earlier, moved or bool(carried))
            parts.append(repos.Part(repo, folder, box, start, base, testing))
            resumed = resumed or bool(earlier)
        self._read_notes(task_id, parts[0].box, events)
        self._note_connectors(task_id, self.events(task_id))
        self._find_context(task_id, self.events(task_id), parts[0].box)
        testing = repos.MultiTesting(parts)

        def save_work():
            saved = False
            for part in parts:
                part.testing.remove_check_tests()
                saved = self._save(task_id, part.box, part.start, part.base, patch_since(part.box, part.base),
                                   repos.Tagged(self.log, part.repo)) or saved
            return saved

        delivered = {}  # repository -> the patch its pull request holds
        while True:
            try:
                final_reply = loop.run(task_id, self.log, self._provider_for(task_id), sandbox, testing,
                                       resumed=resumed, check_time=check_time, risky=self._risky_for(task_id),
                                       context=self._context_of(task_id))
                resumed = False
                if self._stopped(task_id):
                    raise loop.Stopped()
            except loop.Stopped:
                save_work()
                self._finish(task_id, "stopped", reason="stopped by the person who created it")
                return
            except loop.Unfinished as unfinished:
                save_work()
                self._finish(task_id, "unfinished", reason=str(unfinished))
                return
            except Exception:
                with suppress(Exception):
                    save_work()
                raise
            changed = [part for part in parts if part.testing.patch]
            if not changed:
                self._finish(task_id, "no_changes", reason=final_reply or "the agent made no changes")
                return
            for part in changed:
                if not self._save(task_id, part.box, part.start, part.base, part.testing.patch,
                                  repos.Tagged(self.log, part.repo)):
                    raise RuntimeError(f"no pull request for {part.repo}: the agent changed files that its setup "
                                       "script also changed")
            failures = []
            for part in changed:
                if delivered.get(part.repo) == part.testing.patch:
                    continue
                if not clones[part.repo] and part.repo not in delivered:
                    self._check_head(task_id, part.repo, part.start)
                body = f"{final_reply}\n\n{part.testing.report}"
                left = changes.unreviewed(repos.in_folder(loop.since_followup(self.events(task_id)), part.folder),
                                          part.testing.patch)
                if left:
                    body += "\n\n## Not reviewed\n" + "\n".join(f"- {path} (+{a} −{r})" for path, a, r in left)
                now = self.events(task_id)
                direct = self._direct(now, part.repo)
                try:
                    if direct:  # never opened anew: that would force the branch others commit to
                        # shortcut: a repository changed again after its commit is refused as moved; commit on top of
                        # our own earlier commit if agents do that
                        url = self._gh(task_id).commit_to(part.repo, direct, commit=part.start,
                                                          message=f"{_title(request)}\n\n{body}",
                                                          patch=part.testing.patch)
                    elif clones[part.repo] and part.repo not in delivered:
                        message = f"{_title(followups[-1]['text'])}\n\n{body}"
                        url = self._gh(task_id).push(part.repo, clones[part.repo], commit=part.start, message=message,
                                               patch=part.testing.patch)
                    else:  # opening again for the same branch updates that pull request
                        url = self._open(task_id, part.repo, part.start, request, body, part.testing.patch,
                                         branch=pr_branches[part.repo], draft=bool(events[0].get("track")))
                except Exception as error:
                    kind = _failure(error)
                    if kind == "person":
                        raise loop.NeedsPerson(f"{part.repo}: {error}") from None
                    if kind == "retry":
                        raise loop.Interrupted(f"{part.repo}: {error}") from None
                    failures.append((part, error))
                    continue
                delivered[part.repo] = part.testing.patch
                added, removed = changes.size(part.testing.patch)
                self.log.append(task_id, "pr_opened", repo=part.repo, pull_request=url, added=added, removed=removed,
                                branch=pr_branches[part.repo])
                self.log.watch(task_id, part.repo, pr_branches[part.repo])
            if not failures:
                self._relate(task_id)
                self._finish(task_id, "pull_request_opened")
                return
            for part, error in failures:
                rounds = sum(e["type"] == "pr_failed" and e["repo"] == part.repo for e in self.events(task_id))
                self.log.append(task_id, "pr_failed", repo=part.repo, reason=str(error))
                if rounds + 1 >= loop.MAX_ATTEMPTS:
                    save_work()
                    self._finish(task_id, "unfinished", reason=f"no pull request for {part.repo} after "
                                 f"{loop.MAX_ATTEMPTS} attempts: {error}")
                    return
            self.log.append(task_id, "feedback", text="".join(
                f"The pull request for {part.repo} could not be opened: {error}\nFix what this says, then finish "
                "again.\n" for part, error in failures))

    def _relate(self, task_id):
        """Where two or more pull requests came of one Task, each lists the others."""
        opened = {}
        for e in self.events(task_id):
            if e["type"] == "pr_opened":
                opened[e["repo"]] = e["pull_request"]
        if len(opened) < 2 or not hasattr(self.github, "relate"):
            return
        for repo, url in opened.items():
            try:
                self._gh(task_id).relate(repo, url, [other for r, other in opened.items() if r != repo])
            except Exception as error:  # the pull requests exist; the links are a courtesy
                self.log.append(task_id, "relate_failed", repo=repo, reason=str(error))

    @contextmanager
    def _sandbox(self, task_id):
        self._release(task_id)  # an earlier attempt's Sandbox, kept for the editor
        manager, owner = self.new_sandbox(), self.events(task_id)[0].get("creator")
        began = time.monotonic()
        try:
            sandbox = manager.__enter__()
        except Exception as error:
            if self.alerts:  # it is tried again, so say it once an hour
                self.alerts.notify("sandbox_failed", owner, task_id, insights.kind_of(error), mute=3600)
            raise loop.Interrupted(f"no Sandbox: {type(error).__name__}: {error}") from None
        if self.alerts:
            self.alerts.notify("task_sandbox_slow", owner, task_id, f"{round(time.monotonic() - began)}_s", value=time.monotonic() - began)
        born = self.clock()
        box = {"manager": manager, "sandbox": sandbox, "born": born, "last": born, "working": True}
        if self.keep:
            with self._boxes_lock:
                self._boxes[task_id] = box
        try:
            yield sandbox, born
        finally:
            if self.keep:  # stays for the editor; the sweep removes it
                box["working"], box["last"] = False, self.clock()
            else:
                manager.__exit__(None, None, None)

    def _save(self, task_id, sandbox, start, base, patch, log=None):
        """Keep the changes in the Event log; say whether they can become a pull request."""
        if not patch:
            return False
        (log or self.log).append(task_id, "changes", patch=patch)
        # a patch touching what setup changed would not apply to the repository
        return not _clash(sandbox, start, base)

    def _branch(self, task_id, repo, events):
        """The branch for a repository's pull request; a new one each time an earlier one was merged or closed."""
        if self._direct(events, repo):
            return self._direct(events, repo)
        renewed = sum(e["type"] == "renewed" and e.get("repo", events[0]["repo"]) == repo for e in events)
        return f"agent/{task_id}" + (f"-{renewed + 1}" if renewed else "")

    def _direct(self, events, repo=None):
        """The chosen branch while the Task commits straight onto it, else None."""
        if any(e["type"] == "separated" for e in events):
            return None
        return _joined(events, repo) or (events[0]["from_branch"] if events[0].get("direct") else None)

    def _has_pr(self, events, repo):
        """Whether a pull request was opened for the repository's present branch."""
        primary = events[0]["repo"]
        last = max((i for i, e in enumerate(events) if e["type"] == "renewed"
                    and e.get("repo", primary) == repo), default=-1)
        for e in events[last + 1:]:
            if e["type"] == "pr_opened" and e["repo"] == repo:
                return True
            if e["type"] == "finished" and e.get("pull_request") and repo == primary:
                return True
        return False

    def _approach(self, task_id, repo, events, followups, log):
        """The branch to clone for a repository, or None for its latest default branch.

        An open pull request's branch is carried on. A merged or closed one is left behind: the work starts again
        from the latest code, on a new branch, and a closed one's changes and comments come along."""
        if not followups or not self._has_pr(events, repo) or not hasattr(self.github, "pull_request_info"):
            return None
        branch = self._branch(task_id, repo, events)
        info = self._gh(task_id).pull_request_info(repo, branch)
        direct = self._direct(events, repo)
        if info["state"] in (("open",) if direct else ("open", "closed")):
            self._read_comments(task_id, log, info)
        if direct:  # it carries on where the person chose, whatever became of a pull request on it
            return None
        if info["state"] == "open":
            return branch
        log.append(task_id, "renewed", state=info["state"] or "gone")
        return None

    def _read_comments(self, task_id, log, info):
        trusted = [c for c in info["comments"]
                   if not c["bot"] and (info["private"] or c["association"] in TRUSTED)]
        if info["comments"]:
            log.append(task_id, "comments", skipped=len(info["comments"]) - len(trusted),
                       items=[{"kind": c["kind"], "author": c["author"], "text": c["text"][:2000]}
                              for c in trusted[-30:]])

    def _carry(self, events, repo):
        """The changes of a closed pull request, to be applied to the latest code, until new ones are saved."""
        primary = events[0]["repo"]
        renewed = [i for i, e in enumerate(events) if e["type"] == "renewed" and e.get("repo", primary) == repo]
        if not renewed or events[renewed[-1]]["state"] == "merged":
            return ""
        if any(e["type"] == "checkpoint" and e.get("repo", primary) == repo for e in events[renewed[-1]:]):
            return ""
        patches = [e["patch"] for e in events[:renewed[-1]] if e["type"] == "changes" and e.get("repo", primary) == repo]
        return patches[-1] if patches else ""

    def _check_head(self, task_id, repo, start):
        """The version check: if the repository moved while the work was being done, start again from its latest code."""
        head = self._head(task_id, repo, **self._from(self.events(task_id), repo))
        if head and head != start:
            self.log.append(task_id, "base_moved", repo=repo, was=start, now=head)
            raise loop.Interrupted(f"{repo} changed while the work was being finished: starting again from its latest code")

    def _from(self, events, repo):
        """{"base": branch} while the primary repository's work stands on the branch the person chose."""
        name, primary = events[0].get("from_branch"), events[0]["repo"]
        if _joined(events, repo):
            return {"base": _joined(events, repo)}
        if not name or (repo != primary and not events[0].get("direct")) or any(e["type"] == "renewed" and e.get("repo", primary) == repo for e in events):
            return {}  # after a merge or close, the work moves to the default branch (ADR 0007)
        return {"base": name}

    def branch_graph(self, task_id):
        """For each repository: its default branch, the commit graph, and where this Task's work is."""
        events = self.events(task_id)
        found = []
        for repo, folder in repos.of(events[0]):
            asked = events[0].get("kind") == "ask"
            working = None if asked else self._branch(task_id, repo, events)
            base = self._from(events, repo).get("base")
            at = [e["commit"] for e in events if e["type"] in ("sandbox_ready", "source")
                  and e.get("repo", events[0]["repo"]) == repo]
            graph = self._gh(task_id).graph(repo, [base] if base else [])
            found.append({"repo": repo, "working": working, "base": base, "at": at[-1] if at else None,
                          "pushed": bool(working) and self._has_pr(events, repo), **graph})
        return found

    def _head(self, task_id, repo, base=None):
        try:
            if not hasattr(self.github, "head"):
                return None
            github = self._gh(task_id)
            return github.head(repo, base) if base else github.head(repo)
        except Exception:  # the check is a safeguard; the pull request is still made without it
            return None

    def _restore(self, task_id, testing, log, followups, earlier, moved):
        """Put the saved changes back; if the code moved so that they no longer apply, drop them and say so."""
        try:
            testing.restore_changes()
        except loop.NeedsPerson:
            if not (moved or (followups and not earlier)):
                raise
            testing.drop_changes()
            if earlier:  # the agent has said it is done: it must be asked again
                log.append(task_id, "feedback", text="Your earlier changes no longer apply to the latest code of "
                           "this repository. Look at what is missing and make the changes again.")

    def _open(self, task_id, repo, commit, request, body, patch, draft=False, branch=None, merged=None):
        named = self._from(self.events(task_id), repo)
        return self._gh(task_id).open_pull_request(
            repo, branch=branch or f"agent/{task_id}", commit=commit, title=_title(request), body=body, patch=patch,
            draft=draft, **named, **({"merged": merged} if merged else {}))

    def _read_notes(self, task_id, sandbox, events):
        """The repository's own notes for agents, kept in the Event log so that a resumed Task reads the same."""
        found = {}
        for name in NOTE_FILES:
            if isinstance(getattr(sandbox, "sandbox", sandbox), reading.Reader):  # or one folder of a Reader
                try:
                    code, text = 0, sandbox.read_file(name)[:NOTE_LIMIT]
                except ValueError:  # there is no such file
                    code, text = 1, ""
            else:
                code, text = sandbox.run(f"test -f {name} && head -c {NOTE_LIMIT} {name}")
            # bytes were cut, so a character may be half; the model's server needs clean text
            text = text.encode("utf-8", "replace").decode("utf-8", "replace")
            if not code and text.strip():
                found[name] = text
        before = [e for e in events if e["type"] == "repo_notes"]
        if not found:
            if before and before[-1]["text"]:  # the notes were removed: the old ones no longer apply
                self.log.append(task_id, "repo_notes", names="", text="")
            return
        names, text = " and ".join(found), "".join(f"\n## {n}\n{t}\n" for n, t in found.items())
        if not before or before[-1]["text"] != text:
            self.log.append(task_id, "repo_notes", names=names, text=text)

    def replace_context(self, item, title, text, by, name=None, data=None):
        """Replace a Context item (its uploader or the Host owner may); working Tasks are told what they were given is old."""
        row = self.context.replace(item, title, text, by, name, data)
        if row:
            self._tell_outdated(row, "replaced")
        return row

    def delete_context(self, item, by):
        self._tell_outdated(self.context.delete(item, by), "deleted")

    def replace_folder(self, repo, folder, files, by):
        """Make a Context folder hold these files; Tasks working on the repository are told it changed."""
        result = self.context.add_folder(repo, folder, files, by)
        if result["replaced"] or result["removed"]:
            self._tell_outdated({"id": None, "repo": repo, "scope": repo, "title": folder, "folder": True}, "replaced")
        return result

    def delete_folder(self, repo, folder, by):
        rows = self.context.delete_folder(repo, folder, by)
        if rows:
            self._tell_outdated({"id": None, "repo": repo, "scope": repo, "title": folder, "folder": True}, "deleted")
        return rows

    def _tell_outdated(self, row, change):
        """shortcut: every Task is looked at; keep a list of the working ones if there are many Tasks."""
        for task_id in self.log.tasks():
            events = self.events(task_id)
            sees = row["scope"] == task_scope(task_id) if row["scope"].startswith("task:") \
                else row["repo"] in [repo for repo, _ in repos.of(events[0])]
            if sees and self.task(task_id)["status"] in (*_ACTIVE, "paused"):
                self.log.append(task_id, "context_outdated", item=row["id"], title=row["title"], change=change,
                                **({"folder": True} if row.get("folder") else {}))

    def _context_of(self, task_id):
        if not (self.context or self.connectors):
            return None
        view = ConnectorView(self.connectors, [repo for repo, _ in repos.of(self.events(task_id)[0])]) if self.connectors else None
        return TaskView(self.context, task_id, view)

    def add_connector(self, repo, name, url, token, by):
        """Connect an MCP server to a repository with a token; the whole team's Tasks there will act with this login."""
        return self.connectors.add(repo, name, url, token, by)

    def remove_connector(self, connector, by):
        """The person who connected it, or the Host owner. Running Tasks cannot call it again."""
        return self.connectors.remove(connector, by)

    def _note_connectors(self, task_id, events):
        """Tell the Task, once, which Connectors its repositories have; their tools are loaded on request."""
        if self.connectors is None or any(e["type"] == "connectors" for e in events):
            return
        groups = ConnectorView(self.connectors, [repo for repo, _ in repos.of(events[0])]).groups()
        if groups:
            self.log.append(task_id, "connectors", groups=[
                {"group": g, "name": row["name"], "status": self.connectors.status(row["id"])} for g, row in groups.items()])

    def context_use(self, task_id):
        events = self.events(task_id)
        try:
            provider = self._provider_for(task_id)
        except loop.NeedsPerson:
            provider = None
        return {"parts": loop.context_parts(events), **loop.token_use(events),
                "window": getattr(provider, "window", loop.WINDOW), "compact_at": getattr(provider, "compact_at", loop.COMPACT_AT)}

    def add_task_context(self, task_id, title, text, by, name=None, data=None):
        """An item only this Task can see; its creator may add one at any time."""
        task = self.task(task_id)
        if task["creator"] != by:
            raise PermissionError("only the person who created a Task can add to its Context")
        return self.context.add(self.events(task_id)[0]["repo"], title, text, by, name=name, task=task_id, data=data)

    def delete_task(self, task_id, by):
        """Remove a Task that is not working: its events, saved outputs and its own Context items."""
        task = self.task(task_id)
        if task["creator"] != by:
            raise PermissionError("only the person who created a Task can delete it")
        if task["status"] in (*_ACTIVE, "paused"):
            raise ValueError("stop the Task first")
        if self.context:
            self.context.remove_task(task_id)
        self.log.delete(task_id)

    def findings(self, repo, person):
        """The Findings of a repository, each with whether this person may approve, edit or reject it."""
        out = []
        for found in self.context.findings(repo):
            try:
                creator = self.task(found["task_id"])["creator"]
            except KeyError:  # the Task was deleted
                creator = None
            may = person is not None and person in (creator, self.context.owner)
            out.append({**found, "can_decide": may and found["state"] == "offered",
                        "can_delete": may and found["state"] == "approved"})
        return out

    def decide_finding(self, finding_id, by, action, claim=None, replaces=None):
        """The Task creator or the Host owner approves (maybe editing it, maybe replacing an older one), rejects, or
        deletes an approved one."""
        found = self.context.finding(finding_id)
        try:
            creator = self.task(found["task_id"])["creator"]
        except KeyError:
            creator = None
        if by is None or by not in (creator, self.context.owner):
            raise PermissionError("only the person who created the Task, or the Host owner, may decide this finding")
        if action == "delete":
            return self.context.delete_finding(finding_id)
        self.context.decide_finding(finding_id, action, by, claim, replaces)

    def _visible_findings(self, plan, sandbox):
        """Approved Findings of these repositories that may be shown now, and how many are hidden because the file
        they rest on has changed. A Finding shows as the person approved it."""
        folders, shown, hidden, used = dict(plan), [], 0, 0
        for found in self.context.approved(list(folders)):
            if found["file_hash"]:
                try:
                    now = hashlib.sha256(sandbox.read_file(posixpath.join(folders[found["repo"]], found["file_rel"]))
                                         .encode("utf-8", "surrogateescape")).hexdigest()
                except Exception:
                    now = None
                if now != found["file_hash"]:
                    hidden += 1
                    continue
            evidence = found["evidence"]
            source = (f"file {evidence['path']}" if evidence["type"] == "file" else
                      f"command `{evidence['command']}` printed `{evidence['expected']}`" if evidence["type"] == "command"
                      else f"{evidence['type']}: {evidence['reference']}")
            used += len(found["claim"]) + len(source)
            if used > 8_000:  # shortcut: no search of Findings yet; the newest come first
                break
            shown.append({"id": found["id"], "claim": found["claim"], "checked": found["checked"], "source": source})
        return shown, hidden

    def _find_context(self, task_id, events, sandbox=None):
        """What the Context items say about the request, searched once for each request: a resumed Task reads the same."""
        plan = repos.of(events[0])
        names = [repo for repo, _ in plan]
        if self.context is None or any(e["type"] == "context" for e in loop.since_followup(events)):
            return
        self.context.wait_scope(task_scope(task_id), 60)  # items given with the request are searched too
        names.append(task_scope(task_id))
        ready, total = self.context.count(names)
        findings, hidden = self._visible_findings(plan, sandbox) if sandbox is not None else ([], 0)
        if not total and not findings:
            return
        asked = [e for e in events if e["type"] in ("submitted", "followup")][-1]
        window = getattr(self._provider_for(task_id), "window", loop.WINDOW)
        room = int(min(window * 0.05, 8_000)) * loop.CHARS_PER_TOKEN  # of the context window, in characters
        shown, used, unavailable = [], 0, None
        try:
            for hit in self.context.search(asked.get("request") or asked["text"], names, 20):
                left = room - used
                if left < 200:  # too little room for a passage that says anything
                    break
                # shortcut: no cut-off for how poor a match may be; the best passages come first, so the room is what limits
                shown.append({"item": hit["item"], "source": hit["title"], "text": hit["text"][:left]})
                used += len(shown[-1]["text"])
        except Exception as error:  # the Task goes on without; the stream says why
            unavailable = f"{type(error).__name__}: {error}"[:300]
        self.log.append(task_id, "context", passages=shown, items=ready, unready=total - ready,
                        folders=[{"name": n, "items": c or 0} for n, c in self.context.folders(names)],
                        findings=findings, findings_hidden=hidden,
                        **({"unavailable": unavailable} if unavailable else {}))

    def _set_up(self, task_id, sandbox, log=None):
        if sandbox.run(f"test -f {SETUP_SCRIPT}")[0]:
            return
        code, output = sandbox.run(f"bash {SETUP_SCRIPT}", timeout=SETUP_TIMEOUT)
        output = output[-4000:]
        (log or self.log).append(task_id, "setup", exit_code=code, output=output)
        if code:
            raise RuntimeError(f"{SETUP_SCRIPT} failed with exit code {code}:\n{output}")


def _failure(error):
    """What a failed pull request needs: "agent" (the code can fix it), "person" (a setting, a key) or "retry"."""
    text = str(error)
    if isinstance(error, (OSError, TimeoutError)) or "timed out" in text or re.search(r"answered 5\d\d", text):
        return "retry"
    if isinstance(error, loop.NeedsPerson) or re.search(r"answered (401|403|404)|credential", text):
        return "person"
    return "agent"


def _title(request):
    line = request.strip().split("\n")[0] or "Agent task"
    short = textwrap.shorten(line, 72, placeholder="…")
    return line[:71] + "…" if short == "…" else short  # a first word too long to keep whole


def _merge_into(sandbox, commit):
    """Merge a commit into the Sandbox's checkout without committing; return it, or None if already there."""
    code, output = sandbox.run("git -c user.name=cloud-agent -c user.email=cloud-agent@example.invalid "
                               f"merge -q --no-commit --no-ff {shlex.quote(commit)}")
    if sandbox.run("git rev-parse -q --verify MERGE_HEAD")[0] == 0:
        return commit
    if code:  # shortcut: the Host's copy is 100 commits deep; deepen it if branches part further back than that
        raise RuntimeError(f"the default branch could not be merged: {output[-500:]}")
    return None


def _between(sandbox, start, tree):
    return git(sandbox, "-c core.quotepath=off diff --no-renames --binary --no-ext-diff --no-textconv --no-color "
                        f"--src-prefix=a/ --dst-prefix=b/ -U3 --submodule=short {start} {tree}")


def _clash(sandbox, start, base):
    # staged now means everything changed since base, because _save follows patch_since
    return paths(sandbox, f"{start} {base}") & paths(sandbox, base)
