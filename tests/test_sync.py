import io
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError, URLError

import main


def user(number, login):
    return {"id": number, "login": login}


class SyncTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        for name, state in [
            ("followers.json", {"owner_id": None, "followers": {}}),
            ("history.json", {"owner_id": None, "reports": {}, "whitelist_ids": {}}),
        ]:
            main.save_json(self.data / name, state)
        self.config = main.load_config(Path("config.yml"))
        self.followers = [user(2, "former")]
        self.following = [user(2, "former"), user(4, "never-followed")]
        self.owner = user(1, "owner")
        self.api = Mock(spec=main.GitHub)
        self.api.pages.side_effect = self.pages
        self.api.request.side_effect = self.request
        self.checkpoint = Mock()
        self.failure = None
        self.refollow = False
        sleep = patch("main.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def pages(self, path):
        return iter({"/user/followers": self.followers, "/user/following": self.following}[path])

    def request(self, method, path, expected=(200,), **kwargs):
        if method == "DELETE":
            login = path.rsplit("/", 1)[1]
            self.assertTrue(any(event['pending'] and event['login'] == login for event in self.events()))
            if login == self.failure:
                raise main.ApiError(method, 404)
            self.following[:] = [item for item in self.following if item["login"] != login]
            return 204, None, {}
        if path == "/user":
            return 200, self.owner, {}
        if path.startswith("/user/following/"):
            return 204, None, {}
        if "/following/" in path:
            return (204 if self.refollow else 404), None, {}
        for item in self.following + self.followers:
            if path == f"/users/{item['login']}":
                return 200, item, {}
        return 404, None, {}

    def run_sync(self, issues=None):
        main.sync(self.data, self.config, self.api, self.checkpoint, issues, "owner/Unfollowr")

    def deletes(self):
        return [call.args[1] for call in self.api.request.call_args_list if call.args[0] == "DELETE"]

    def events(self):
        return [event for report in main.load_state(self.data)[1]["reports"].values()
                for event in report["events"].values()]

    def test_first_run(self):
        self.run_sync()
        self.assertEqual(main.load_state(self.data)[0], {"owner_id": 1, "followers": {"2": "former"}})
        self.assertEqual(self.events(), [])
        self.assertEqual(self.deletes(), [])

    def test_detects_former_follower_only_and_is_idempotent(self):
        self.run_sync()
        self.followers = []
        self.run_sync()
        self.run_sync()
        self.assertEqual(self.deletes(), ["/user/following/former"])
        self.assertEqual(self.events()[0]["action"], "Unfollowed")
        self.assertFalse(self.events()[0]["pending"])

    def test_new_follower_and_renamed_follower(self):
        self.run_sync()
        self.followers = [user(2, "renamed"), user(3, "new")]
        self.run_sync()
        self.assertEqual(main.load_state(self.data)[0]["followers"], {"2": "renamed", "3": "new"})
        self.assertEqual(self.events(), [])
        self.assertEqual(self.deletes(), [])

    def test_renamed_unfollower_uses_current_login(self):
        self.run_sync()
        self.followers = []
        self.following[0] = user(2, "renamed")
        self.run_sync()
        self.assertEqual(self.deletes(), ["/user/following/renamed"])

    def test_whitelisted_account_survives_rename(self):
        self.config["whitelist"] = ["FORMER"]
        self.run_sync()
        self.followers = []
        self.run_sync()
        self.following[0] = user(2, "renamed")
        self.run_sync()
        self.assertEqual(self.events()[0]["action"], "Whitelisted")
        self.assertTrue(self.events()[0]["pending"])
        self.assertEqual(self.deletes(), [])

    def test_unresolved_whitelist_blocks_unfollows(self):
        self.run_sync()
        self.config["whitelist"] = ["unknown"]
        self.followers = []
        self.run_sync()
        self.assertEqual(self.events()[0]["action"], "Whitelist could not be resolved")
        self.assertEqual(self.deletes(), [])

    def test_dry_run_preserves_pending(self):
        self.run_sync()
        self.followers = []
        self.config["dry_run"] = True
        self.run_sync()
        self.run_sync()
        self.assertTrue(self.events()[0]["pending"])
        self.assertEqual(self.events()[0]["action"], "Dry run")
        self.assertEqual(self.deletes(), [])
        self.config["dry_run"] = False
        self.run_sync()
        self.assertEqual(self.deletes(), ["/user/following/former"])

    def test_safety_threshold_blocks_entire_batch(self):
        self.followers.append(user(3, "other"))
        self.following.append(user(3, "other"))
        self.run_sync()
        self.followers = []
        self.config["safety"]["max_unfollows_per_run"] = 1
        self.run_sync()
        self.assertEqual(self.deletes(), [])
        self.assertEqual(len(self.events()), 2)
        self.assertTrue(all(event["action"] == "Safety limit exceeded" for event in self.events()))
        self.config["safety"]["max_unfollows_per_run"] = 2
        self.run_sync()
        self.assertEqual(len(self.deletes()), 2)

    def test_live_recheck_catches_refollow(self):
        self.run_sync()
        self.followers = []
        self.refollow = True
        self.run_sync()
        self.assertEqual(self.events()[0]["action"], "Follows you again")
        self.assertEqual(self.deletes(), [])

    def test_partial_failure_preserves_only_failed_action(self):
        self.followers.append(user(3, "other"))
        self.following.append(user(3, "other"))
        self.run_sync()
        self.followers = []
        self.failure = "other"
        with self.assertRaisesRegex(main.SyncError, "Some unfollow"):
            self.run_sync()
        self.assertEqual([event["pending"] for event in self.events()], [False, True])
        self.failure = None
        self.run_sync()
        self.assertEqual(self.deletes(), ["/user/following/former", "/user/following/other",
                                          "/user/following/other"])

    def test_incomplete_api_results_preserve_snapshot(self):
        self.run_sync()
        self.followers = []
        before = (self.data / "followers.json").read_bytes()

        def incomplete(path):
            if path == "/user/following":
                yield user(2, "former")
                raise main.ApiError("GET", 503)
        self.api.pages.side_effect = incomplete
        with self.assertRaises(main.ApiError):
            self.run_sync()
        self.assertEqual((self.data / "followers.json").read_bytes(), before)
        self.assertEqual(self.deletes(), [])

    def test_corrupted_or_missing_snapshot_and_changed_account(self):
        self.run_sync()
        self.owner = user(10, "different")
        with self.assertRaisesRegex(main.SyncError, "reinitialization"):
            self.run_sync()
        path = self.data / "followers.json"
        path.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(main.SyncError, "Cannot read followers"):
            self.run_sync()
        path.unlink()
        with self.assertRaisesRegex(main.SyncError, "Cannot read followers"):
            self.run_sync()
        self.assertEqual(self.deletes(), [])

    def test_already_not_following_has_report_without_delete(self):
        self.run_sync()
        self.following.clear()
        self.followers.clear()
        issues = Mock(spec=main.GitHub)
        issues.pages.return_value = iter([])
        self.run_sync(issues)
        self.assertEqual(self.deletes(), [])
        body = issues.request.call_args.args[3]["body"]
        self.assertIn("Already not following", body)
        self.assertIn("[@former](https://github.com/former)", body)
        self.run_sync(issues)
        self.assertEqual(issues.request.call_count, 1)

    def test_issue_created_before_timeout_is_reused(self):
        self.run_sync()
        self.followers = []
        issues = Mock(spec=main.GitHub)
        existing = []
        issues.pages.side_effect = lambda path: iter(existing)

        def create_then_timeout(method, path, expected, payload):
            existing.append({"number": 8, "body": payload["body"],
                             "user": {"login": "github-actions[bot]"}})
            raise main.ApiError("POST", 0)

        issues.request.side_effect = create_then_timeout
        with self.assertRaises(main.ApiError):
            self.run_sync(issues)
        self.run_sync(issues)
        self.assertEqual(issues.request.call_count, 1)
        self.assertEqual(len(self.deletes()), 1)

    def test_failed_checkpoint_prevents_unfollow(self):
        self.run_sync()
        self.followers = []
        self.checkpoint.side_effect = main.SyncError("push failed")
        with self.assertRaisesRegex(main.SyncError, "push failed"):
            self.run_sync()
        self.assertEqual(self.deletes(), [])


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.api = main.GitHub("fake-secret")
        self.api.opener = Mock()

    def response(self, data, **headers):
        response = Mock(status=200, headers=headers)
        response.read.return_value = json.dumps(data).encode()
        context = MagicMock()
        self.api.opener.open.return_value = context
        context.__enter__.return_value = response
        return context

    def http_error(self, status, headers=None, body=b""):
        return HTTPError(main.API + "/user", status, "", headers or Message(), io.BytesIO(body))

    def test_pagination_follows_next_link(self):
        first = self.response([user(2, "first")],
                              Link=f'<{main.API}/user/followers?page=2>; rel="next"')
        self.api.opener.open.return_value = Mock()
        second = self.response([user(3, "second")])
        self.api.opener.open.side_effect = [first, second]
        self.assertEqual(main.accounts(self.api, "/user/followers"), {2: "first", 3: "second"})
        self.assertIn("?page=2", self.api.opener.open.call_args.args[0].full_url)

    def test_rejects_pagination_to_other_hosts(self):
        self.response([], Link='<https://example.com/>; rel="next"')
        with self.assertRaisesRegex(main.SyncError, "Unexpected GitHub API URL"):
            list(self.api.pages("/user/followers"))
        self.assertEqual(self.api.opener.open.call_count, 1)

    @patch("main.time.sleep")
    def test_retries_rate_limit_and_network_error(self, sleep):
        response = self.response(user(1, "owner"))
        headers = Message()
        headers["Retry-After"] = "5"
        self.api.opener.open.side_effect = [self.http_error(429, headers), URLError("offline"), response]
        self.assertEqual(self.api.request("GET", "/user")[1], user(1, "owner"))
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 2])

    @patch("main.time.sleep")
    def test_invalid_credentials_and_long_rate_limit_fail_safely(self, sleep):
        self.api.opener.open.side_effect = self.http_error(401)
        with self.assertRaisesRegex(main.ApiError, "HTTP 401"):
            self.api.request("GET", "/user")
        headers = Message()
        headers["Retry-After"] = "120"
        self.api.opener.open.side_effect = self.http_error(429, headers)
        with self.assertRaisesRegex(main.ApiError, "rate limited"):
            self.api.request("GET", "/user")
        self.assertEqual(self.api.opener.open.call_count, 2)
        sleep.assert_not_called()

    @patch("main.time.sleep")
    def test_network_retries_are_bounded(self, sleep):
        self.api.opener.open.side_effect = URLError("offline")
        with self.assertRaisesRegex(main.ApiError, "network error"):
            self.api.request("GET", "/user")
        self.assertEqual(self.api.opener.open.call_count, 3)
        self.assertEqual(sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
