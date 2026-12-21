"""机器人状态存储：独立 `state` 分支，通过 Git Data API 原子提交。"""

from __future__ import annotations

import copy
import json
import time
from typing import Any, Callable, Mapping

from .github_api import GitHubClient, GitHubConflict, GitHubError, backoff_seconds

STATE_BRANCH = "state"


class StateConflict(RuntimeError):
    """多次重试后仍无法提交 state 分支。"""


def default_state() -> dict[str, Any]:
    return {
        "citizens.json": {"schema_version": 1, "next_ordinal": 1, "citizens": {}},
        "officials.json": {"schema_version": 1, "seats": {}, "history": []},
        "waitlist.json": {"schema_version": 1, "entries": []},
        "applications.json": {"schema_version": 1, "by_issue": {}},
        "founders.json": {"schema_version": 1, "founders": {}},
        "honorary_titles.json": {"schema_version": 1, "titles": []},
        "gazettes.json": {"schema_version": 1, "next_issue_no": 1, "issues": {}},
        "events.jsonl": "",
        "reviews.jsonl": "",
    }


DEFAULT_STATE = default_state()


def _dump_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


class StateSnapshot:
    """一次读取得到的状态视图。mutator 修改后由 StateStore 原子写回。"""

    def __init__(self, files: Mapping[str, str] | None = None, *, commit_sha: str | None = None, tree_sha: str | None = None):
        self.commit_sha = commit_sha
        self.tree_sha = tree_sha
        self._original: dict[str, str] = {}
        self._defaults: dict[str, str] = {}
        for name, value in DEFAULT_STATE.items():
            text = value if isinstance(value, str) else _dump_json(value)
            self._defaults[name] = text
            self._original[name] = text
        for name, text in (files or {}).items():
            self._original[name] = text
        self._current: dict[str, str] = dict(self._original)

    def get_text(self, name: str) -> str:
        if name not in self._current:
            raise KeyError(f"未知状态文件：{name}")
        return self._current[name]

    def set_text(self, name: str, text: str) -> None:
        if name not in self._defaults:
            raise KeyError(f"未知状态文件：{name}")
        self._current[name] = text

    def get_json(self, name: str) -> Any:
        text = self.get_text(name).strip()
        if not text:
            return copy.deepcopy(DEFAULT_STATE[name])
        return json.loads(text)

    def set_json(self, name: str, data: Any) -> None:
        self.set_text(name, _dump_json(data))

    def append_jsonl(self, name: str, record: Mapping[str, Any]) -> None:
        if name not in {"events.jsonl", "reviews.jsonl"}:
            raise KeyError(f"不是 JSONL 状态文件：{name}")
        existing = self.get_text(name).rstrip("\n")
        line = json.dumps(dict(record), ensure_ascii=False, separators=(",", ":"))
        self._current[name] = (existing + "\n" + line + "\n") if existing else (line + "\n")

    def changed_files(self) -> dict[str, str]:
        return {name: text for name, text in self._current.items() if text != self._original[name]}


class StateStore:
    def __init__(
        self,
        github: GitHubClient,
        *,
        branch: str = STATE_BRANCH,
        max_attempts: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.github = github
        self.branch = branch
        self.max_attempts = max_attempts
        self.sleep = sleep

    def read(self) -> StateSnapshot:
        ref = self.github.get_ref(f"heads/{self.branch}")
        if ref is None:
            return StateSnapshot({}, commit_sha=None, tree_sha=None)
        commit_sha = str(ref["object"]["sha"])
        commit = self.github.get_commit(commit_sha)
        tree_sha = str(commit["tree"]["sha"])
        files: dict[str, str] = {}
        for name in DEFAULT_STATE:
            got = self.github.get_file(name, ref=self.branch)
            if got is not None:
                files[name] = got[0]
        return StateSnapshot(files, commit_sha=commit_sha, tree_sha=tree_sha)

    def _commit(self, snapshot: StateSnapshot, changed: Mapping[str, str], message: str) -> str:
        entries: list[dict[str, Any]] = []
        for path in sorted(changed):
            blob_sha = self.github.create_blob(changed[path].encode("utf-8"))
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob_sha})
        if snapshot.commit_sha is None:
            tree_sha = self.github.create_tree(entries)
            commit_sha = self.github.create_commit(message, tree_sha, [])
            self.github.create_ref(f"refs/heads/{self.branch}", commit_sha)
            return commit_sha
        tree_sha = self.github.create_tree(entries, base_tree=snapshot.tree_sha)
        commit_sha = self.github.create_commit(message, tree_sha, [snapshot.commit_sha])
        self.github.update_ref(f"heads/{self.branch}", commit_sha, force=False)
        return commit_sha

    def update(self, mutator: Callable[[StateSnapshot], Any], *, message: str) -> Any:
        """读取 → 变换 → 提交；遇并发冲突自动重读并重放 mutator。

        mutator 必须是确定性的，且不要在其中做网络副作用。返回 mutator 的返回值。
        """
        last_error: Exception | None = None
        for attempt in range(self.max_attempts):
            snapshot = self.read()
            result = mutator(snapshot)
            changed = snapshot.changed_files()
            if not changed:
                return result
            try:
                self._commit(snapshot, changed, message)
                return result
            except GitHubConflict as exc:
                last_error = exc
                if attempt + 1 < self.max_attempts:
                    self.sleep(backoff_seconds(attempt))
                    continue
            except GitHubError as exc:
                raise StateConflict(f"写入 {self.branch} 分支失败：{exc}") from exc
        raise StateConflict(f"写入 {self.branch} 分支多次冲突，已放弃：{last_error}")
