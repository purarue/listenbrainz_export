import json
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import requests
from click.testing import CliRunner

from listenbrainz_export.__main__ import main
from listenbrainz_export.archive import API, request_archive
from listenbrainz_export.parse import Listen

DONE = {"export_id": 7, "status": "completed", "available_until": "2099-01-01T00:00:00+00:00"}
WAITING = {"export_id": 7, "status": "waiting"}


def reply(data, status=200):
    response = requests.Response()
    response.status_code = status
    response.raw = BytesIO(json.dumps(data).encode())
    return response


def download(empty=False):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("user.json", '{"username":"listener"}')
        archive.writestr("feedback.jsonl", '{"score":1}\n')
        if not empty:
            archive.writestr("listens/2025/9.jsonl", '{"listened_at":1756684800}\n')
            archive.writestr(
                "listens/2025/10.jsonl",
                '{"listened_at":1759276800}\n'
                '{"listened_at":1759276801.5,"inserted_at":1759276810}\n',
            )
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/zip"
    data.seek(0)
    response.raw = data
    return response


class TestArchive(TestCase):
    def setUp(self):
        send = patch("requests.adapters.HTTPAdapter.send")
        sleep = patch("listenbrainz_export.archive.time.sleep")
        self.send = send.start()
        self.sleep = sleep.start()
        self.addCleanup(send.stop)
        self.addCleanup(sleep.stop)

    def test_full_history(self):
        self.send.side_effect = [
            reply([]), reply(WAITING), reply({**WAITING, "status": "in_progress"}),
            reply(DONE), download(),
        ]
        result = CliRunner().invoke(main, ["archive"], env={"LB_TOKEN": "test-token"})
        self.assertEqual(result.exit_code, 0, result.output)
        rows = json.loads(result.output)
        self.assertEqual([r["listened_at"] for r in rows], [1759276801.5, 1759276800, 1756684800])
        listen = Listen.from_blob(rows[0])
        self.assertEqual(listen.username, "listener")
        self.assertEqual(listen.listened_at.timestamp(), 1759276801.5)
        self.assertEqual(listen.inserted_at.timestamp(), 1759276810)
        calls = [call.args[0] for call in self.send.call_args_list]
        self.assertEqual([(c.method, c.url) for c in calls], [
            ("GET", API + "list"), ("POST", API), ("GET", API + "7"),
            ("GET", API + "7"), ("GET", API + "7/download"),
        ])
        self.assertIsNone(calls[1].body)
        self.assertTrue(self.send.call_args.kwargs["stream"])
        self.assertTrue(all(c.headers["Authorization"] == "Token test-token" for c in calls))
        self.assertGreaterEqual(self.sleep.call_args_list[0].args[0], 30)
        self.assertGreaterEqual(self.sleep.call_args_list[1].args[0], 60)

    def test_reuse_and_empty_history(self):
        self.send.side_effect = [reply([DONE]), download(empty=True)]
        result = CliRunner().invoke(main, ["archive"], env={"LB_TOKEN": "test-token"})
        self.assertEqual(result.output, "[]\n")
        self.sleep.assert_not_called()

    def test_resume_matching_range_even_when_fresh(self):
        self.send.side_effect = [reply([{**WAITING, "start_time": 0}]), reply(DONE), download()]
        self.assertEqual(len(list(request_archive("token", start_time=0, fresh=True))), 3)
        self.assertEqual(self.send.call_args_list[1].args[0].method, "GET")

    def test_expired_and_different_ranges(self):
        expired = {**DONE, "end_time": 99, "available_until": "2000-01-01T00:00:00Z"}
        self.send.side_effect = [reply([expired, DONE]), reply(WAITING), reply(DONE), download(True)]
        self.assertEqual(list(request_archive("token", end_time=99)), [])
        self.assertEqual(json.loads(self.send.call_args_list[1].args[0].body), {"end_time": 99})

    def test_conflicting_pending_job(self):
        self.send.side_effect = [reply([WAITING])]
        with self.assertRaisesRegex(ValueError, "another time range"):
            list(request_archive("token", start_time=1))

    def test_fresh_does_not_retry_a_timed_out_post(self):
        self.send.side_effect = [reply([DONE]), requests.Timeout()]
        with self.assertRaises(requests.Timeout):
            list(request_archive("token", fresh=True))
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.send.call_args.args[0].method, "POST")

    def test_wrong_download_type(self):
        self.send.side_effect = [reply([DONE]), reply({"error": "unavailable"})]
        with self.assertRaisesRegex(ValueError, "ZIP"):
            list(request_archive("token"))

    def test_public_command_still_uses_username(self):
        self.send.side_effect = [reply({"payload": {"listens": []}})]
        result = CliRunner().invoke(main, ["export", "public"], env={"LB_TOKEN": "test-token"})
        self.assertEqual(result.output, "[]\n")
        request = self.send.call_args.args[0]
        self.assertIn("/1/user/public/listens", request.url)
        self.assertNotIn("Authorization", request.headers)

    def test_failed_job(self):
        self.send.side_effect = [reply([WAITING]), reply({**WAITING, "status": "failed"})]
        with self.assertRaisesRegex(ValueError, "failed"):
            list(request_archive("token"))

    def test_rate_limit_then_missing_archive(self):
        limited = reply({}, 429)
        limited.headers["X-RateLimit-Reset-In"] = "42"
        self.send.side_effect = [limited, reply([DONE]), reply({}, 404)]
        with self.assertRaises(requests.HTTPError):
            list(request_archive("token"))
        self.sleep.assert_called_once_with(42)
        self.assertEqual(self.send.call_count, 3)

    def test_invalid_input(self):
        result = CliRunner().invoke(main, ["archive"], env={"LB_TOKEN": ""})
        self.assertNotEqual(result.exit_code, 0)
        with self.assertRaises(ValueError):
            list(request_archive("token", start_time=2, end_time=1))
        self.send.assert_not_called()
