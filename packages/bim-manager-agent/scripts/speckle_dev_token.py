"""Make an account and an access token on a development Speckle server.

The server in docker-compose.speckle.yml has no web pages to sign up on, so this
does what they would do, through the same calls. It prints the token, ready for
MEPJ_SPECKLE_TOKEN. On a hosted server, create the token in your profile there.
"""
from __future__ import annotations

import argparse
import uuid
from urllib.parse import parse_qs, urlsplit

import httpx

from app.store.speckle import SCOPES

# Speckle's own web client, registered on every server under this public name.
WEB_CLIENT = "spklwebapp"


def make_token(host: str, scopes: tuple[str, ...] = SCOPES) -> str:
    challenge = uuid.uuid4().hex
    with httpx.Client(base_url=host, timeout=30) as http:
        registered = http.post(
            "/auth/local/register",
            params={"challenge": challenge},
            json={"email": f"{challenge}@example.invalid", "password": uuid.uuid4().hex, "name": "mep-judge"},
        )
        if registered.status_code != 302:
            raise RuntimeError(f"{host} did not register an account: {registered.status_code} {registered.text}")
        code = parse_qs(urlsplit(registered.headers["location"]).query)["access_code"][0]
        session = http.post(
            "/auth/token",
            json={"accessCode": code, "appId": WEB_CLIENT, "appSecret": WEB_CLIENT, "challenge": challenge},
        ).raise_for_status().json()["token"]
        created = http.post(
            "/graphql",
            headers={"Authorization": f"Bearer {session}"},
            json={
                "query": "mutation($token: ApiTokenCreateInput!) { apiTokenCreate(token: $token) }",
                "variables": {"token": {"name": "mep-judge", "scopes": list(scopes)}},
            },
        ).raise_for_status().json()
    return created["data"]["apiTokenCreate"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="http://127.0.0.1:3000")
    print(make_token(parser.parse_args().host))
