"""A fake MYNT for the Zebu tests. Nothing here talks to a real broker."""

import json
from urllib.parse import parse_qs, urlsplit

import httpx

CLIENT_ID = "TESTAPP_U"
SECRET = "synthetic-secret"
REDIRECT = "https://papertrade.test/api/broker/zebu/callback"


class FakeMynt:
    """Answers the documented endpoints. Override entries in `replies` to misbehave."""

    def __init__(self):
        self.calls: list[tuple[str, dict, httpx.Request]] = []
        self.uid = "FAKE0001"
        self.issued = 0
        self.expires_in = "3600"
        self.rotate = False
        self.replies: dict = {}

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    def count(self, route: str) -> int:
        return sum(1 for r, _, _ in self.calls if r == route)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "go.mynt.in"
        route = request.url.path.rsplit("/", 1)[1]
        text = request.content.decode()
        assert text.startswith("jData=")
        body = json.loads(text[len("jData="):])
        self.calls.append((route, body, request))
        reply = self.replies.get(route)
        if callable(reply):
            reply = reply(body, request)
            if hasattr(reply, "__await__"):
                reply = await reply
        if reply is None:
            reply = getattr(self, f"_{route.lower()}")(body)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    def _genacstok(self, body):
        self.issued += 1
        return {
            "stat": "Ok",
            "access_token": f"access-{self.issued}",
            "refresh_token": f"refresh-{self.issued}",
            "expires_in": self.expires_in,
            "uid": self.uid,
            "actid": self.uid,
        }

    def _refreshtoken(self, body):
        self.issued += 1
        reply = {"stat": "Ok", "access_token": f"access-{self.issued}", "expires_in": self.expires_in}
        if self.rotate:
            reply["refresh_token"] = f"refresh-{self.issued}"
        return reply

    def _clientdetails(self, body):
        return {"stat": "Ok", "actid": self.uid, "cliname": "Synthetic Person"}

    def _logout(self, body):
        return {"stat": "Ok"}

    def _getquotes(self, body):
        return {"stat": "Ok", "lp": "100.5", "c": "100", "tsym": "ACC-EQ"}


def state_of(redirect_url: str) -> str:
    return parse_qs(urlsplit(redirect_url).query)["state"][0]
