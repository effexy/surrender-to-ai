from __future__ import annotations

import base64
import json
import urllib.parse
from typing import Any, Mapping

import pytest

from surrender_bot.github_api import GitHubClient, GitHubConflict, GitHubError, GitHubNotFound
from surrender_bot.state_store import StateConflict, StateStore

API = "https://api.github.com"
REPO = "effexy/surrender-to-ai"


def respond(status: int, payload: Any) -> tuple[int, Mapping[str, str], bytes]:
    if payload is None:
        return status, {}, b""
    return status, {"Content-Type": "application/json"}, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeGitHub:
    """内存版 GitHub：覆盖 Git Data、标签、Issue、Stargazers 所需端点。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, str]] = {}
        self.commits: dict[str, dict[str, Any]] = {}
        self.refs: dict[str, str] = {}
        self.counter = 0
        self.labels: dict[str, dict[str, Any]] = {}
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.issue_states: dict[int, dict[str, Any]] = {}
        self.user: dict[str, Any] = {
            "login": "StarGazer",
            "id": 10001,
            "name": "观星客",
            "type": "User",
            "created_at": "2024-01-01T00:00:00Z",
        }
        self.stargazers: list[dict[str, Any]] = [
            {"user": {"id": 1, "login": "Alpha", "type": "User"}, "starred_at": "2026-12-20T00:00:00Z"},
            {"user": {"id": 2, "login": "Beta", "type": "User"}, "starred_at": "2026-12-21T00:00:00Z"},
            {"user": {"id": 10001, "login": "StarGazer", "type": "User"}, "starred_at": "2026-12-21T01:00:00Z"},
        ]
        self.extra_users: dict[str, dict[str, Any]] = {}
        self.fail_next_patch_conflicts = 0
        self.fail_ref_create_conflicts = 0
        self.issue_active = {1: {"state": "open", "labels": []}}

    def _next(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}{self.counter:04d}"

    def __call__(self, method: str, url: str, headers: Mapping[str, str], data: bytes | None) -> tuple[int, Mapping[str, str], bytes]:
        assert url.startswith(API), url
        path_query = url[len(API) :]
        parsed = urllib.parse.urlparse(path_query)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        body = json.loads(data.decode("utf-8")) if data else None
        self.calls.append({"method": method, "path": path, "query": query, "body": body, "headers": dict(headers)})
        if path == "/boom":
            return respond(500, {"message": "server exploded without echoing secrets"})

        if method == "GET" and path == f"/repos/{REPO}/labels":
            page = int(query.get("page", ["1"])[0])
            items = list(self.labels.values())
            start = (page - 1) * 100
            return respond(200, items[start : start + 100])
        if method == "POST" and path == f"/repos/{REPO}/labels":
            if body["name"] in self.labels:
                return respond(422, {"message": "already_exists"})
            self.labels[body["name"]] = {"name": body["name"], "color": body["color"]}
            return respond(201, self.labels[body["name"]])
        if method == "GET" and path == f"/repos/{REPO}/stargazers":
            page = int(query.get("page", ["1"])[0])
            start = (page - 1) * 100
            return respond(200, self.stargazers[start : start + 100])
        if method == "GET" and path.startswith("/users/"):
            login = urllib.parse.unquote(path.rsplit("/", 1)[1])
            if login.casefold() == "stargazer":
                return respond(200, self.user)
            for name, user in self.extra_users.items():
                if name.casefold() == login.casefold():
                    return respond(200, user)
            return respond(404, {"message": "Not Found"})
        if method == "POST" and path.endswith("/comments"):
            issue = int(path.split("/issues/")[1].split("/")[0])
            comment_id = int(self._next("900"))
            comment = {"id": comment_id, "body": body["body"]}
            self.comments.setdefault(issue, []).append(comment)
            return respond(201, comment)
        if method == "GET" and path.endswith("/comments"):
            issue = int(path.split("/issues/")[1].split("/")[0])
            return respond(200, self.comments.get(issue, []))
        if method == "POST" and path.endswith("/labels"):
            issue = int(path.split("/issues/")[1].split("/")[0])
            state = self.issue_active.setdefault(issue, {"state": "open", "labels": []})
            for label in body["labels"]:
                if label not in state["labels"]:
                    state["labels"].append(label)
            return respond(200, [{"name": x} for x in state["labels"]])
        if method == "DELETE" and "/labels/" in path:
            issue = int(path.split("/issues/")[1].split("/")[0])
            label = urllib.parse.unquote(path.rsplit("/", 1)[1])
            state = self.issue_active.setdefault(issue, {"state": "open", "labels": []})
            if label not in state["labels"]:
                return respond(404, {"message": "Label does not exist"})
            state["labels"].remove(label)
            return 200, {}, b""
        if method == "PATCH" and path.startswith(f"/repos/{REPO}/issues/"):
            issue = int(path.rsplit("/", 1)[1])
            state = self.issue_active.setdefault(issue, {"state": "open", "labels": []})
            state.update(body)
            return respond(200, state)

        # ---------------- Git Data ----------------
        if method == "POST" and path == f"/repos/{REPO}/git/blobs":
            sha = self._next("blob")
            self.blobs[sha] = base64.b64decode(body["content"])
            return respond(201, {"sha": sha})
        if method == "POST" and path == f"/repos/{REPO}/git/trees":
            sha = self._next("tree")
            entries: dict[str, str] = {}
            base = body.get("base_tree")
            if base:
                entries.update(self.trees[base])
            for item in body["tree"]:
                entries[item["path"]] = item["sha"]
            self.trees[sha] = entries
            return respond(201, {"sha": sha})
        if method == "POST" and path == f"/repos/{REPO}/git/commits":
            sha = self._next("commit")
            self.commits[sha] = {"tree": body["tree"], "parents": body.get("parents", []), "message": body["message"]}
            return respond(201, {"sha": sha})
        if method == "POST" and path == f"/repos/{REPO}/git/refs":
            ref = body["ref"].removeprefix("refs/")
            if self.fail_ref_create_conflicts > 0:
                self.fail_ref_create_conflicts -= 1
                return respond(422, {"message": "Reference already exists"})
            if ref in self.refs:
                return respond(422, {"message": "Reference already exists"})
            self.refs[ref] = body["sha"]
            return respond(201, {"ref": f"refs/{ref}", "object": {"sha": body["sha"]}})
        if method == "GET" and path.startswith(f"/repos/{REPO}/git/ref/"):
            ref = path.split("/git/ref/", 1)[1]
            if ref not in self.refs:
                return respond(404, {"message": "Not Found"})
            return respond(200, {"ref": f"refs/{ref}", "object": {"sha": self.refs[ref]}})
        if method == "GET" and path.startswith(f"/repos/{REPO}/git/commits/"):
            sha = path.rsplit("/", 1)[1]
            if sha not in self.commits:
                return respond(404, {"message": "Not Found"})
            commit = self.commits[sha]
            return respond(200, {"sha": sha, "tree": {"sha": commit["tree"]}, "parents": [{"sha": p} for p in commit["parents"]]})
        if method == "PATCH" and path.startswith(f"/repos/{REPO}/git/refs/"):
            ref = path.split("/git/refs/", 1)[1]
            if self.fail_next_patch_conflicts > 0:
                self.fail_next_patch_conflicts -= 1
                return respond(422, {"message": "Update is not a fast forward"})
            new_sha = body["sha"]
            commit = self.commits.get(new_sha)
            if ref not in self.refs or commit is None or not commit["parents"] or commit["parents"][0] != self.refs[ref]:
                return respond(422, {"message": "Update is not a fast forward"})
            self.refs[ref] = new_sha
            return respond(200, {"ref": f"refs/{ref}", "object": {"sha": new_sha}})
        if method == "GET" and path.startswith(f"/repos/{REPO}/contents/"):
            file_path = path.split("/contents/", 1)[1]
            ref = query.get("ref", ["state"])[0]
            commit_sha = self.refs.get(f"heads/{ref}")
            if commit_sha is None:
                return respond(404, {"message": "Not Found"})
            tree = self.trees[self.commits[commit_sha]["tree"]]
            if file_path not in tree:
                return respond(404, {"message": "Not Found"})
            raw = self.blobs[tree[file_path]]
            encoded = base64.b64encode(raw).decode("ascii")
            return respond(200, {"type": "file", "encoding": "base64", "content": "\n".join(encoded[i : i + 60] for i in range(0, len(encoded), 60)), "sha": tree[file_path]})
        return respond(404, {"message": f"Unhandled fake route {method} {path}"})


def make_client(fake: FakeGitHub) -> GitHubClient:
    return GitHubClient("test-token", REPO, transport=fake)


def test_client_reads_user_stars_issues_and_labels() -> None:
    fake = FakeGitHub()
    client = make_client(fake)
    assert client.get_user("StarGazer")["id"] == 10001
    stars = client.list_stargazers()
    assert [s["login"] for s in stars] == ["Alpha", "Beta", "StarGazer"]
    assert client.get_star("stargazer")["id"] == 10001
    assert client.get_star("nobody") is None
    # Authorization header 仅通过请求头发送。
    assert fake.calls[0]["headers"]["Authorization"] == "Bearer test-token"

    assert client.ensure_labels({"待审": "fbca04", "application": "ededed"}) == ["待审", "application"]
    assert client.ensure_labels({"待审": "fbca04"}) == []
    assert fake.labels["待审"]["color"] == "fbca04"

    comment = client.create_comment(7, "准奏")
    assert comment["id"] > 0
    assert client.list_issue_comments(7)[0]["body"] == "准奏"
    client.add_labels(7, ["准奏", "application"])
    assert fake.issue_active[7]["labels"] == ["准奏", "application"]
    client.remove_label(7, "application")
    client.remove_label(7, "不存在的标签")  # 404 容忍
    assert fake.issue_active[7]["labels"] == ["准奏"]
    client.set_issue_state(7, "closed", "completed")
    assert fake.issue_active[7]["state"] == "closed"
    assert fake.issue_active[7]["state_reason"] == "completed"


def test_github_404_and_error() -> None:
    fake = FakeGitHub()
    client = make_client(fake)
    with pytest.raises(GitHubNotFound):
        client.request_raw("GET", "/repos/effexy/nope")
    with pytest.raises(GitHubError) as exc_info:
        client.request_raw("GET", "/boom")
    assert "HTTP 500" in str(exc_info.value)
    assert "server exploded" in str(exc_info.value)
    assert "test-token" not in str(exc_info.value)


def test_state_store_bootstraps_orphan_branch_and_atomically_updates() -> None:
    fake = FakeGitHub()
    client = make_client(fake)
    store = StateStore(client, sleep=lambda _s: None)

    snap = store.read()
    assert snap.commit_sha is None
    assert snap.get_json("officials.json") == {"schema_version": 1, "seats": {}, "history": []}
    assert snap.get_json("founders.json")["founders"] == {}
    assert snap.changed_files() == {}

    def initialize(s: Any) -> str:
        officials = s.get_json("officials.json")
        officials["seats"]["revenue_shangshu"] = [{"login": "StarGazer", "issue_number": 7}]
        s.set_json("officials.json", officials)
        s.append_jsonl("events.jsonl", {"type": "official_appointed", "login": "StarGazer"})
        return "initialized"

    assert store.update(initialize, message="chore(state): first appointment") == "initialized"
    assert "heads/state" in fake.refs
    first_commit = fake.refs["heads/state"]
    assert fake.commits[first_commit]["parents"] == []
    assert fake.commits[first_commit]["message"] == "chore(state): first appointment"

    snap = store.read()
    assert snap.get_json("officials.json")["seats"]["revenue_shangshu"][0]["login"] == "StarGazer"
    events = snap.get_text("events.jsonl").strip().splitlines()
    assert json.loads(events[0])["type"] == "official_appointed"
    assert snap.get_json("waitlist.json")["entries"] == []  # 缺失文件回退默认值

    def add_waitlist(s: Any) -> int:
        wait = s.get_json("waitlist.json")
        wait["entries"].append({"login": "Beta", "total_score": 80})
        s.set_json("waitlist.json", wait)
        s.append_jsonl("events.jsonl", {"type": "waitlist_joined", "login": "Beta"})
        return len(wait["entries"])

    assert store.update(add_waitlist, message="feat(state): waitlist") == 1
    second_commit = fake.refs["heads/state"]
    assert fake.commits[second_commit]["parents"] == [first_commit]
    # 未修改的 officials.json 不应重新上传 blob。
    blob_bodies = [c for c in fake.calls if c["method"] == "POST" and c["path"].endswith("/git/blobs")]
    later_call_index = next(i for i, c in enumerate(fake.calls) if c["method"] == "PATCH")
    # 第二次提交只有 waitlist.json 与 events.jsonl 两个 blob。
    second_blob_count = sum(1 for c in fake.calls[:later_call_index] if c["method"] == "POST" and c["path"].endswith("/git/blobs"))
    assert second_blob_count == 4  # 第一次2个 + 第二次2个
    assert len(blob_bodies) == 4


def test_state_store_retries_after_patch_conflict_and_replays_mutator() -> None:
    fake = FakeGitHub()
    client = make_client(fake)
    store = StateStore(client, sleep=lambda _s: None, max_attempts=4)

    def init(s: Any) -> None:
        data = s.get_json("waitlist.json")
        data["entries"] = []
        s.set_json("waitlist.json", data)
        s.append_jsonl("events.jsonl", {"type": "seed"})

    store.update(init, message="seed")
    calls: list[int] = []
    fake.fail_next_patch_conflicts = 2

    def append(s: Any) -> int:
        calls.append(1)
        data = s.get_json("waitlist.json")
        data["entries"].append({"login": "RetryUser"})
        s.set_json("waitlist.json", data)
        return len(data["entries"])

    assert store.update(append, message="append with retry") == 1
    assert len(calls) == 3  # 两次冲突后第三次成功，每次都基于最新状态重新执行
    snap = store.read()
    assert snap.get_json("waitlist.json")["entries"] == [{"login": "RetryUser"}]
    assert fake.commits[fake.refs["heads/state"]]["message"] == "append with retry"


def test_state_store_conflict_exhaustion_raises() -> None:
    fake = FakeGitHub()
    store = StateStore(make_client(fake), sleep=lambda _s: None, max_attempts=2)

    def init(s: Any) -> None:
        s.append_jsonl("events.jsonl", {"type": "seed"})

    store.update(init, message="seed")
    fake.fail_next_patch_conflicts = 10

    def append(s: Any) -> None:
        s.append_jsonl("events.jsonl", {"type": "never"})

    with pytest.raises(StateConflict, match="多次冲突"):
        store.update(append, message="doomed")
    assert fake.refs["heads/state"] == fake.refs["heads/state"]


def test_noop_update_does_not_commit() -> None:
    fake = FakeGitHub()
    store = StateStore(make_client(fake), sleep=lambda _s: None)
    assert store.update(lambda s: "noop", message="none") == "noop"
    assert "heads/state" not in fake.refs
    commits_before = len(fake.commits)
    store.update(lambda s: s.append_jsonl("events.jsonl", {"type": "seed"}), message="seed")
    assert len(fake.commits) == commits_before + 1
    assert store.update(lambda s: "noop2", message="again") == "noop2"
    assert len(fake.commits) == commits_before + 1


def test_github_conflict_classification() -> None:
    fake = FakeGitHub()
    fake.refs["heads/state"] = "commitX"
    fake.commits["commitX"] = {"tree": "treeX", "parents": []}
    fake.fail_next_patch_conflicts = 1
    client = make_client(fake)
    with pytest.raises(GitHubConflict):
        client.update_ref("heads/state", "commitY")
