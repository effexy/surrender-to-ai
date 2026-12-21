"""GitHub REST / Git Data API 的最小客户端（仅标准库，可注入 transport 做离线测试）。"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping


class GitHubError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class GitHubConflict(GitHubError):
    """Git ref 并发更新冲突，调用方应重新读取状态后重试。"""


HttpResult = tuple[int, Mapping[str, str], bytes]
Transport = Callable[[str, str, Mapping[str, str], bytes | None], HttpResult]


class GitHubClient:
    def __init__(
        self,
        token: str,
        repository: str,
        *,
        api_url: str = "https://api.github.com",
        timeout: float = 30.0,
        transport: Transport | None = None,
        user_agent: str = "surrender-to-ai-bot/0.1",
    ) -> None:
        if not token:
            raise GitHubError("GITHUB_TOKEN 未设置")
        if repository.count("/") != 1:
            raise GitHubError(f"GITHUB_REPOSITORY 格式应为 owner/repo：{repository!r}")
        self._token = token
        self.owner, self.repo = repository.split("/", 1)
        self.repository = repository
        self.api_url = api_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport or self._urllib_transport
        self.user_agent = user_agent

    # ------------------------------------------------------------------ transport
    def _urllib_transport(
        self, method: str, url: str, headers: Mapping[str, str], data: bytes | None
    ) -> HttpResult:
        request = urllib.request.Request(url, data=data, headers=dict(headers), method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:  # pragma: no cover - defensive
                body = b""
            return exc.code, dict(exc.headers.items()) if exc.headers else {}, body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubError(f"GitHub 网络错误：{exc}") from exc

    def request_raw(
        self,
        method: str,
        path: str,
        *,
        body: Any | None = None,
        accept: str | None = None,
    ) -> Any:
        url = self.api_url + path if path.startswith("/") else f"{self.api_url}/{path}"
        headers: dict[str, str] = {
            "Authorization": f"Bearer {self._token}",
            "Accept": accept or "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": self.user_agent,
        }
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        status, response_headers, raw = self._transport(method, url, headers, data)
        if status == 404:
            raise GitHubNotFound(f"GitHub 404：{method} {path}", status=404)
        if not 200 <= status < 300:
            message = ""
            try:
                parsed_error = json.loads(raw.decode("utf-8", errors="replace"))
                message = str(parsed_error.get("message", ""))
                errors = parsed_error.get("errors")
                if errors:
                    message += f" {errors}"
            except Exception:
                message = raw.decode("utf-8", errors="replace")[:300]
            text = f"GitHub API {method} {path} 失败：HTTP {status} {message}".strip()
            if status == 409 or (
                status == 422 and "/git/refs" in path and method in {"PATCH", "POST"}
            ):
                raise GitHubConflict(text, status=status)
            raise GitHubError(text, status=status)
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise GitHubError(f"GitHub 返回非 JSON 响应：{method} {path}", status=status) from exc

    def request_optional(self, method: str, path: str, *, body: Any | None = None, accept: str | None = None) -> Any | None:
        try:
            return self.request_raw(method, path, body=body, accept=accept)
        except GitHubNotFound:
            return None

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        result = self.request_raw("POST", "/graphql", body={"query": query, "variables": dict(variables or {})})
        if not isinstance(result, dict) or "errors" in result:
            errors = result.get("errors") if isinstance(result, dict) else result
            raise GitHubError(f"GitHub GraphQL 错误：{str(errors)[:400]}")
        data = result.get("data")
        if not isinstance(data, dict):
            raise GitHubError("GitHub GraphQL 响应缺少 data")
        return data

    # ------------------------------------------------------------------ users / stars
    def get_user(self, login: str) -> dict[str, Any]:
        return self.request_raw("GET", f"/users/{urllib.parse.quote(login, safe='')}")

    def list_stargazers(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        seen: set[int] = set()
        page = 1
        while True:
            if page > 2000:  # pragma: no cover - defensive guard
                raise GitHubError("Stargazers 分页超过安全上限")
            batch = self.request_raw(
                "GET",
                f"/repos/{self.repository}/stargazers?per_page=100&page={page}",
                accept="application/vnd.github.star+json",
            )
            if not isinstance(batch, list):
                raise GitHubError("Stargazers 响应格式异常")
            for item in batch:
                user = item.get("user") if isinstance(item, dict) else None
                if not isinstance(user, dict) or "id" not in user or "login" not in user:
                    continue
                if int(user["id"]) in seen:
                    continue
                seen.add(int(user["id"]))
                results.append(
                    {
                        "id": int(user["id"]),
                        "login": str(user["login"]),
                        "starred_at": item.get("starred_at"),
                    }
                )
            if len(batch) < 100:
                break
            page += 1
        return results

    def get_star(self, login: str) -> dict[str, Any] | None:
        needle = login.casefold()
        for item in self.list_stargazers():
            if item["login"].casefold() == needle:
                return item
        return None

    # ------------------------------------------------------------------ issues
    def get_issue(self, issue_number: int) -> dict[str, Any]:
        return self.request_raw("GET", f"/repos/{self.repository}/issues/{issue_number}")

    def list_issue_comments(self, issue_number: int) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            batch = self.request_raw(
                "GET", f"/repos/{self.repository}/issues/{issue_number}/comments?per_page=100&page={page}"
            )
            if not isinstance(batch, list):
                raise GitHubError("Issue 评论响应格式异常")
            results.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return results

    def create_comment(self, issue_number: int, body: str) -> dict[str, Any]:
        return self.request_raw(
            "POST", f"/repos/{self.repository}/issues/{issue_number}/comments", body={"body": body}
        )

    def add_labels(self, issue_number: int, labels: list[str]) -> Any:
        if not labels:
            return []
        return self.request_raw(
            "POST", f"/repos/{self.repository}/issues/{issue_number}/labels", body={"labels": labels}
        )

    def remove_label(self, issue_number: int, label: str) -> None:
        self.request_optional(
            "DELETE",
            f"/repos/{self.repository}/issues/{issue_number}/labels/{urllib.parse.quote(label, safe='')}",
        )

    def set_issue_state(self, issue_number: int, state: str, state_reason: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"state": state}
        if state_reason is not None:
            body["state_reason"] = state_reason
        return self.request_raw("PATCH", f"/repos/{self.repository}/issues/{issue_number}", body=body)

    def list_labels(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            batch = self.request_raw("GET", f"/repos/{self.repository}/labels?per_page=100&page={page}")
            if not isinstance(batch, list):
                raise GitHubError("Labels 响应格式异常")
            results.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return results

    def ensure_labels(self, styles: Mapping[str, str]) -> list[str]:
        """确保标签存在；styles 为 name -> 6 位十六进制颜色。返回新建的标签名。"""
        existing = {str(item.get("name", "")).casefold() for item in self.list_labels()}
        created: list[str] = []
        for name, color in styles.items():
            if name.casefold() in existing:
                continue
            try:
                self.request_raw(
                    "POST",
                    f"/repos/{self.repository}/labels",
                    body={"name": name, "color": color.lstrip("#")},
                )
                created.append(name)
            except GitHubError as exc:
                if exc.status != 422:  # 422 通常是并发创建同名标签，可忽略
                    raise
        return created

    # ------------------------------------------------------------------ git data
    def get_ref(self, ref: str) -> dict[str, Any] | None:
        return self.request_optional("GET", f"/repos/{self.repository}/git/ref/{ref}")

    def get_commit(self, sha: str) -> dict[str, Any]:
        return self.request_raw("GET", f"/repos/{self.repository}/git/commits/{sha}")

    def create_blob(self, content: bytes) -> str:
        result = self.request_raw(
            "POST",
            f"/repos/{self.repository}/git/blobs",
            body={"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"},
        )
        return str(result["sha"])

    def create_tree(self, entries: list[dict[str, Any]], *, base_tree: str | None = None) -> str:
        body: dict[str, Any] = {"tree": entries}
        if base_tree:
            body["base_tree"] = base_tree
        result = self.request_raw("POST", f"/repos/{self.repository}/git/trees", body=body)
        return str(result["sha"])

    def create_commit(self, message: str, tree_sha: str, parents: list[str]) -> str:
        body: dict[str, Any] = {"message": message, "tree": tree_sha, "parents": parents}
        result = self.request_raw("POST", f"/repos/{self.repository}/git/commits", body=body)
        return str(result["sha"])

    def create_ref(self, ref: str, sha: str) -> Any:
        return self.request_raw(
            "POST", f"/repos/{self.repository}/git/refs", body={"ref": ref, "sha": sha}
        )

    def update_ref(self, ref: str, sha: str, *, force: bool = False) -> Any:
        return self.request_raw(
            "PATCH",
            f"/repos/{self.repository}/git/refs/{ref}",
            body={"sha": sha, "force": force},
        )

    # ------------------------------------------------------------------ issues contents
    def get_file(self, path: str, *, ref: str) -> tuple[str, str] | None:
        """返回 (utf-8 文本, blob sha)，不存在返回 None。"""
        result = self.request_optional(
            "GET", f"/repos/{self.repository}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}"
        )
        if result is None:
            return None
        if not isinstance(result, dict) or result.get("type") != "file" or result.get("encoding") != "base64":
            raise GitHubError(f"不支持的内容响应：{path}")
        raw = base64.b64decode(result.get("content", ""))
        return raw.decode("utf-8"), str(result.get("sha", ""))


class GitHubNotFound(GitHubError):
    pass


def backoff_seconds(attempt: int, *, base: float = 0.5, cap: float = 8.0) -> float:
    return min(cap, base * (2**attempt))


def sleep_backoff(attempt: int) -> None:  # pragma: no cover - trivial wrapper
    time.sleep(backoff_seconds(attempt))
