"""Local repeatable 5-role OIDC staging smoke test pack (Dec 21, 2026).

Run:
    python -X utf8 tools/verify/staging_role_matrix.py
    python -X utf8 tools/verify/staging_role_matrix.py --json-out path/to/report.json

This script runs strictly against isolated temporary SQLite databases, temporary
audio storage, and deterministic Google OIDC fakes (mirroring oidc_auth.py). It
never reads `.env`, never connects to Google/Supabase/Render, and contains no
personal email addresses or secrets. Local results never count as hosted checks.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
ORIGIN_URL = "http://localhost:8421"
ORIGIN_HEADERS = {"Origin": ORIGIN_URL}
CROSS_ORIGIN_HEADERS = {"Origin": "https://attacker.example"}
POLICY_VERSION = "2026-11-synthetic-v1"
PUBLIC_STORY_ID = "SYNTH-PUBLIC-001"
REC_LIFECYCLE_ID = "SYNTH-MATRIX-A-001"
REC_CORRECTION_ID = "SYNTH-MATRIX-A-002"
PUBLIC_KEYWORD = "syntheticbanyan"
REC_KEYWORD_V1 = "synthetictidepond"
REC_KEYWORD_V2 = "syntheticreedsbank"
REC2_KEYWORD = "syntheticferrypier"
REC2_CORRECTED = "Synthetic ferry pier corrected transcript with updated details."

ROLE_MATRIX = [
    {
        "label": "Guest",
        "email": None,
        "sub": None,
        "invited": False,
        "allowlisted_admin": False,
        "expected_role": "visitor",
        "description": "Unauthenticated visitor; public stories only, all writes denied.",
    },
    {
        "label": "A",
        "email": "contributor-a@example.test",
        "sub": "google-sub-a",
        "invited": True,
        "allowlisted_admin": False,
        "expected_role": "member",
        "description": "Invited contributor A; owns private/submitted synthetic fixtures.",
    },
    {
        "label": "B",
        "email": "contributor-b@example.test",
        "sub": "google-sub-b",
        "invited": True,
        "allowlisted_admin": False,
        "expected_role": "member",
        "description": "Invited contributor B; must be isolated from A's private records and corrections.",
    },
    {
        "label": "R",
        "email": "reviewer@example.test",
        "sub": "google-sub-r",
        "invited": True,
        "allowlisted_admin": True,
        "expected_role": "admin",
        "description": "Invited reviewer (admin allowlist); reviews submissions, corrections, and demo withdrawals.",
    },
    {
        "label": "U",
        "email": "uninvited@example.test",
        "sub": "google-sub-u",
        "invited": False,
        "allowlisted_admin": False,
        "expected_role": "denied",
        "description": "Valid Google identity outside invite allowlist; denied at callback with no session.",
    },
]

_CLAIMS: dict = {}


class SmokeReporter:
    """Collect assertion results grouped by smoke test section."""

    def __init__(self) -> None:
        self.groups: dict[str, dict[str, int]] = {}
        self.current_group = "init"
        self.passed = 0
        self.failed = 0

    def group(self, name: str) -> None:
        self.current_group = name
        self.groups.setdefault(name, {"passed": 0, "failed": 0})
        print(f"\n[{name}]", flush=True)

    def check(self, label: str, condition: bool, detail: object = None) -> None:
        bucket = self.groups.setdefault(self.current_group, {"passed": 0, "failed": 0})
        if not condition:
            self.failed += 1
            bucket["failed"] += 1
            raise AssertionError(f"[{self.current_group}] {label}: {detail}")
        self.passed += 1
        bucket["passed"] += 1
        print(f"  PASS  {label}", flush=True)


def synthetic_wav_bytes(seconds: float = 0.5, sample_rate: int = 8000) -> bytes:
    """Generate deterministic silent PCM WAV bytes for repeatable media checks."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * int(sample_rate * seconds))
    return buf.getvalue()


def _fake_exchange(_settings, code: str, verifier: str) -> dict:
    if not verifier or code != "synthetic-code":
        raise AssertionError(f"Unexpected token exchange args: code={code!r}, verifier={bool(verifier)}")
    return {"id_token": "synthetic-id-token"}


def _fake_verify(_settings, token: str) -> dict:
    if token != "synthetic-id-token":
        raise AssertionError(f"Unexpected ID token: {token!r}")
    return dict(_CLAIMS)


def _error_code_from(location: str) -> str | None:
    fragment = urlsplit(location).fragment
    return parse_qs(fragment.partition("?")[2]).get("oidc_error", [None])[0]


def _oidc_login(client, account: dict) -> tuple[object, dict | None]:
    import auth_oidc

    login_resp = client.get(
        "/api/auth/oidc/login",
        params={"next": auth_oidc.DEFAULT_NEXT},
        follow_redirects=False,
    )
    assert login_resp.status_code == 302, login_resp.status_code
    query = parse_qs(urlsplit(login_resp.headers["location"]).query)
    _CLAIMS.clear()
    _CLAIMS.update(
        {
            "iss": "https://accounts.google.com",
            "aud": "synthetic-client.apps.googleusercontent.com",
            "name": f"Synthetic {account['label']}",
            "email": account["email"],
            "sub": account["sub"],
            "email_verified": True,
            "nonce": query["nonce"][0],
        }
    )
    cb_resp = client.get(
        "/api/auth/oidc/callback",
        params={"code": "synthetic-code", "state": query["state"][0]},
        follow_redirects=False,
    )
    session = client.get("/api/auth/oidc/status").json().get("session")
    return cb_resp, session


def _git_head_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def _configure_isolated_env(root: Path) -> None:
    stories_path = root / "stories.json"
    stories_payload = {
        "consentPolicyVersion": POLICY_VERSION,
        "contentVersion": "2026-12-21-synthetic",
        "stories": [
            {
                "id": PUBLIC_STORY_ID,
                "title": "Synthetic Public Banyan Tree",
                "titleEn": "Synthetic Public Banyan Tree",
                "village": "Synthetic Village",
                "district": "North",
                "authorized": True,
                "scope": "public",
                "keywords": [PUBLIC_KEYWORD],
                "segments": [
                    {
                        "start": 0.0,
                        "end": 1.0,
                        "text": f"Public demo story mentioning {PUBLIC_KEYWORD}.",
                    }
                ],
            }
        ],
    }
    stories_path.write_text(json.dumps(stories_payload, ensure_ascii=False), encoding="utf-8")

    # Clear all hosted DB and provider variables before importing app modules.
    for key in ("DATABASE_URL", "SUPABASE_DB_URL", "VTN_DATABASE_URL", "GEMINI_API_KEY"):
        os.environ.pop(key, None)

    os.environ.update(
        VTN_ENV="local",
        VTN_ENV_FILE=str(root / "missing.env"),
        VTN_DATABASE_REQUIRED="0",
        VTN_DB_PATH=str(root / "records.db"),
        VTN_LAB_DB=str(root / "lab.db"),
        VTN_RECORDS_DIR=str(root / "audio"),
        VTN_DATA_DIR=str(root),
        VTN_STORY_DATA=str(stories_path),
        VTN_DEMO_AUTH="0",
        VTN_DEMO_ALLOW_ADMIN="0",
        VTN_INVITE_EMAILS=",".join(
            row["email"] for row in ROLE_MATRIX if row["invited"] and row["email"]
        ),
        VTN_ADMIN_EMAILS=",".join(
            row["email"] for row in ROLE_MATRIX if row["allowlisted_admin"] and row["email"]
        ),
        VTN_RECORDS_TOKEN="",
        VTN_SECRET="role-matrix-local-test-secret-0123456789abcdef",
        VTN_ALLOWED_ORIGINS=ORIGIN_URL,
        VTN_OIDC_ENABLED="1",
        VTN_OIDC_CLIENT_ID="synthetic-client.apps.googleusercontent.com",
        VTN_OIDC_CLIENT_SECRET="synthetic-client-secret",
        VTN_OIDC_REDIRECT_URI=f"{ORIGIN_URL}/api/auth/oidc/callback",
        GOOGLE_APPLICATION_CREDENTIALS=str(root / "missing-google.json"),
    )


def _record_payload(rid: str, *, title: str, text: str, wav_b64: str | None = None, scope: str = "private") -> dict:
    payload: dict = {
        "id": rid,
        "status": "done",
        "source": "demo",
        "scope": scope,
        "title": title,
        "titleEn": title,
        "rawText": text,
        "formalText": text,
        "consentRef": POLICY_VERSION,
        "durationSec": 0.5,
        "words": [{"word": text.split()[0], "start": 0.0, "end": 0.5}],
        "qaList": [],
    }
    if wav_b64 is not None:
        payload["mime"] = "audio/wav"
        payload["audioBase64"] = wav_b64
    return payload


def _run_fail_closed_health_subprocess(root: Path, rep: SmokeReporter) -> None:
    sub_env = dict(os.environ)
    for key in ("DATABASE_URL", "SUPABASE_DB_URL", "VTN_DATABASE_URL"):
        sub_env.pop(key, None)
    sub_env.update(
        VTN_ENV="local",
        VTN_ENV_FILE=str(root / "missing.env"),
        VTN_DATABASE_REQUIRED="1",
        VTN_DB_PATH=str(root / "failclosed.db"),
        VTN_LAB_DB=str(root / "failclosed-lab.db"),
        VTN_RECORDS_DIR=str(root / "failclosed-audio"),
    )
    code = (
        "import json; from fastapi.testclient import TestClient; import server; "
        "r = TestClient(server.app).get('/api/health'); "
        "print(json.dumps({'http': r.status_code, 'body': r.json()}))"
    )
    out = subprocess.check_output(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=str(ROOT),
        env=sub_env,
        text=True,
    )
    res = json.loads(out.strip().splitlines()[-1])
    body = res["body"]
    rep.check("fail-closed /api/health returns HTTP 503", res["http"] == 503, res)
    rep.check("fail-closed /api/health status is unavailable", body.get("status") == "unavailable", body)
    rep.check("fail-closed storage_ready is False", body.get("storage_ready") is False, body)
    rep.check("fail-closed lab_storage_ready is False", body.get("lab_storage_ready") is False, body)


def run_suite(json_out: Path | None) -> int:
    rep = SmokeReporter()
    wav_bytes = synthetic_wav_bytes()
    wav_b64 = base64.b64encode(wav_bytes).decode("ascii")
    wav_sha256 = hashlib.sha256(wav_bytes).hexdigest()
    target_sha = _git_head_sha()
    role_by_label = {row["label"]: row for row in ROLE_MATRIX}

    with tempfile.TemporaryDirectory(prefix="vtn-role-matrix-") as tmp_dir:
        root = Path(tmp_dir)
        _configure_isolated_env(root)

        sys.path.insert(0, str(ROOT))
        os.chdir(ROOT)
        import auth_oidc
        import server
        from fastapi.testclient import TestClient

        auth_oidc.exchange_code = _fake_exchange
        auth_oidc.verify_id_token = _fake_verify

        with (
            TestClient(server.app, base_url=ORIGIN_URL) as guest,
            TestClient(server.app, base_url=ORIGIN_URL) as client_a,
            TestClient(server.app, base_url=ORIGIN_URL) as client_b,
            TestClient(server.app, base_url=ORIGIN_URL) as client_r,
            TestClient(server.app, base_url=ORIGIN_URL) as client_u,
        ):
            # 1. Auth & role mapping
            rep.group("1. Auth & Role Mapping (Guest / A / B / R / U)")
            rep.check(
                "Guest has no session",
                guest.get("/api/auth/oidc/status").json().get("session") is None,
            )
            sessions: dict[str, dict] = {}
            for label, client in (("A", client_a), ("B", client_b), ("R", client_r)):
                acct = role_by_label[label]
                cb_resp, sess = _oidc_login(client, acct)
                rep.check(
                    f"OIDC callback succeeds for {label}",
                    cb_resp.status_code == 302 and cb_resp.headers.get("location") == auth_oidc.DEFAULT_NEXT,
                    cb_resp.headers.get("location"),
                )
                rep.check(
                    f"{label} maps to role={acct['expected_role']} with opaque google ownerId",
                    sess is not None
                    and sess.get("role") == acct["expected_role"]
                    and str(sess.get("ownerId", "")).startswith("google:")
                    and acct["email"] not in str(sess.get("ownerId", ""))
                    and "token" not in sess,
                    sess,
                )
                sessions[label] = sess

            cb_u, sess_u = _oidc_login(client_u, role_by_label["U"])
            rep.check(
                "Uninvited U is denied with OIDC_NOT_INVITED and no session",
                cb_u.status_code == 302
                and _error_code_from(cb_u.headers.get("location", "")) == "OIDC_NOT_INVITED"
                and sess_u is None,
                (cb_u.headers.get("location"), sess_u),
            )
            rep.check(
                "Legacy /api/auth/request-code returns 404",
                guest.post("/api/auth/request-code", json={"email": role_by_label["A"]["email"]}).status_code == 404,
            )
            rep.check(
                "Legacy /api/auth/verify returns 404",
                guest.post("/api/auth/verify", json={"email": role_by_label["A"]["email"], "code": "000000"}).status_code == 404,
            )
            forged_headers = {
                **ORIGIN_HEADERS,
                "Authorization": f"Bearer {server.make_token(sessions['R']['ownerId'], 'admin')}",
                "X-VTN-User": "visitor-forged01",
            }
            rep.check(
                "Forged Bearer admin token and X-VTN-User are ignored on /api/contributions",
                guest.get("/api/contributions", headers=forged_headers).status_code == 403,
            )
            rep.check(
                "Guest can read approved public demo story",
                PUBLIC_STORY_ID in guest.get("/api/stories").json().get("visibleIds", []),
            )

            # 2. Private recording & cross-account isolation
            rep.group("2. Private Recording & Cross-Account Isolation")
            payload_a1 = _record_payload(
                REC_LIFECYCLE_ID,
                title="Synthetic Tide Pond Memory",
                text=f"First synthetic transcript mentioning {REC_KEYWORD_V1}.",
                wav_b64=wav_b64,
                scope="private",
            )
            rep.check(
                "Cross-origin POST /api/records by A is denied (403)",
                client_a.post("/api/records", headers=CROSS_ORIGIN_HEADERS, json=payload_a1).status_code == 403,
            )
            rep.check(
                "Guest POST /api/records is denied (403)",
                guest.post("/api/records", headers=ORIGIN_HEADERS, json=payload_a1).status_code == 403,
            )
            rep.check(
                "Uninvited U POST /api/records is denied (403)",
                client_u.post("/api/records", headers=ORIGIN_HEADERS, json=payload_a1).status_code == 403,
            )
            created_a1 = client_a.post("/api/records", headers=ORIGIN_HEADERS, json=payload_a1)
            rep.check("A creates private record with WAV audio (200)", created_a1.status_code == 200, created_a1.text)
            rec_a1 = created_a1.json()["record"]
            audio_a1 = rec_a1["audioUrl"]
            rep.check(
                "Created record uses A's google ownerId and stays private",
                rec_a1.get("owner") == sessions["A"]["ownerId"] and rec_a1.get("scope") == "private",
                rec_a1,
            )
            rep.check("A sees own record in /api/records", any(r["id"] == REC_LIFECYCLE_ID for r in client_a.get("/api/records").json()["records"]))
            rep.check("A reads own record metadata (200)", client_a.get(f"/api/records/{REC_LIFECYCLE_ID}").status_code == 200)
            audio_get_a = client_a.get(audio_a1)
            rep.check("A plays full audio with exact bytes (200)", audio_get_a.status_code == 200 and audio_get_a.content == wav_bytes)
            range_get_a = client_a.get(audio_a1, headers={"Range": "bytes=0-31"})
            rep.check("A plays audio Range (206)", range_get_a.status_code == 206 and range_get_a.content == wav_bytes[:32])
            cond_headers = {"Range": "bytes=0-31", "If-None-Match": audio_get_a.headers["etag"]}

            for label, other in (("Guest", guest), ("B", client_b), ("U", client_u)):
                rep.check(
                    f"{label} list hides A's private record",
                    all(r["id"] != REC_LIFECYCLE_ID for r in other.get("/api/records").json().get("records", [])),
                )
                rep.check(
                    f"{label} catalog hides A's private record",
                    REC_LIFECYCLE_ID not in other.get("/api/stories").json().get("visibleIds", []),
                )
                rep.check(
                    f"{label} Ask excludes A's private keyword",
                    REC_LIFECYCLE_ID not in other.post("/api/ask-village", headers=ORIGIN_HEADERS, json={"question": REC_KEYWORD_V1}).json().get("visibleIds", []),
                )
                rep.check(f"{label} denied metadata GET (403/404)", other.get(f"/api/records/{REC_LIFECYCLE_ID}").status_code in (403, 404))
                rep.check(f"{label} denied audio GET (403/404)", other.get(audio_a1).status_code in (403, 404))
                rep.check(f"{label} denied audio Range/If-None-Match (403/404)", other.get(audio_a1, headers=cond_headers).status_code in (403, 404))
                rep.check(
                    f"{label} denied overwrite POST /api/records (403)",
                    other.post("/api/records", headers=ORIGIN_HEADERS, json=payload_a1).status_code == 403,
                )
                rep.check(
                    f"{label} denied submit (401/403)",
                    other.post(
                        f"/api/contributions/{REC_LIFECYCLE_ID}/submit",
                        headers=ORIGIN_HEADERS,
                        json={"transcriptConfirmed": True, "requestedScope": "public", "policyVersion": POLICY_VERSION},
                    ).status_code in (401, 403),
                )
                rep.check(
                    f"{label} denied DELETE (403)",
                    other.delete(f"/api/records/{REC_LIFECYCLE_ID}", headers=ORIGIN_HEADERS).status_code == 403,
                )
                rep.check(
                    f"{label} denied withdraw (403)",
                    other.post(f"/api/stories/{REC_LIFECYCLE_ID}/withdraw", headers=ORIGIN_HEADERS, json={"reason": "unauthorized"}).status_code == 403,
                )

            # 3. Contribution submit & version-bound review
            rep.group("3. Contribution Submit & Version-Bound Review")
            submit_body = {"transcriptConfirmed": True, "requestedScope": "public", "policyVersion": POLICY_VERSION}
            sub1 = client_a.post(f"/api/contributions/{REC_LIFECYCLE_ID}/submit", headers=ORIGIN_HEADERS, json=submit_body)
            rep.check("A submits record for review (200)", sub1.status_code == 200, sub1.text)
            ver1 = sub1.json()["record"]["submissionVersion"]
            rep.check("Submitted record stays private from Guest and B",
                      REC_LIFECYCLE_ID not in guest.get("/api/stories").json()["visibleIds"]
                      and REC_LIFECYCLE_ID not in client_b.get("/api/stories").json()["visibleIds"])
            queue_r = client_r.get("/api/contributions?status=submitted")
            rep.check("R sees submitted record in review queue",
                      queue_r.status_code == 200 and any(r["id"] == REC_LIFECYCLE_ID for r in queue_r.json()["records"]))
            for label, denied in (("A", client_a), ("B", client_b), ("Guest", guest), ("U", client_u)):
                rep.check(f"{label} denied GET /api/contributions (403)", denied.get("/api/contributions").status_code == 403)
                rep.check(
                    f"{label} denied POST review (403)",
                    denied.post(
                        f"/api/contributions/{REC_LIFECYCLE_ID}/review",
                        headers=ORIGIN_HEADERS,
                        json={"approved": True, "approvedScope": "public", "submissionVersion": ver1},
                    ).status_code == 403,
                )
            rej = client_r.post(
                f"/api/contributions/{REC_LIFECYCLE_ID}/review",
                headers=ORIGIN_HEADERS,
                json={"approved": False, "approvedScope": "private", "submissionVersion": ver1, "note": "Synthetic reject"},
            )
            rep.check("R rejects v1 submission (200)", rej.status_code == 200, rej.text)
            sub2 = client_a.post(f"/api/contributions/{REC_LIFECYCLE_ID}/submit", headers=ORIGIN_HEADERS, json=submit_body)
            rep.check("A resubmits after rejection (200)", sub2.status_code == 200, sub2.text)
            ver2 = sub2.json()["record"]["submissionVersion"]
            rep.check("Resubmission rotates submissionVersion", bool(ver2) and ver2 != ver1, (ver1, ver2))
            stale = client_r.post(
                f"/api/contributions/{REC_LIFECYCLE_ID}/review",
                headers=ORIGIN_HEADERS,
                json={"approved": True, "approvedScope": "public", "submissionVersion": ver1},
            )
            rep.check("R approving stale version v1 is rejected (409)", stale.status_code == 409, stale.text)
            app2 = client_r.post(
                f"/api/contributions/{REC_LIFECYCLE_ID}/review",
                headers=ORIGIN_HEADERS,
                json={"approved": True, "approvedScope": "public", "submissionVersion": ver2},
            )
            rep.check("R approves current version v2 public (200)", app2.status_code == 200, app2.text)
            rep.check("Approved record appears in Guest & B /api/stories",
                      REC_LIFECYCLE_ID in guest.get("/api/stories").json()["visibleIds"]
                      and REC_LIFECYCLE_ID in client_b.get("/api/stories").json()["visibleIds"])
            rep.check("Guest plays approved audio bytes (200)", guest.get(audio_a1).content == wav_bytes)
            ask_pub = guest.post("/api/ask-village", headers=ORIGIN_HEADERS, json={"question": REC_KEYWORD_V1})
            rep.check("Guest Ask cites approved story",
                      ask_pub.status_code == 200 and REC_LIFECYCLE_ID in ask_pub.json().get("visibleIds", []),
                      ask_pub.text)

            # 4. Post-approval replacement re-review
            rep.group("4. Post-Approval Replacement Re-Review")
            edit_a1 = client_a.post(
                "/api/records",
                headers=ORIGIN_HEADERS,
                json=_record_payload(
                    REC_LIFECYCLE_ID,
                    title="Synthetic Tide Pond Memory",
                    text=f"Updated synthetic transcript mentioning {REC_KEYWORD_V2}.",
                    scope="public",
                ),
            )
            rep.check("A edits approved record text (200)", edit_a1.status_code == 200, edit_a1.text)
            rep.check("Edited approved record reverts to private", edit_a1.json()["record"].get("scope") == "private")
            rep.check("Edited record hidden from Guest catalog & audio",
                      REC_LIFECYCLE_ID not in guest.get("/api/stories").json()["visibleIds"]
                      and guest.get(audio_a1).status_code in (403, 404))
            rep.check("Edited record hidden from B metadata & Ask",
                      client_b.get(f"/api/records/{REC_LIFECYCLE_ID}").status_code in (403, 404)
                      and REC_LIFECYCLE_ID not in client_b.post("/api/ask-village", headers=ORIGIN_HEADERS, json={"question": REC_KEYWORD_V2}).json().get("visibleIds", []))
            sub3 = client_a.post(f"/api/contributions/{REC_LIFECYCLE_ID}/submit", headers=ORIGIN_HEADERS, json=submit_body)
            rep.check("A resubmits edited record (200)", sub3.status_code == 200, sub3.text)
            ver3 = sub3.json()["record"]["submissionVersion"]
            reapp = client_r.post(
                f"/api/contributions/{REC_LIFECYCLE_ID}/review",
                headers=ORIGIN_HEADERS,
                json={"approved": True, "approvedScope": "public", "submissionVersion": ver3},
            )
            rep.check("R re-approves edited version v3 (200)", reapp.status_code == 200, reapp.text)
            rep.check("Re-approved record visible to Guest again", REC_LIFECYCLE_ID in guest.get("/api/stories").json()["visibleIds"])

            # 5. Correction submission & approval
            rep.group("5. Correction Submission & Approval")
            c2 = client_a.post(
                "/api/records",
                headers=ORIGIN_HEADERS,
                json=_record_payload(
                    REC_CORRECTION_ID,
                    title="Synthetic Ferry Pier",
                    text=f"Original synthetic text about {REC2_KEYWORD}.",
                    wav_b64=wav_b64,
                    scope="private",
                ),
            )
            rep.check("A creates second record for correction test (200)", c2.status_code == 200, c2.text)
            s2 = client_a.post(f"/api/contributions/{REC_CORRECTION_ID}/submit", headers=ORIGIN_HEADERS, json=submit_body)
            rep.check("A submits second record (200)", s2.status_code == 200, s2.text)
            r2 = client_r.post(
                f"/api/contributions/{REC_CORRECTION_ID}/review",
                headers=ORIGIN_HEADERS,
                json={"approved": True, "approvedScope": "public", "submissionVersion": s2.json()["record"]["submissionVersion"]},
            )
            rep.check("R approves second record public (200)", r2.status_code == 200, r2.text)
            corr = client_a.post(
                "/api/corrections",
                headers=ORIGIN_HEADERS,
                json={
                    "target_id": REC_CORRECTION_ID,
                    "target_kind": "record",
                    "field": "formalText",
                    "current_text": f"Original synthetic text about {REC2_KEYWORD}.",
                    "proposed_text": REC2_CORRECTED,
                    "reason": "Synthetic accuracy check",
                },
            )
            rep.check("A submits correction proposal (200)", corr.status_code == 200, corr.text)
            corr_id = corr.json()["id"]
            rep.check("B does not see A's correction", all(item["id"] != corr_id for item in client_b.get("/api/corrections").json()["corrections"]))
            rep.check("R sees A's correction in admin list", any(item["id"] == corr_id for item in client_r.get("/api/corrections").json()["corrections"]))
            for label, denied in (("A", client_a), ("B", client_b), ("Guest", guest), ("U", client_u)):
                rep.check(
                    f"{label} denied correction review (403)",
                    denied.post(f"/api/corrections/{corr_id}/review", headers=ORIGIN_HEADERS, json={"approve": True}).status_code == 403,
                )
            corr_app = client_r.post(
                f"/api/corrections/{corr_id}/review",
                headers=ORIGIN_HEADERS,
                json={"approve": True, "note": "Verified synthetic correction"},
            )
            rep.check("R approves correction (200, newVersion=2)",
                      corr_app.status_code == 200 and corr_app.json().get("approved") is True and corr_app.json().get("newVersion") == 2,
                      corr_app.text)
            rep.check("Record metadata reflects corrected formalText",
                      client_a.get(f"/api/records/{REC_CORRECTION_ID}").json().get("formalText") == REC2_CORRECTED)
            stories_after_corr = guest.get("/api/stories").json()["stories"]
            rec2_story = next((s for s in stories_after_corr if s["id"] == REC_CORRECTION_ID), None)
            rep.check("Public /api/stories exposes version 2 correctedText",
                      rec2_story is not None
                      and rec2_story.get("correctedText") == REC2_CORRECTED
                      and any(v.get("version") == 2 for v in rec2_story.get("versions", [])),
                      rec2_story)

            # 6. Withdrawal & immediate revocation
            rep.group("6. Withdrawal & Immediate Revocation")
            rep.check(
                "A denied withdrawing static demo story (403)",
                client_a.post(f"/api/stories/{PUBLIC_STORY_ID}/withdraw", headers=ORIGIN_HEADERS, json={"reason": "member attempt"}).status_code == 403,
            )
            wd1 = client_a.post(f"/api/stories/{REC_LIFECYCLE_ID}/withdraw", headers=ORIGIN_HEADERS, json={"reason": "synthetic withdrawal"})
            rep.check("A withdraws own approved record (200)", wd1.status_code == 200, wd1.text)
            wd_at = wd1.json()["withdrawnAt"]
            wd2 = client_a.post(f"/api/stories/{REC_LIFECYCLE_ID}/withdraw", headers=ORIGIN_HEADERS, json={"reason": "idempotent retry"})
            rep.check("Withdrawal retry is idempotent and preserves withdrawnAt", wd2.status_code == 200 and wd2.json()["withdrawnAt"] == wd_at)
            for label, other in (("Guest", guest), ("B", client_b)):
                rep.check(f"{label} catalog immediately hides withdrawn story", REC_LIFECYCLE_ID not in other.get("/api/stories").json()["visibleIds"])
                rep.check(f"{label} Ask immediately excludes withdrawn story", REC_LIFECYCLE_ID not in other.post("/api/ask-village", headers=ORIGIN_HEADERS, json={"question": REC_KEYWORD_V2}).json().get("visibleIds", []))
                rep.check(f"{label} metadata blocked after withdrawal (403/404)", other.get(f"/api/records/{REC_LIFECYCLE_ID}").status_code in (403, 404))
                rep.check(f"{label} direct audio blocked after withdrawal (403/404)", other.get(audio_a1).status_code in (403, 404))
                rep.check(f"{label} Range/If-None-Match blocked after withdrawal (403/404)", other.get(audio_a1, headers=cond_headers).status_code in (403, 404))
            rep.check(
                "Withdrawn record cannot be resubmitted (409)",
                client_a.post(f"/api/contributions/{REC_LIFECYCLE_ID}/submit", headers=ORIGIN_HEADERS, json=submit_body).status_code == 409,
            )
            wd_pub = client_r.post(f"/api/stories/{PUBLIC_STORY_ID}/withdraw", headers=ORIGIN_HEADERS, json={"reason": "reviewer demo withdraw"})
            rep.check("R can withdraw static demo story (200)", wd_pub.status_code == 200, wd_pub.text)
            rep.check("Static demo story removed from Guest catalog after R withdrawal", PUBLIC_STORY_ID not in guest.get("/api/stories").json()["visibleIds"])

            # 7. Lab API OIDC & Origin gates
            rep.group("7. Lab API OIDC & Origin Gates")
            for label, denied in (("Guest", guest), ("U", client_u)):
                resp = denied.post("/api/lab/cards/select", headers=ORIGIN_HEADERS, json={"cardId": "C01", "village": "Synthetic"})
                rep.check(f"{label} denied POST /api/lab/cards/select (403 SIGN_IN_REQUIRED)",
                          resp.status_code == 403 and resp.json().get("detail") == "SIGN_IN_REQUIRED",
                          (resp.status_code, resp.text))
            cross_lab = client_a.post("/api/lab/cards/select", headers=CROSS_ORIGIN_HEADERS, json={"cardId": "C01", "village": "Synthetic"})
            rep.check("Cross-origin A denied POST /api/lab/cards/select (403 ORIGIN_NOT_ALLOWED)",
                      cross_lab.status_code == 403 and cross_lab.json().get("detail") == "ORIGIN_NOT_ALLOWED",
                      (cross_lab.status_code, cross_lab.text))
            ok_lab = client_a.post("/api/lab/cards/select", headers=ORIGIN_HEADERS, json={"cardId": "C01", "village": "Synthetic"})
            rep.check("Same-origin A succeeds POST /api/lab/cards/select (200)", ok_lab.status_code == 200, ok_lab.text)

            # 8. Health check & fail-closed 503 gate
            rep.group("8. Health Check & Fail-Closed 503 Gate")
            health = guest.get("/api/health")
            hbody = health.json()
            rep.check("Healthy /api/health returns HTTP 200", health.status_code == 200, hbody)
            rep.check("Healthy /api/health reports status=ok, storage_ready=True, lab_storage_ready=True",
                      hbody.get("status") == "ok" and hbody.get("storage_ready") is True and hbody.get("lab_storage_ready") is True,
                      hbody)
            _run_fail_closed_health_subprocess(root, rep)

    report = {
        "target_sha": target_sha,
        "mode": "local_isolated_sqlite_oidc_stub",
        "hosted_services_contacted": False,
        "wav_sha256": wav_sha256,
        "policy_version": POLICY_VERSION,
        "roles": ROLE_MATRIX,
        "groups": rep.groups,
        "total_checks": rep.passed + rep.failed,
        "passed": rep.passed,
        "failed": rep.failed,
    }
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote JSON report: {json_out}", flush=True)

    print(f"\nALL PASSED: {rep.passed} role-matrix smoke checks at {target_sha}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Dec 21 5-role OIDC staging smoke test pack locally.")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path for structured JSON summary.")
    args = parser.parse_args()
    return run_suite(args.json_out)


if __name__ == "__main__":
    raise SystemExit(main())
