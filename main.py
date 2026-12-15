"""Synchronize the authenticated GitHub user's follow relationships."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import yaml


API = "https://api.github.com"
LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}(?:\[bot\])?")
TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00")
OUTCOMES = {"Unfollowed", "Already not following", "Follows you again"}
PENDING = {"Pending", "Whitelisted", "Dry run", "Automatic unfollow disabled",
           "Safety limit exceeded", "Whitelist could not be resolved"}


class SyncError(Exception):
    pass


class ApiError(SyncError):
    def __init__(self, method, status, limited=False):
        self.status = status
        self.stop = limited or status in {0, 401, 403, 422, 429} or status >= 500
        reason = "rate limited" if limited else f"HTTP {status}" if status else "network error or timeout"
        super().__init__(f"GitHub {method} failed ({reason})")


def require(condition, message):
    if not condition:
        raise SyncError(message)


def api_url(url):
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.netloc == "api.github.com",
            "Unexpected GitHub API URL")
    return url


class SafeRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        api_url(newurl)
        if req.get_method() != "GET":
            raise SyncError("Unexpected redirect on a GitHub write")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class GitHub:
    def __init__(self, token):
        require(bool(token), "Required GitHub token is missing")
        self.token = token
        self.opener = build_opener(SafeRedirects())

    def request(self, method, path, expected=(200,), payload=None, before_retry=None):
        url = api_url(API + path if path.startswith("/") else path)
        for attempt in range(3):
            request = Request(url, method=method, headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2026-03-10",
                "User-Agent": "Unfollowr",
            })
            if payload is not None:
                request.add_header("Content-Type", "application/json")
                request.data = json.dumps(payload).encode()
            try:
                with self.opener.open(request, timeout=15) as response:
                    if response.status not in expected:
                        raise ApiError(method, response.status)
                    raw = response.read()
                    try:
                        return response.status, json.loads(raw) if raw else None, response.headers
                    except (ValueError, UnicodeError):
                        raise SyncError("Invalid JSON from GitHub") from None
            except HTTPError as exc:
                status = exc.code
                headers = exc.headers
                if status in expected:
                    exc.close()
                    return status, None, headers
                remaining = headers.get("X-RateLimit-Remaining")
                retry_after = headers.get("Retry-After")
                limited = status == 429 or (status == 403 and (
                    remaining == "0" or retry_after is not None
                    or b"rate limit" in exc.read(4096).lower()
                ))
                exc.close()
                delay = 2 ** attempt
                if limited:
                    try:
                        if retry_after is not None:
                            delay = max(delay, int(retry_after))
                        if remaining == "0":
                            delay = max(delay, int(headers["X-RateLimit-Reset"]) - time.time() + 1)
                        elif retry_after is None:
                            delay = 60 * delay
                    except (ValueError, TypeError, KeyError):
                        delay = 120
                transient = limited or status in {500, 502, 503, 504}
            except (URLError, OSError, HTTPException):
                status, limited, transient, delay = 0, False, True, 2 ** attempt
            # An issue POST may have succeeded even if the response was lost.
            if method == "POST" or not transient or attempt == 2 or delay > 65:
                raise ApiError(method, status, limited)
            time.sleep(delay)
            if before_retry is not None:
                before_retry()

    def pages(self, path):
        next_url = API + path + ("&" if "?" in path else "?") + "per_page=100"
        visited = set()
        while next_url:
            require(next_url not in visited, "GitHub pagination loop")
            visited.add(next_url)
            _, items, headers = self.request("GET", next_url)
            require(isinstance(items, list), "Invalid GitHub list response")
            yield from items
            links = headers.get("Link", "")
            next_links = re.findall(r'<([^>]+)>\s*;\s*rel="next"', links)
            require(len(next_links) == links.count('rel="next"') <= 1,
                    "Invalid GitHub pagination link")
            next_url = api_url(next_links[0]) if next_links else None


def valid_id(value):
    return type(value) is int and value > 0


def valid_login(value):
    return isinstance(value, str) and LOGIN.fullmatch(value) is not None


def account(item):
    require(isinstance(item, dict) and valid_id(item.get("id")) and valid_login(item.get("login")),
            "Invalid GitHub account data")
    return item["id"], item["login"]


def accounts(api, path):
    result = {}
    for item in api.pages(path):
        user_id, login = account(item)
        require(user_id not in result, "GitHub list changed during pagination. Retry the run.")
        result[user_id] = login
    return result


def unique_mapping(pairs):
    result = {}
    for key, value in pairs:
        require(isinstance(key, str) and key not in result, "Invalid or duplicate key in configuration or state")
        result[key] = value
    return result


class ConfigLoader(yaml.SafeLoader):
    pass


ConfigLoader.add_constructor("tag:yaml.org,2002:map",
                             lambda loader, node: unique_mapping(loader.construct_pairs(node)))


def load_config(path):
    try:
        config = yaml.load(path.read_text(encoding="utf-8"), Loader=ConfigLoader)
    except (OSError, UnicodeError, yaml.YAMLError):
        raise SyncError("Cannot read config.yml") from None
    require(isinstance(config, dict) and set(config) ==
            {"auto_unfollow", "dry_run", "notifications", "whitelist", "safety"},
            "Invalid config.yml keys")
    notifications, safety = config["notifications"], config["safety"]
    require(type(config["auto_unfollow"]) is bool and type(config["dry_run"]) is bool
            and isinstance(notifications, dict) and set(notifications) == {"github_issue"}
            and type(notifications["github_issue"]) is bool
            and isinstance(config["whitelist"], list) and all(map(valid_login, config["whitelist"]))
            and isinstance(safety, dict) and set(safety) == {"max_unfollows_per_run"}
            and type(safety["max_unfollows_per_run"]) is int and safety["max_unfollows_per_run"] >= 0,
            "Invalid config.yml values")
    return config


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_mapping)
    except (OSError, ValueError, UnicodeError):
        raise SyncError(f"Cannot read {path.name}. Restore the state files from Git.") from None


def save_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(path)


def load_state(directory):
    snapshot = load_json(directory / "followers.json")
    history = load_json(directory / "history.json")
    require(isinstance(snapshot, dict) and set(snapshot) == {"owner_id", "followers"}
            and isinstance(history, dict) and set(history) == {"owner_id", "whitelist_ids", "reports"},
            "Invalid Unfollowr state structure")
    owner = snapshot["owner_id"]
    require((owner is None or valid_id(owner)) and type(history["owner_id"]) is type(owner)
            and history["owner_id"] == owner, "State files have inconsistent account IDs")
    followers, whitelist, reports = snapshot["followers"], history["whitelist_ids"], history["reports"]
    require(isinstance(followers, dict) and isinstance(whitelist, dict) and isinstance(reports, dict)
            and (owner is not None or not (followers or whitelist or reports)),
            "Invalid Unfollowr state. Restore both files together.")
    require(all(re.fullmatch(r"[1-9][0-9]{0,19}", key) and valid_login(login)
                for key, login in followers.items()), "Invalid follower snapshot")
    require(all(valid_login(name) and isinstance(ids, list) and all(map(valid_id, ids))
                for name, ids in whitelist.items()), "Invalid stored whitelist")
    pending_ids = set()
    for stamp, report in reports.items():
        require(TIMESTAMP.fullmatch(stamp) and isinstance(report, dict)
                and set(report) == {"events", "published"}
                and (report["published"] is None or isinstance(report["published"], str)
                     and re.fullmatch(r"[0-9a-f]{64}", report["published"]))
                and isinstance(report["events"], dict) and bool(report["events"]), "Invalid report history")
        for key, event in report["events"].items():
            require(re.fullmatch(r"[1-9][0-9]{0,19}", key) and isinstance(event, dict)
                    and set(event) == {"login", "action", "pending"} and valid_login(event["login"])
                    and type(event["pending"]) is bool and isinstance(event["action"], str)
                    and (event["action"] in PENDING or event["action"].startswith("GitHub ")
                         or event["action"] in {"Account changed during verification", "Follows you again"}
                         if event["pending"] else event["action"] in OUTCOMES),
                    "Invalid unfollow history")
            if event["pending"]:
                require(key not in pending_ids, "Duplicate pending unfollow event")
                pending_ids.add(key)
    return snapshot, history


def whitelist_ids(api, names, known):
    protected = set()
    unresolved = []
    for name in sorted({name.lower() for name in names}):
        status, result, _ = api.request("GET", f"/users/{name}", (200, 404))
        ids = set(known.get(name, []))
        if status == 200:
            ids.add(account(result)[0])
        if ids:
            known[name] = sorted(ids)
            protected.update(ids)
        else:
            unresolved.append(name)
    return protected, unresolved


class RelationshipChanged(SyncError):
    pass


def unfollow(api, owner, user_id, login):
    def verify():
        verified_id, verified_login = account(api.request("GET", f"/users/{login}")[1])
        if verified_id != user_id or verified_login.lower() != login.lower():
            raise RelationshipChanged("Account changed during verification")
        status, _, _ = api.request("GET", f"/users/{login}/following/{owner}", (204, 404))
        if status == 204:
            raise RelationshipChanged("Follows you again")
        status, _, _ = api.request("GET", f"/user/following/{login}", (204, 404))
        if status == 404:
            raise RelationshipChanged("Already not following")

    verify()
    api.request("DELETE", f"/user/following/{login}", (204,), before_retry=verify)
    time.sleep(1)  # Space out mutating requests per GitHub's API guidance.


def report_body(stamp, report):
    events = report["events"].values()
    removed = sum(event["action"] == "Unfollowed" for event in events)
    body = (f"<!-- Unfollowr:{stamp} -->\n\n"
            f"Execution timestamp (UTC) {stamp}\n\n"
            f"Followers lost: {len(events)}\n\n"
            f"Automatically unfollowed: {removed}\n\n"
            f"Skipped: {len(events) - removed}\n\n"
            "| User | Action |\n| --- | --- |\n")
    rows = []
    size = len(body)
    for event in events:
        login = event["login"]
        action = event["action"].replace("|", "/").replace("\n", " ").replace("\r", " ")
        row = f"| [@{login}](https://github.com/{login}) | {action} |\n"
        if size + len(row) > 55000:
            rows.append("\nSee [unfollow history](../blob/HEAD/data/history.json) for all entries.\n")
            break
        rows.append(row)
        size += len(row)
    return body + "".join(rows)


def publish_reports(api, repository, reports):
    changed = {}
    for stamp, report in reports.items():
        body = report_body(stamp, report)
        digest = hashlib.sha256(body.encode()).hexdigest()
        if report["published"] != digest:
            changed[stamp] = (body, digest)
    if not changed:
        return
    path = f"/repos/{repository}/issues"
    existing = {}
    for issue in api.pages(path + "?state=all"):
        require(isinstance(issue, dict), "Invalid GitHub issue response")
        body = issue.get("body")
        if ("pull_request" not in issue and (issue.get("user") or {}).get("login") == "github-actions[bot]"
                and isinstance(body, str) and body.startswith("<!-- Unfollowr:")):
            existing[body.splitlines()[0]] = issue
    for stamp, (body, digest) in changed.items():
        issue = existing.get(body.splitlines()[0])
        payload = {"title": f"Unfollowr Report \u2014 {stamp[:10]}", "body": body}
        if issue is None:
            api.request("POST", path, (201,), payload)
            time.sleep(1)
        elif issue["body"] != body:
            require(valid_id(issue.get("number")), "Invalid GitHub issue number")
            api.request("PATCH", f"{path}/{issue['number']}", (200,), payload)
            time.sleep(1)
        reports[stamp]["published"] = digest


def sync(directory, config, api, checkpoint, issue_api=None, repository=None):
    snapshot, history = load_state(directory)
    owner_id, owner = account(api.request("GET", "/user")[1])
    require(snapshot["owner_id"] in (None, owner_id),
            "Authenticated account changed. Explicit reinitialization is required.")
    followers = accounts(api, "/user/followers")
    current = {str(user_id): login for user_id, login in followers.items()}

    def persist():
        save_json(directory / "history.json", history)
        save_json(directory / "followers.json", snapshot)
        checkpoint()

    if snapshot["owner_id"] is None:
        snapshot.update(owner_id=owner_id, followers=current)
        history["owner_id"] = owner_id
        whitelist_ids(api, config["whitelist"], history["whitelist_ids"])
        persist()
        print(f"Initialized Unfollowr for {owner} with {len(followers)} followers.")
        return

    following = accounts(api, "/user/following")
    reports = history["reports"]
    pending = {key: event for report in reports.values() for key, event in report["events"].items()
               if event["pending"]}
    lost = snapshot["followers"].keys() - current.keys() - pending.keys()
    if lost:
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        events = {key: {"login": snapshot["followers"][key], "action": "Pending", "pending": True}
                  for key in sorted(lost)}
        reports[stamp] = {"events": events, "published": None}
        pending.update(events)
    snapshot["followers"] = current

    protected, unresolved = whitelist_ids(api, config["whitelist"], history["whitelist_ids"])
    named = {name.lower() for name in config["whitelist"]}
    candidates = {}
    dry_run = config["dry_run"]
    for key, event in pending.items():
        user_id = int(key)
        login = following.get(user_id, event["login"])
        if user_id in protected or login.lower() in named or event["login"].lower() in named:
            action = "Whitelisted"
        elif key in current:
            action = "Follows you again"
        elif user_id not in following:
            action = "Already not following"
        else:
            candidates[user_id] = event
            continue
        event["login"], event["action"] = login, action
        event["pending"] = dry_run or action == "Whitelisted"

    blocked = None
    if unresolved:
        blocked = "Whitelist could not be resolved"
    elif len(candidates) > config["safety"]["max_unfollows_per_run"]:
        blocked = "Safety limit exceeded"
    elif not config["auto_unfollow"]:
        blocked = "Automatic unfollow disabled"
    elif dry_run:
        blocked = "Dry run"
    for user_id, event in candidates.items():
        event.update(login=following[user_id], action=blocked or "Pending")
    if blocked and candidates:
        print(f"{blocked}. {len(candidates)} proposed unfollows remain pending.")
    for event in candidates.values():
        if dry_run:
            print(f"{event['action']}: @{event['login']}")

    # The runner must durably record discoveries before making any external changes.
    persist()
    failures = False
    if not blocked:
        for user_id, event in candidates.items():
            try:
                unfollow(api, owner, user_id, event["login"])
            except RelationshipChanged as exc:
                event.update(action=str(exc), pending=str(exc) not in OUTCOMES)
            except SyncError as exc:
                event["action"] = str(exc)
                failures = True
                if not isinstance(exc, ApiError) or exc.stop:
                    break
            else:
                event.update(action="Unfollowed", pending=False)
    persist()
    if issue_api is not None:
        publish_reports(issue_api, repository, reports)
        persist()
    print(f"Followers lost: {len(lost)}. Pending events: "
          f"{sum(event['pending'] for event in pending.values())}.")
    require(not failures, "Some unfollow operations failed. See history.json or the report.")


def git_checkpoint():
    subprocess.run(["git", "add", "--", "data/followers.json", "data/history.json"], check=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet", "--",
                           "data/followers.json", "data/history.json"], check=False)
    if diff.returncode == 1:
        subprocess.run(["git", "commit", "-m", "Update Unfollowr state", "--",
                        "data/followers.json", "data/history.json"], check=True)
        subprocess.run(["git", "push", "origin", "HEAD"], check=True)
    elif diff.returncode != 0:
        raise SyncError("Failed to check state changes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit-state", action="store_true", help="Commit and push state checkpoints")
    args = parser.parse_args()
    try:
        config = load_config(Path("config.yml"))
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        issue_api = None
        if config["notifications"]["github_issue"]:
            require(re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository),
                    "Set GITHUB_REPOSITORY to the report repository")
            issue_api = GitHub(os.environ.get("GITHUB_TOKEN"))
        sync(Path("data"), config, GitHub(os.environ.get("GH_TOKEN")),
             git_checkpoint if args.commit_state else lambda: None, issue_api, repository)
    except (SyncError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc) if isinstance(exc, SyncError) else "Failed to persist Unfollowr state.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
