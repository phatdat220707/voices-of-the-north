"""Offline private audio regression. Run python -B -X utf8 tools/verify/private_audio.py.

Use the real routes and a disposable SQLite store. Only synthetic identities and
the repository's two-second test tone are used. No hosted login or STT required.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import wave
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from oidc_auth import ROOT, configure


def expect(response, status=200):
    if response.status_code != status:
        raise AssertionError(
            f"{response.request.method} {response.request.url.path}: "
            f"expected {status}, received {response.status_code}: {response.text[:150]}"
        )
    return response


def verify(owner, other, guest, admin):
    collection = "/api/records"
    health = expect(guest.get("/api/health")).json()
    assert health["database_backend"] == "sqlite" and health["storage_ready"]
    assert health["records_count"] == 0 and not health["stt_ready"]
    session = expect(owner.get("/api/auth/oidc/status")).json()["session"]
    assert session["oidc"] and session["role"] == "member"
    policy = expect(owner.get("/api/stories")).json()["consentPolicyVersion"]
    assert policy
    tone = expect(owner.get("/assets/staging-sample.wav")).content
    assert tone == (ROOT / "frontend/assets/staging-sample.wav").read_bytes()
    with wave.open(io.BytesIO(tone)) as wav:
        assert wav.getnframes() == 2 * wav.getframerate()
    response = expect(owner.post("/api/process", files={"file": ("sample.wav", tone, "audio/wav")}), 503)
    assert response.json()["detail"].startswith("STT_UNCONFIGURED")

    # Same fields as the one-off API fixture. No fake transcript or consent.
    payload = {
        "id": "SYN-LOCAL-01", "title": "[SYNTHETIC / API] Private test tone",
        "status": "done", "source": "synthetic", "synthetic": True, "mode": "audio-only",
        "scope": "private", "requestedScope": "private", "transcriptionStatus": "unavailable",
        "durationSec": 2, "durationSource": "measured", "mime": "audio/wav",
        "audioBase64": base64.b64encode(tone).decode("ascii"),
    }
    rid = payload["id"]
    path = f"{collection}/{rid}"
    audio = path + "/audio"
    contribution = f"/api/contributions/{rid}"
    expect(guest.post(collection, json=payload), 403)
    expect(owner.post(collection, headers={"Origin": "https://another.example"}, json=payload), 403)
    expect(owner.post(collection, json={**payload, "status": "pending"}), 400)
    expect(owner.get(path), 404)
    saved = expect(owner.post(collection, json=payload)).json()
    assert saved["ok"] and saved["id"] == rid
    record = expect(owner.get(path)).json()
    assert saved["record"] == record
    assert record["owner"] == session["ownerId"] and record["reviewStatus"] == "ready"
    assert record["audioUrl"] == audio and record["sync"] == "synced"
    assert all(record[key] == value for key, value in payload.items() if key != "audioBase64")
    assert not any(record.get(k) for k in ("rawText", "formalText", "audioBase64", "audioDataURL"))
    print("PASS STT unavailable, no implicit save, private audio-only save and readback")

    for reader in (owner, admin):
        assert expect(reader.get(path)).json() == record
        response = expect(reader.get(audio))
        assert response.content == tone and response.headers["content-type"] == "audio/wav"
        assert response.headers["cache-control"] == "no-store"
        assert expect(reader.get(audio, headers={"Range": "bytes=0-43"}), 206).content == tone[:44]
    for reader in (guest, other):
        assert expect(reader.get(collection)).json()["count"] == 0
        expect(reader.get(path), 403)
        expect(reader.get(contribution), 403)
        expect(reader.get(audio), 403)
        expect(reader.get(audio, headers={"Range": "bytes=0-43"}), 403)
    expect(other.post(collection, json=payload), 403)
    expect(other.delete(path), 403)
    print("PASS exact 2s WAV and byte ranges for owner/admin, private from guest/other member")

    submit = {"requestedScope": "private", "transcriptConfirmed": True, "policyVersion": policy}
    review = {"approved": True, "approvedScope": "private", "submissionVersion": "stale"}
    expect(other.post(contribution + "/submit", json=submit), 403)
    expect(owner.post(contribution + "/submit", json={**submit, "transcriptConfirmed": False}), 400)
    expect(owner.post(contribution + "/submit", json={**submit, "policyVersion": "older"}), 400)
    expect(owner.post(contribution + "/submit", json=submit), 409)
    expect(admin.post(contribution + "/review", json=review), 409)

    # Isolate consent and transcript checks so one failing gate cannot mask another.
    for suffix, fields in (("no-consent", {"formalText": "Test tone"}), ("no-text", {"consentRef": policy})):
        test_id = f"SYN-{suffix}"
        expect(owner.post(collection, json={**payload, "id": test_id, **fields}))
        expect(owner.post(f"/api/contributions/{test_id}/submit", json=submit), 409)
    assert expect(admin.get("/api/contributions")).json()["count"] == 0
    assert expect(owner.get(path)).json() == record
    print("PASS no review before submission, current consent and confirmed transcript required")

    # Positive control on a separate record with text and synthetic consent.
    control = {**payload, "id": "SYN-text", "consentRef": policy,
               "mode": "online", "transcriptionStatus": "available", "rawText": "Test tone"}
    expect(owner.post(collection, json=control))
    route = "/api/contributions/SYN-text"
    submitted = expect(owner.post(route + "/submit", json=submit)).json()["record"]
    assert submitted["reviewStatus"] == "submitted"
    expect(admin.post(route + "/review", json=review), 409)
    review["submissionVersion"] = submitted["submissionVersion"]
    expect(owner.post(route + "/review", json=review), 403)
    expect(admin.post(route + "/review", json={**review, "approvedScope": "public"}), 409)
    approved = expect(admin.post(route + "/review", json=review)).json()["record"]
    assert approved["reviewStatus"] == "approved" and approved["scope"] == "private"
    assert expect(guest.get(collection)).json()["count"] == 0
    assert expect(guest.get("/api/stories")).json()["visibleIds"] == ["SYNTH-OIDC-PUBLIC"]
    print("PASS separate private approval requires matching version, admin and bounded scope")


def main():
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    with configure(), ExitStack() as stack:
        stories = Path(os.environ["VTN_STORY_DATA"])
        corpus = json.loads(stories.read_text(encoding="utf-8"))
        corpus["consentPolicyVersion"] = "local-policy"
        stories.write_text(json.dumps(corpus), encoding="utf-8")
        import auth_oidc
        with patch("google.cloud.speech_v1p1beta1.SpeechClient", side_effect=RuntimeError("offline")):
            import server

        def client(name=None):
            origin = os.environ["VTN_ALLOWED_ORIGINS"]
            c = stack.enter_context(TestClient(server.app, base_url=origin, headers={"Origin": origin}))
            if name:
                email = name + "@example.test"
                identity = auth_oidc.Identity(email, name, server.OIDC.role_for(email), "synthetic-" + name)
                c.cookies.set(server.OIDC.session_cookie, auth_oidc.make_session(server.OIDC, identity))
            return c

        verify(client("member"), client("second"), client(), client("reviewer"))


if __name__ == "__main__":
    main()
