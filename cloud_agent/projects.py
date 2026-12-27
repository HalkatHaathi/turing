"""Projects: a goal and the repositories it may work in. A Task names its Project in its first event."""
import json
import sqlite3
import time
import uuid
from contextlib import closing

MAX_GOAL, MAX_REPOS = 10_000, 20


class Projects:
    def __init__(self, path):
        self.path = f"{path}.projects"
        self._execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, creator TEXT, goal TEXT NOT NULL, "
                      "repos TEXT NOT NULL, created REAL NOT NULL, archived INTEGER NOT NULL DEFAULT 0)")

    def add(self, creator, goal, repos):
        goal, repos = _goal(goal), _repos(repos)
        project_id = uuid.uuid4().hex[:10]
        self._execute("INSERT INTO projects VALUES (?,?,?,?,?,0)",
                      (project_id, creator, goal, json.dumps(repos), time.time()))
        return project_id

    def change(self, project_id, goal=None, repos=None, archived=None):
        """Change what is given; all of it is checked before any is written."""
        changes = {**({} if goal is None else {"goal": _goal(goal)}),
                   **({} if repos is None else {"repos": json.dumps(_repos(repos))}),
                   **({} if archived is None else {"archived": int(archived)})}
        if changes:
            self._execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                          (*changes.values(), project_id))

    def get(self, project_id):
        return next(iter(self._rows("WHERE id = ?", (project_id,))), None)

    def list(self):
        return self._rows("ORDER BY created DESC")

    def _rows(self, where, args=()):
        names = ("id", "creator", "goal", "repos", "created", "archived")
        rows = self._execute(f"SELECT {', '.join(names)} FROM projects {where}", args)
        return [{**dict(zip(names, row)), "repos": json.loads(row[3]), "archived": bool(row[5])} for row in rows]

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()


def _goal(goal):
    if not isinstance(goal, str) or not goal.strip() or len(goal) > MAX_GOAL:
        raise ValueError(f"say what the Project is for, in at most {MAX_GOAL} characters")
    return goal.strip()


def _repos(repos):
    if not isinstance(repos, list) or not all(isinstance(r, str) and r for r in repos) or not 0 < len(repos) <= MAX_REPOS:
        raise ValueError(f"name 1 to {MAX_REPOS} repositories")
    return list(dict.fromkeys(repos))
