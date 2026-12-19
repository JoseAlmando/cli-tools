import contextlib
import io
import json
import unittest
from unittest import mock

from cli_tools.core import http
from cli_tools.core.errors import HttpError, ToolError
from cli_tools.tools.gitea import cli as gitea
from cli_tools.tools.github import auth as github
from cli_tools.tools.taiga import cli as taiga
from tests.helpers import TempConf

SECRET = "SECRETTOKEN"
# What a server, or a proxy in front of it, could answer to a login or a renewal
ANSWERS = (
    (200, f"access_token={SECRET}&scope=repo", {}),
    (200, json.dumps(SECRET), {}),
    (200, json.dumps([SECRET]), {}),
    HttpError(500, f"access_token={SECRET}"),
    HttpError(500, json.dumps({"access_token": SECRET})),
    HttpError(500, json.dumps({"message": {"token": SECRET}, "session": [SECRET]})),
    HttpError(302, "", {"Location": f"https://x.example.com/#{SECRET}"}),
)


class TokenAnswerTests(TempConf):
    def failures(self, ask):
        for answer in ANSWERS:
            fake = mock.Mock(side_effect=[answer])
            err = io.StringIO()
            with self.subTest(answer=str(answer)), mock.patch.object(http, "send", fake), \
                    contextlib.redirect_stderr(err), self.assertRaises(ToolError) as caught:
                ask()
            e = caught.exception
            shown = f"{e} {getattr(e, 'body', '')} {getattr(e, 'headers', '')} {err.getvalue()}"
            self.assertNotIn(SECRET, shown)
            self.assertEqual(fake.call_count, 1)

    def test_a_login_never_shows_the_token_of_a_wrong_answer(self):
        def login():
            with mock.patch("sys.stdin", io.StringIO("pw\n")):
                taiga.main(["login", "--url", "https://taiga.example.com", "--user", "ana", "--password-stdin"])

        self.failures(login)

    def test_a_renewal_never_shows_the_token_of_a_wrong_answer(self):
        t = taiga.Taiga("https://taiga.example.com")
        t.save_credentials({"auth_token": "old", "refresh": "r1"})
        self.failures(lambda: t.refresh(t.load_credentials()))
        g = gitea.Gitea("https://gitea.example.com")
        g.save_credentials({"access_token": "old", "refresh_token": "r1", "expires_in": 3600})
        self.failures(lambda: g.refresh(g.load_credentials()))
        self.failures(lambda: github.refresh_tokens("cid", "r1", None))

    def test_the_reason_of_a_refused_login_is_still_shown(self):
        for body, shown in (({"detail": "No active account"}, "No active account"),
                            ({"username": ["No such user"], "token": [SECRET]}, '{"username": ["No such user"]}')):
            def ask(body=body):
                raise HttpError(400, json.dumps(body))

            with self.subTest(body), self.assertRaises(HttpError) as caught:
                http.token_json(ask, "Logging in")
            self.assertEqual(str(caught.exception), f"HTTP 400: {shown}")


if __name__ == "__main__":
    unittest.main()
