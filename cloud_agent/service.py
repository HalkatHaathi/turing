import fcntl
import hashlib
import os
import posixpath
import re
import textwrap
import threading
import time
import uuid
from contextlib import contextmanager, suppress

from dbos import DBOS, SetWorkflowID

from . import changes, insights, jobs, loop, reading, repos
from .github import Reconnect
from .automations import Automations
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
# DBOS is one per process, so one service at a time is the live one
_live = None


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
        if keep:
            threading.Thread(target=self._sweeper, daemon=True).start()
        self._activate()

    def submit(self, repo, request, wait=True, creator=None, provider=None, review=False, ask=False, attach=(), items=(),
               from_branch=None, direct=False):
        """Queue a Task and return its id once it has ended, or at once with wait=False.

        Failures are recorded, not raised."""
        self._activate()
        self._owned(creator, provider)
        attach = list(attach)
        repos.plan(repo, attach)  # refuses what cannot work, before anything starts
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
            if not from_branch or attach:
                raise ValueError("committing to a branch takes one repository and the branch to commit to")
            if github.branches(repo)["default"] == from_branch:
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
                        **({"from_branch": from_branch} if from_branch else {}), **({"direct": True} if direct else {}))
        if review:
            self.log.append(task_id, "mode", mode="review")
        self._start(task_id, task_id, wait)
        return task_id

    def follow_up(self, task_id, message, wait=True):
        """Ask for more work on a Task's pull request (it arrives as further commits), or a further question."""
        self._activate()
        task = self.task(task_id)
        if task["status"] in (*_ACTIVE, "paused") or not (task["pull_requests"] or task["kind"] == "ask"):
            raise ValueError(f"Task {task_id} has no pull request to follow up, or is not at rest")
        self._not_pushing(task_id)
        if not message.strip():
            raise ValueError("say what the follow-up should do")
        self.log.append(task_id, "followup", text=message)
        self._start(task_id, self._workflow_id(task_id), wait)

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
        self.log.append(task_id, "stop_requested")

    def trash(self, task_id, deleted=True):
        """Put a Task in the trash, or take it out again; nothing of it is removed."""
        if deleted and self.task(task_id)["status"] in _ACTIVE:
            raise ValueError("stop the Task first")
        self.log.append(task_id, "trashed" if deleted else "restored")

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
            DBOS.retrieve_workflow(self._workflow_id(task_id)).get_result()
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

    def _workflow_id(self, task_id):
        times = sum(e["type"] in _NEW_WORK for e in self.events(task_id))
        return f"{task_id}.{times}" if times else task_id

    def _start(self, task_id, workflow_id, wait=True):
        self._activate()
        with SetWorkflowID(workflow_id):
            queue = self._questions if self.events(task_id)[0].get("kind") == "ask" else self._queue
            handle = queue.enqueue(_task_workflow, task_id)
        if wait:
            handle.get_result()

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
        insights.record("task", "finished", 0, status, who=owner)
        if status == "failed":
            insights.fail("task", "run", "failed", data.get("reason", ""), owner, task_id)
        if self.alerts:
            self.alerts.notify("task_finished", owner, task_id, status)
        if status == "pull_request_opened":
            self._rest(task_id)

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
        return {**task, "deleted": marks[-1:] == ["trashed"], "pull_requests": pull_requests, "attach": submitted.get("attach", []), "from_branch": submitted.get("from_branch"),
                "direct": bool(self._direct(events)),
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
        """Every Task, oldest first."""
        return [self.task(task_id) for task_id in self.log.tasks()]

    def _work(self, task_id):
        """One attempt in a new Sandbox, carrying on from what the Event log says was done before."""
        if self.events(task_id)[0].get("kind") == "ask":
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
        parts = []
        for repo, folder in repos.of(events[0]):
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
        self._read_notes(task_id, repos.Folder(reader, parts[0][0]) if parts[0][0] else reader, events)
        self._find_context(task_id, self.events(task_id), reader)

        def check_stopped():
            if self._stopped(task_id):
                raise loop.Stopped()

        reply = loop.run(task_id, self.log, self._provider_for(task_id), reader, reading.NoTesting(),
                         check_time=check_stopped, context=self._context_of(task_id))
        self._finish(task_id, "answered", reason=reply)

    def _work_in(self, task_id, sandbox, check_time):
        events = self.events(task_id)
        if len(repos.of(events[0])) > 1:
            return self._work_in_many(task_id, sandbox, check_time, events)
        repo, request = events[0]["repo"], events[0]["request"]
        followups = [e for e in events if e["type"] == "followup"]
        since = loop.since_followup(events)
        earlier = [e for e in since if e["type"] == "sandbox_ready"]
        clone = self._approach(task_id, repo, events, followups, self.log)
        try:
            with self._gh(task_id).checkout(repo, clone, **({} if clone else self._from(self.events(task_id), repo))) as source:
                sandbox.upload(source)
        except (ValueError, loop.Interrupted, loop.NeedsPerson):  # a repository named wrongly stays wrong
            raise
        except Exception as error:
            raise loop.Interrupted(f"{type(error).__name__}: {error}") from None
        start = git(sandbox, "rev-parse HEAD").strip()
        events = self.events(task_id)
        pr_branch = self._branch(task_id, repo, events)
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
            return self._save(task_id, sandbox, start, base, patch_since(sandbox, base))

        try:
            final_reply = loop.run(task_id, self.log, self._provider_for(task_id), sandbox, testing,
                                   resumed=bool(earlier), check_time=check_time,
                                   risky=self._risky_for(task_id), context=self._context_of(task_id))
            if self._stopped(task_id):  # pressed during the tests
                raise loop.Stopped()
        except loop.Stopped:
            saved = save_work()
            self._finish(task_id, "stopped", reason="stopped by the person who created it",
                         draft_available=saved and not followups)
            return
        except loop.Unfinished as unfinished:
            saved = save_work()
            # with a pull request already open there is nothing separate to offer as a draft
            self._finish(task_id, "unfinished", reason=str(unfinished), draft_available=saved and not followups)
            return
        except Exception:
            with suppress(Exception):  # keep what we can, but report the original failure
                save_work()
            raise
        if not testing.patch:
            self._finish(task_id, "no_changes", reason=final_reply or "the agent made no changes")
            return
        if not self._save(task_id, sandbox, start, base, testing.patch):
            raise RuntimeError("no pull request: the agent changed files that the setup script also changed: "
                               + ", ".join(sorted(_clash(sandbox, start, base))))
        body = f"{final_reply}\n\n{testing.report}"
        left = changes.unreviewed(loop.since_followup(self.events(task_id)), testing.patch)
        if left:
            body += "\n\n## Not reviewed\n" + "\n".join(f"- {path} (+{add} −{gone})" for path, add, gone in left)
        direct = self._direct(self.events(task_id), repo)
        if not clone:
            self._check_head(task_id, repo, start)
        message = f"{_title(followups[-1]['text'] if followups else request)}\n\n{body}"
        try:
            if direct:
                # shortcut: a Host that dies between this push and its record redoes the work and finds nothing to
                # change; record the commit before pushing if that happens
                url = self._gh(task_id).commit_to(repo, direct, commit=start, message=message, patch=testing.patch)
            elif clone:
                url = self._gh(task_id).push(repo, clone, commit=start, message=message, patch=testing.patch)
            else:
                url = self._open(task_id, repo, start, request, body, testing.patch, branch=pr_branch)
        except loop.NeedsPerson:  # GitHub no longer accepts the Owner's token: paused until they sign in again
            raise
        except Exception as error:  # the work is saved: as a draft, or for the next follow-up
            self._finish(task_id, "failed", reason=f"{type(error).__name__}: {error}",
                         draft_available=bool(direct) or not followups)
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
                try:
                    if clones[part.repo] and part.repo not in delivered:
                        message = f"{_title(followups[-1]['text'])}\n\n{body}"
                        url = self._gh(task_id).push(part.repo, clones[part.repo], commit=part.start, message=message,
                                               patch=part.testing.patch)
                    else:  # opening again for the same branch updates that pull request
                        url = self._open(task_id, part.repo, part.start, request, body, part.testing.patch,
                                         branch=pr_branches[part.repo])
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
            return events[0]["from_branch"]
        renewed = sum(e["type"] == "renewed" and e.get("repo", events[0]["repo"]) == repo for e in events)
        return f"agent/{task_id}" + (f"-{renewed + 1}" if renewed else "")

    def _direct(self, events, repo=None):
        """The chosen branch while the Task commits straight onto it, else None."""
        if not events[0].get("direct") or (repo and repo != events[0]["repo"]) \
                or any(e["type"] == "separated" for e in events):
            return None
        return events[0]["from_branch"]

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
        if not name or repo != primary or any(e["type"] == "renewed" and e.get("repo", primary) == repo for e in events):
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

    def _open(self, task_id, repo, commit, request, body, patch, draft=False, branch=None):
        named = self._from(self.events(task_id), repo)
        return self._gh(task_id).open_pull_request(
            repo, branch=branch or f"agent/{task_id}", commit=commit, title=_title(request), body=body, patch=patch,
            draft=draft, **named)

    def _read_notes(self, task_id, sandbox, events):
        """The repository's own notes for agents, kept in the Event log so that a resumed Task reads the same."""
        found = {}
        for name in NOTE_FILES:
            if isinstance(sandbox, reading.Reader):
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


def _clash(sandbox, start, base):
    # staged now means everything changed since base, because _save follows patch_since
    return paths(sandbox, f"{start} {base}") & paths(sandbox, base)
