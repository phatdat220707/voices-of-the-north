"""Local verification for direct Google OIDC + invite allowlist.

Run: python -X utf8 tools/verify/oidc_auth.py

The test replaces Google's token endpoint and ID-token verifier with deterministic
fakes.  It exercises the real FastAPI routes, signed state cookie, PKCE/nonce
checks, allowlist, subject ownership, cookie privacy and staging configuration
gates.  No Google, Supabase, Render or other hosted service is contacted.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tempfile
import time
import wave
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]

CHECKS = 0
CLAIMS: dict = {}


def check(label: str, condition: bool, detail=None) -> None:
    global CHECKS
    if not condition:
        raise AssertionError(f"{label}: {detail}")
    CHECKS += 1
    print(f"PASS {label}", flush=True)


def configure() -> None:
    tmp = tempfile.TemporaryDirectory(prefix="vtn-oidc-")
    root = Path(tmp.name)
    stories = root / "stories.json"
    stories.write_text(json.dumps({"stories": [{
        "id": "SYNTH-OIDC-PUBLIC", "title": "Synthetic example",
        "authorized": True, "scope": "public", "segments": [],
    }]}), encoding="utf-8")
    for name in ("DATABASE_URL", "SUPABASE_DB_URL", "VTN_DATABASE_URL", "GEMINI_API_KEY"):
        os.environ.pop(name, None)
    os.environ.update(
        VTN_ENV="local",
        VTN_ENV_FILE=str(root / "missing.env"),
        VTN_DATABASE_REQUIRED="0",
        VTN_DB_PATH=str(root / "records.db"),
        VTN_LAB_DB=str(root / "lab.db"),
        VTN_RECORDS_DIR=str(root / "audio"),
        VTN_DATA_DIR=str(root),
        VTN_STORY_DATA=str(stories),
        VTN_DEMO_AUTH="0",
        VTN_DEMO_ALLOW_ADMIN="0",
        VTN_ADMIN_EMAILS="reviewer@example.test",
        VTN_RECORDS_TOKEN="",
        VTN_SECRET="oidc-local-test-secret-0123456789abcdef",
        VTN_ALLOWED_ORIGINS="http://localhost:8421",
        VTN_OIDC_ENABLED="1",
        VTN_OIDC_CLIENT_ID="test-client.apps.googleusercontent.com",
        VTN_OIDC_CLIENT_SECRET="test-client-secret",
        VTN_OIDC_REDIRECT_URI="http://localhost:8421/api/auth/oidc/callback",
        VTN_INVITE_EMAILS="member@example.test,renamed@example.test,second@example.test,reviewer@example.test",
        GOOGLE_APPLICATION_CREDENTIALS=str(root / "missing-google.json"),
    )
    return tmp


def fake_exchange(settings, code, verifier):
    check("token exchange receives a PKCE verifier", bool(verifier), verifier)
    check("token exchange receives the authorization code", code == "test-code", code)
    return {"id_token": "fake-id-token"}


def fake_verify(settings, token):
    check("ID token is passed to the verified path", token == "fake-id-token", token)
    return dict(CLAIMS)


def login(client, next_path: str = "/#me"):
    response = client.get(
        "/api/auth/oidc/login", params={"next": next_path}, follow_redirects=False
    )
    check("login redirects to Google", response.status_code == 302, response.status_code)
    location = response.headers.get("location", "")
    parsed = urlsplit(location)
    query = parse_qs(parsed.query)
    check("login uses Google's authorization endpoint",
          parsed.scheme == "https" and parsed.hostname == "accounts.google.com", location)
    check("login requests an authorization code", query.get("response_type") == ["code"])
    check("login requests openid email profile", query.get("scope") == ["openid email profile"])
    check("login includes an S256 PKCE challenge",
          query.get("code_challenge_method") == ["S256"] and len(query.get("code_challenge", [""])[0]) >= 43)
    check("login includes a nonce", bool(query.get("nonce", [""])[0]))
    check("login uses the configured redirect URI",
          query.get("redirect_uri") == ["http://localhost:8421/api/auth/oidc/callback"])
    cookie = client.cookies.get("vtn_oidc_state")
    check("login sets an HttpOnly state cookie", bool(cookie))
    payload = __import__("auth_oidc").verify_payload(
        __import__("server").SECRET, cookie
    )
    expected = hashlib.sha256(payload["verifier"].encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(expected).decode("ascii").rstrip("=")
    check("state cookie verifier matches the PKCE challenge",
          challenge == query.get("code_challenge", [""])[0])
    return query, cookie


def callback(client, query, code: str = "test-code", **params):
    values = {"code": code, "state": query.get("state", [""])[0]}
    values.update(params)
    return client.get("/api/auth/oidc/callback", params=values, follow_redirects=False)


def error_code_from(location):
    fragment = urlsplit(location).fragment
    return parse_qs(fragment.partition("?")[2]).get("oidc_error", [None])[0]


def wave_bytes():
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(bytes(1600))
    return audio.getvalue()


def main() -> None:
    tmp = configure()
    try:
        import auth_oidc
        import server

        check("OIDC is enabled for the local run", server.OIDC.enabled is True)
        check("demo auth is disabled for the local run", server.DEMO_AUTH is False)
        check("admin allowlist is loaded", server.OIDC.admins == frozenset({"reviewer@example.test"}))

        from fastapi.testclient import TestClient

        auth_oidc.exchange_code = fake_exchange
        auth_oidc.verify_id_token = fake_verify

        origin = {"Origin": "http://localhost:8421"}
        member = {"email": "member@example.test", "sub": "google-member"}
        reviewer = {"email": "reviewer@example.test", "sub": "google-reviewer"}
        second = {"email": "second@example.test", "sub": "google-second"}
        stranger = {"email": "stranger@example.test", "sub": "google-stranger"}

        def complete(client, account, *, next_path=auth_oidc.DEFAULT_NEXT, **overrides):
            query, _ = login(client, next_path=next_path)
            CLAIMS.clear()
            CLAIMS.update({
                "iss": "https://accounts.google.com",
                "aud": "test-client.apps.googleusercontent.com",
                "name": "Synthetic tester",
                "email_verified": True,
                "nonce": query["nonce"][0],
                **account,
                **overrides,
            })
            return callback(client, query)

        def get_session(client):
            return client.get("/api/auth/oidc/status").json()["session"]

        with (
            TestClient(server.app, base_url=origin["Origin"]) as owner,
            TestClient(server.app, base_url=origin["Origin"]) as other,
            TestClient(server.app, base_url=origin["Origin"]) as guest,
        ):
            status = guest.get("/api/auth/oidc/status")
            check("guest discovers enabled Google login without a session", status.json() == {
                "enabled": True, "loginUrl": "/api/auth/oidc/login",
                "inviteRequired": True, "session": None,
            })
            check("session metadata is not cached", status.headers["cache-control"] == "no-store")

            response = complete(owner, member)
            check("invited callback redirects to the account route without credentials",
                  response.status_code == 302 and response.headers["location"] == auth_oidc.DEFAULT_NEXT)
            set_cookie = response.headers.get_list("set-cookie")
            check("session is set only as a HttpOnly SameSite cookie",
                  any("vtn_session=" in entry and "HttpOnly" in entry and "SameSite=strict" in entry
                      for entry in set_cookie))
            check("callback clears temporary state cookie", owner.cookies.get(auth_oidc.STATE_COOKIE) is None)
            session = get_session(owner)
            check("the invited participant has the member role and no exposed token",
                  session["role"] == "member" and session["email"] == member["email"] and "token" not in session)
            check("stable owner is separate from display email",
                  session["ownerId"].startswith("google:") and member["email"] not in session["ownerId"])

            payload = {
                "id": "SYNTH-OIDC-AUDIO", "status": "done", "scope": "private",
                "title": "Synthetic private recording", "mime": "audio/wav",
                "audioBase64": base64.b64encode(wave_bytes()).decode("ascii"),
            }
            check("unauthenticated guest cannot save a record",
                  guest.post("/api/records", json=payload).status_code == 403)
            check("unauthenticated guest cannot upload a recording",
                  guest.post("/api/process", files={"file": ("sample.wav", wave_bytes(), "audio/wav")}).status_code == 403)
            check("cookie-authenticated cross-origin mutation is rejected",
                  owner.post("/api/records", headers={"Origin": "https://another.example"}, json=payload).status_code == 403)
            saved = owner.post("/api/records", headers=origin, json=payload)
            check("invited member can create a private record", saved.status_code == 200, saved.text)
            record = saved.json()["record"]
            check("record uses the verified Google owner key", record["owner"] == session["ownerId"])
            audio_url = record["audioUrl"]
            check("the normal audio URL carries no session token", "?" not in audio_url)
            available = owner.get(audio_url)
            check("the owner can play exact audio bytes", available.status_code == 200 and available.content == wave_bytes())
            partial = owner.get(audio_url, headers={"Range": "bytes=0-19"})
            check("the owner can play a byte range", partial.status_code == 206 and partial.content == wave_bytes()[:20])

            complete(other, second)
            allowed_headers = {"Range": "bytes=0-19", "If-None-Match": available.headers["etag"]}
            for client, role in ((other, "second invite"), (guest, "guest")):
                check(f"{role} cannot play the copied audio URL", client.get(audio_url).status_code == 403)
                check(f"{role} cannot read a byte range or cache validator",
                      client.get(audio_url, headers=allowed_headers).status_code == 403)
                check(f"{role} cannot use a legacy query token",
                      client.get(audio_url, params={"token": server.make_token(session["ownerId"], "admin")}).status_code == 403)
            check("guest still reads the synthetic public catalogue", guest.get("/api/stories").status_code == 200)

            complete(owner, {"email": "renamed@example.test", "sub": member["sub"]})
            renamed = get_session(owner)
            check("same invited Google subject keeps its records after an email change",
                  renamed["ownerId"] == session["ownerId"] and owner.get(audio_url).status_code == 200)
            complete(other, {"email": member["email"], "sub": second["sub"]})
            check("another Google subject cannot take ownership through the previous email",
                  get_session(other)["ownerId"] != session["ownerId"] and other.get(audio_url).status_code == 403)
            complete(other, reviewer)
            check("reviewer must be separately allowlisted for admin", get_session(other)["role"] == "admin")

            response = complete(guest, stranger)
            check("uninvited Google identity is denied without creating a session",
                  error_code_from(response.headers["location"]) == "OIDC_NOT_INVITED" and get_session(guest) is None)
            for label, overrides, error in (
                ("false nonce", {"nonce": "wrong"}, "OIDC_NONCE_MISMATCH"),
                ("unverified email", {"email_verified": False}, "OIDC_EMAIL_NOT_VERIFIED"),
                ("missing subject", {"sub": ""}, "OIDC_INVALID_ID_TOKEN"),
            ):
                response = complete(guest, member, **overrides)
                check(f"{label} is rejected", error_code_from(response.headers["location"]) == error)
            query, _ = login(guest)
            response = callback(guest, query, state="wrong-state")
            check("state mismatch is rejected", error_code_from(response.headers["location"]) == "OIDC_BAD_STATE")
            query, _ = login(guest)
            response = callback(guest, query, error="access_denied")
            check("provider error is reported as a stable code",
                  error_code_from(response.headers["location"]) == "OIDC_PROVIDER_ERROR")
            response = complete(guest, member, next_path="//evil.example/phish")
            check("callback cannot redirect to another origin", response.headers["location"] == auth_oidc.DEFAULT_NEXT)
            check("legacy email and demo login fail closed when OIDC is enabled",
                  guest.post("/api/auth/request-code", json=member).status_code == 404
                  and guest.post("/api/auth/verify", json=member).status_code == 404)

            check("cross-origin logout is rejected", owner.post("/api/auth/oidc/logout").status_code == 403)
            check("same-origin logout removes private access",
                  owner.post("/api/auth/oidc/logout", headers=origin).status_code == 204
                  and get_session(owner) is None and owner.get(audio_url).status_code == 403)

        identity = auth_oidc.Identity(member["email"], "Synthetic tester", "member", member["sub"])
        expired_cookie = auth_oidc.make_session(server.OIDC, identity, int(time.time()) - server.OIDC.session_ttl - 1)
        check("expired cookie is denied", auth_oidc.read_session(server.OIDC, expired_cookie) is None)
        new_cookie = auth_oidc.make_session(server.OIDC, identity)
        check("modified cookie is denied", auth_oidc.read_session(server.OIDC, new_cookie + "x") is None)
        check("removed invitations invalidate subsequent use of an existing cookie",
              auth_oidc.read_session(replace(server.OIDC, invites=frozenset()), new_cookie) is None)

        # Unit-level configuration gates (no server import needed).
        disabled = auth_oidc.Settings(enabled=False)
        check("disabled OIDC has no local configuration problems",
              auth_oidc.config_problems(disabled, "local") == [])
        staging_problems = auth_oidc.config_problems(
            auth_oidc.load_settings({}),
            "staging",
            demo_auth=True,
            demo_allow_admin=True,
            database_required=False,
            database_url="",
            records_dir="",
            allowed_origins="http://localhost:8421",
            records_token="legacy-token",
        )
        joined = "\n".join(staging_problems)
        for needle in (
            "VTN_OIDC_ENABLED",
            "VTN_DEMO_AUTH",
            "VTN_DEMO_ALLOW_ADMIN",
            "VTN_DATABASE_REQUIRED",
            "DATABASE_URL",
            "VTN_RECORDS_DIR",
            "VTN_ALLOWED_ORIGINS",
            "VTN_RECORDS_TOKEN",
        ):
            check(f"staging gate reports {needle}", needle in joined, joined)

        good = auth_oidc.Settings(
            enabled=True,
            client_id="client",
            client_secret="secret",
            redirect_uri="https://staging.example.test/api/auth/oidc/callback",
            invites=frozenset({"member@example.test", "reviewer@example.test"}),
            admins=frozenset({"reviewer@example.test"}),
            secret="x" * 40,
        )
        check("a complete staging configuration passes OIDC gates",
              auth_oidc.config_problems(
                  good, "staging", demo_auth=False, demo_allow_admin=False,
                  database_required=True, database_url="postgres://example",
                  records_dir="/var/data/audio", allowed_origins="https://staging.example.test",
                  records_token="",
              ) == [])
        check("https callback uses a Secure cookie", good.secure_cookie is True)
        check("http localhost callback is accepted for local development",
              auth_oidc.Settings(enabled=True, redirect_uri="http://127.0.0.1:8421/api/auth/oidc/callback").secure_cookie is False)
        check("unsafe next is reduced to the default route",
              auth_oidc.safe_next("https://evil.example") == auth_oidc.DEFAULT_NEXT)
        check("protocol-relative next is reduced to the default route",
              auth_oidc.safe_next("//evil.example") == auth_oidc.DEFAULT_NEXT)

        print(f"ALL PASSED: {CHECKS} OIDC checks")
    finally:
        tmp.cleanup()


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    main()
