"""Tracks: related Tasks of a Project share one branch and one draft pull request, one Task at a time."""
import subprocess
import threading
import time
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base


def write(name):
    return base.call("run_command", command=f"echo {name} > {name}.txt")


class TrackTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service

    def project(self, *replies):
        service = self.service(*replies)
        return service, service.projects.add(None, "Ship it", [str(self.repo)])

    def submit(self, service, project, **more):
        task_id = service.submit(str(self.repo), "Greet", project=project, wait=False, **more)
        return task_id

    def until(self, service, task_id, *statuses):
        deadline = time.monotonic() + 30
        while (task := service.task(task_id))["status"] not in statuses:
            self.assertLess(time.monotonic(), deadline, task)
            time.sleep(0.05)
        return task

    def files(self, branch):
        there = self.github._remotes[str(self.repo)]
        return subprocess.run(["git", "ls-tree", "--name-only", branch], cwd=there, capture_output=True,
                              check=True).stdout.decode().split()

    def test_two_tasks_in_a_track_leave_one_draft_pull_request_with_both_commits(self):
        service, project = self.project(base.NO_TESTS, write("one"), base.say("done"),
                                        base.NO_TESTS, write("two"), base.say("done"))
        first = self.submit(service, project)
        second = self.submit(service, project, track=service.task(first)["track"])
        self.assertTrue(service.task(second)["waiting"])
        self.until(service, first, "pull_request_opened")
        done = self.until(service, second, "pull_request_opened")
        [pr] = self.github.pull_requests
        self.assertEqual((pr["draft"], pr["branch"]), (True, f"agent/{first}"))
        self.assertEqual((done["pull_request"], done["branch"]), (pr["url"], pr["branch"]))
        self.assertLessEqual({"one.txt", "two.txt"}, set(self.files(pr["branch"])))

    def test_the_owner_marks_a_track_ready_only_when_nothing_in_it_is_active(self):
        service = self.service(base.NO_TESTS, write("one"), base.say("done"))
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        first = self.submit(service, project, creator="me")
        track = service.task(first)["track"]
        with self.assertRaisesRegex(ValueError, "still working"):
            service.ready_track(project, "me", track)
        url = self.until(service, first, "pull_request_opened")["pull_request"]
        with self.assertRaises(ValueError):
            service.ready_track(project, "someone else", track)
        self.assertEqual(service.ready_track(project, "me", track), [url])
        self.assertFalse(self.github.pull_requests[0]["draft"])
        self.assertEqual(service.task(first)["ready"], [url])

    def test_after_the_pull_request_is_merged_the_next_task_starts_a_new_branch(self):
        service, project = self.project(base.NO_TESTS, write("one"), base.say("done"),
                                        base.NO_TESTS, write("two"), base.say("done"))
        first = self.submit(service, project)
        track = self.until(service, first, "pull_request_opened")["track"]
        self.github.states[(str(self.repo), f"agent/{first}")] = "merged"
        second = self.submit(service, project, track=track)
        self.assertEqual(self.until(service, second, "pull_request_opened")["branch"], f"agent/{second}")
        self.assertEqual(len(self.github.pull_requests), 2)

    def test_a_waiting_task_can_be_stopped_and_survives_a_restart(self):
        held, gate = threading.Event(), threading.Event()

        class Held(LocalSandbox):  # the first Task does not get past its Sandbox until the test lets it
            def __enter__(inner):
                held.set()
                gate.wait(30)
                return super().__enter__()

        replies = [base.NO_TESTS, write("one"), base.say("done"), base.NO_TESTS, write("three"), base.say("done")]
        service = TaskService(self.tmp / "events.db", ScriptedProvider(replies), Held, self.github)
        project = service.projects.add(None, "Ship it", [str(self.repo)])
        first = self.submit(service, project)
        track = service.task(first)["track"]
        second, third = (self.submit(service, project, track=track) for _ in range(2))
        held.wait(30)
        service.stop(second)
        self.assertEqual(service.task(second)["status"], "stopped")
        self.assertTrue(service.task(third)["waiting"])
        gate.set()
        self.until(service, first, "pull_request_opened")
        self.until(service, third, "pull_request_opened")
        self.assertEqual(len(self.github.pull_requests), 1)

    def test_a_task_waiting_when_the_host_stops_gets_its_turn_afterwards(self):
        service, project = self.project(base.NO_TESTS, write("one"), base.say("done"))
        first = self.submit(service, project)
        track = self.until(service, first, "pull_request_opened")["track"]
        service.log.append("late", "submitted", repo=str(self.repo), request="Later", creator=None, provider=None,
                           project=project, track=track)
        self.assertTrue(service.task("late")["waiting"])
        service.close()
        again = TaskService(self.tmp / "events.db", ScriptedProvider([base.NO_TESTS, write("two"), base.say("done")]),
                            LocalSandbox, self.github)
        self.until(again, "late", "pull_request_opened")

    def test_another_tracks_task_does_not_wait_and_a_track_is_checked(self):
        service, project = self.project(*[base.say("nothing to do")] * 8)
        first = self.submit(service, project)
        self.assertFalse(service.task(self.submit(service, project))["waiting"])
        track = service.task(first)["track"]
        other = service.projects.add(None, "Another", [str(self.repo)])
        for bad in (dict(project=other, track=track), dict(project=project, track="nope"),
                    dict(project=project, track=track, from_branch="main"), dict(project=project, direct=True)):
            with self.assertRaises(ValueError, msg=bad):
                service.submit(str(self.repo), "x", wait=False, **bad)

    def test_follow_ups_take_their_turn_and_stay_on_the_tracks_pull_request(self):
        service, project = self.project(base.NO_TESTS, write("one"), base.say("done"),
                                        base.NO_TESTS, write("two"), base.say("done"),
                                        write("three"), base.say("done"), write("four"), base.say("done"),
                                        write("five"), base.say("done"))
        first = self.submit(service, project)
        second = self.submit(service, project, track=service.task(first)["track"])
        self.until(service, second, "pull_request_opened")
        service.follow_up(first, "More", wait=False)
        service.follow_up(second, "And more", wait=False)
        self.assertTrue(service.task(second)["waiting"])
        self.until(service, first, "pull_request_opened")
        self.until(service, second, "pull_request_opened")
        [pr] = self.github.pull_requests
        self.assertLessEqual({"one.txt", "two.txt", "three.txt", "four.txt"}, set(self.files(pr["branch"])))
        # once merged, a follow-up of the Task that had joined goes to a branch of its own
        self.github.states[(str(self.repo), pr["branch"])] = "merged"
        service.follow_up(second, "After the merge", wait=False)
        done = self.until(service, second, "pull_request_opened", "failed")
        self.assertEqual((done["status"], done["branch"].startswith(f"agent/{second}")), ("pull_request_opened", True), done)

    def test_a_dependent_task_starts_once_its_need_has_committed(self):
        service, project = self.project(base.NO_TESTS, write("one"), base.say("done"),
                                        base.NO_TESTS, write("two"), base.say("done"))
        first = self.submit(service, project)
        second = self.submit(service, project, needs=[first])
        self.assertEqual((service.task(second)["track"], service.task(second)["needs"]), (service.task(first)["track"], [first]))
        self.until(service, second, "pull_request_opened")
        [pr] = self.github.pull_requests
        self.assertLessEqual({"one.txt", "two.txt"}, set(self.files(pr["branch"])))

    def test_it_stays_held_after_any_other_ending_even_across_a_restart_until_the_need_succeeds(self):
        service, project = self.project(base.NO_TESTS, write("one"), base.say("done"), base.NO_TESTS, base.say("nothing"))
        first = self.submit(service, project)
        track = self.until(service, first, "pull_request_opened")["track"]
        service.log.append(first, "followup", text="again")  # a follow-up that then fails
        service.log.append(first, "finished", status="failed", reason="boom")
        held = self.submit(service, project, needs=[first])
        joined = self.submit(service, project, track=track)  # nothing it needs: the held one is not in its way
        self.until(service, joined, "no_changes")
        self.assertEqual((service.task(held)["status"], service.task(held)["waiting"]), ("queued", True))
        service.close()
        again = TaskService(self.tmp / "events.db",
                            ScriptedProvider([base.say("nothing"), base.NO_TESTS, write("two"), base.say("done")]),
                            LocalSandbox, self.github)
        time.sleep(0.5)
        self.assertTrue(again.task(held)["waiting"])
        again.follow_up(first, "Retry")
        self.until(again, held, "pull_request_opened")

    def test_only_tasks_of_the_same_project_repository_and_track_can_be_waited_for(self):
        service, project = self.project(*[base.say("nothing to do")] * 8)
        first, apart, third = (self.submit(service, project) for _ in range(3))
        other = service.projects.add(None, "Another", [str(self.repo)])
        for bad in (dict(project=other, needs=[first]), dict(project=project, needs=["nope"]),
                    dict(project=project, needs=[first, apart, third]), dict(needs=[first])):
            with self.assertRaises(ValueError, msg=bad):
                service.submit(str(self.repo), "x", wait=False, **bad)


class UpdateTrackTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service
    until = TrackTest.until

    def track(self, *more):
        service = self.service(base.NO_TESTS, base.call("write_file", path="greeting.txt", content="ours\n"),
                               base.say("done"), *more)
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        first = service.submit(str(self.repo), "Greet", creator="me", project=project)
        return service, project, service.task(first)

    def moves(self, path, text):
        (self.repo / path).write_text(text)
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "theirs"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def git(self, *args):
        there = self.github._remotes[str(self.repo)]
        return subprocess.run(["git", *args], cwd=there, capture_output=True, check=True).stdout.decode()

    def test_a_clean_merge_needs_no_task(self):
        service, project, first = self.track()
        self.moves("other.txt", "theirs\n")
        self.assertEqual(service.update_track(project, "me", first["track"]), [])
        self.assertEqual(self.git("show", f"{first['branch']}:other.txt"), "theirs\n")
        self.assertEqual(len(service.tasks()), 1)

    def test_a_conflict_is_resolved_by_a_task_and_pushed_with_two_parents(self):
        service, project, first = self.track(
            base.NO_TESTS, base.call("write_file", path="greeting.txt", content="both\n"), base.say("resolved"))
        self.moves("greeting.txt", "theirs\n")
        self.moves("other.txt", "new\n")
        before = self.git("rev-parse", first["branch"]).strip()
        with self.assertRaisesRegex(ValueError, "resolving"):
            service.ready_track(project, "me", first["track"])
        [task_id] = [t["id"] for t in service.tasks() if t["id"] != first["id"]]
        task = self.until(service, task_id, "pull_request_opened", "failed", "unfinished", "paused")
        self.assertEqual(task["status"], "pull_request_opened", task)
        parents = self.git("rev-list", "--parents", "-n1", first["branch"]).split()[1:]
        self.assertEqual(parents, [before, subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, check=True,
                                                          capture_output=True).stdout.decode().strip()])
        self.assertEqual([self.git("show", f"{first['branch']}:{p}") for p in ("greeting.txt", "other.txt")],
                         ["both\n", "new\n"])
        service.ready_track(project, "me", first["track"])
        self.assertFalse(self.github.pull_requests[0]["draft"])

    def test_markers_left_behind_push_nothing(self):
        service, project, first = self.track(base.NO_TESTS, base.say("done"))
        self.moves("greeting.txt", "theirs\n")
        before = self.git("rev-parse", first["branch"])
        [task_id] = service.update_track(project, "me", first["track"], wait=True)
        self.assertEqual(service.task(task_id)["status"], "unfinished", service.task(task_id))
        self.assertIn("greeting.txt", service.task(task_id)["reason"])
        self.assertEqual(self.git("rev-parse", first["branch"]), before)


class TwoTracksTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service
    git = UpdateTrackTest.git

    def test_the_other_track_is_merged_in_first_and_the_pull_request_says_what_to_merge_first(self):
        service = self.service(base.NO_TESTS, write("one"), base.say("done"),
                               base.NO_TESTS, write("two"), base.say("done"),
                               base.NO_TESTS, base.call("run_command", command="cat one.txt two.txt > three.txt"),
                               base.say("done"))
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        one, two = (service.submit(str(self.repo), n, creator="me", project=project) for n in ("one", "two"))
        three = service.submit(str(self.repo), "both", creator="me", project=project, needs=[one, two])
        task = service.task(three)
        self.assertEqual((task["status"], task["track"]), ("pull_request_opened", service.task(one)["track"]), task)
        branch = service.task(one)["branch"]
        self.assertEqual(self.git("show", f"{branch}:three.txt"), "one\ntwo\n")
        self.assertEqual(len(self.git("rev-list", "--parents", "-n1", branch).split()), 3)
        [pr] = [p for p in self.github.pull_requests if p["branch"] == branch]
        self.assertIn(f"## Merge first\n- {service.task(two)['pull_request']}", pr["body"])
