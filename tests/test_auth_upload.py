import json
import unittest
from secrets import token_hex
from struct import pack
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from support import account, address, client, compose, make_clip, register_account, registration_code, request, upload


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.opener = client()
        self.login_hash = token_hex(32)
        self.password_hash = token_hex(32)

    def auth(self, route, data=None, status=200, headers=None):
        if data is not None:
            data = urlencode(data).encode()
            headers = {"Content-Type": "application/x-www-form-urlencoded", **(headers or {})}
        return request(self.opener, "auth", f"/api/auth/{route}", data=data, status=status, headers=headers)

    def register(self, status=201):
        return register_account(self.opener, self.credentials(), status)

    def credentials(self, password=None):
        return {"login_hash": self.login_hash, "password_hash": password or self.password_hash}

    def users_sql(self, sql, *, login_hash=None):
        return compose(
            "exec", "-T", "db-users", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "ci", "-d", "users",
            "-v", f"login_hash={login_hash or self.login_hash}", "-v", f"legacy_hash={self.password_hash}",
            input=sql, text=True, capture_output=True,
        ).stdout.strip()

    def test_registration_sets_a_session_cookie(self):
        email = self.login_hash + "@example.invalid"
        pending, headers = self.auth("register", {**self.credentials(), "email": email}, status=202)
        self.assertNotIn("Set-Cookie", headers)
        self.auth("me", status=401)
        code = registration_code(email)
        fields = {**json.loads(pending), "code": code}
        self.auth("register/verify", {**fields, "code": f"{(int(code) + 1) % 1_000_000:06d}"}, status=400)
        _, headers = self.auth("register/verify", fields, status=201)
        self.auth("register/verify", fields, status=400)
        cookie = headers["Set-Cookie"].lower()
        self.assertIn("microtube_token=", cookie)
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)
        self.assertEqual(json.loads(self.auth("me")[0]), {"login_hash": self.login_hash})

    def test_duplicate_registration_is_rejected(self):
        self.register()
        self.register(status=409)

    def test_registration_salts_identical_passwords(self):
        self.register()
        other = token_hex(32)
        register_account(self.opener, {**self.credentials(), "login_hash": other})
        query = "SELECT password_hash FROM users WHERE login_hash = :'login_hash';"
        first_hash = self.users_sql(query)
        second_hash = self.users_sql(query, login_hash=other)
        self.assertTrue(first_hash.startswith("$argon2id$"))
        self.assertTrue(second_hash.startswith("$argon2id$"))
        self.assertNotEqual(first_hash.split("$")[-2], second_hash.split("$")[-2])

    def test_successful_login_upgrades_legacy_password(self):
        self.users_sql("INSERT INTO users (login_hash, password_hash) VALUES (:'login_hash', :'legacy_hash');")
        query = "SELECT password_hash FROM users WHERE login_hash = :'login_hash';"
        self.auth("login", self.credentials(token_hex(32)), status=401)
        self.assertEqual(self.users_sql(query), self.password_hash)

        self.auth("login", self.credentials())
        upgraded = self.users_sql(query)
        self.assertTrue(upgraded.startswith("$argon2id$"))
        self.assertEqual(json.loads(self.auth("me")[0]), {"login_hash": self.login_hash})
        self.auth("login", self.credentials())
        self.assertEqual(self.users_sql(query), upgraded)

    def test_channel_search_returns_link_fields(self):
        handle = "channel_" + token_hex(8)
        register_account(self.opener, {**self.credentials(), "handle": handle})
        query = urlencode({"q": "@" + handle.upper()})
        body, _ = request(client(), "main", f"/api/auth/channels?{query}")
        self.assertEqual(json.loads(body), [{"handle": handle, "name": handle}])

    def test_register_issues_bearer_token_for_new_account(self):
        body, _ = self.register()
        token = json.loads(body)["token"]
        self.opener = client()
        body, _ = self.auth("me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(json.loads(body), {"login_hash": self.login_hash})

    def test_refresh_sets_the_same_cookie_and_requires_a_valid_session(self):
        self.auth("refresh", {}, status=401)
        body, _ = self.register()
        session = json.loads(body)
        self.auth("refresh", {}, status=403, headers={"Origin": "https://example.invalid"})

        body, headers = self.auth("refresh", {})
        self.assertEqual(json.loads(body), {"expires_in": session["expires_in"]})
        self.assertEqual(headers["Cache-Control"], "no-store")
        cookie = headers["Set-Cookie"]
        self.assertTrue(cookie.startswith(f"microtube_token={session['token']};"))
        self.assertIn(f"Max-Age={session['expires_in']}", cookie)
        self.assertIn("HttpOnly", cookie)

        self.auth("logout", {})
        self.auth("refresh", {}, status=401, headers={"Authorization": f"Bearer {session['token']}"})

    def test_login_and_logout(self):
        self.register()
        self.opener = client()
        self.auth("login", self.credentials(token_hex(32)), status=401)
        body, _ = self.auth("login", self.credentials())
        token = json.loads(body)["token"]
        self.assertEqual(json.loads(self.auth("me")[0]), {"login_hash": self.login_hash})
        self.auth("logout", {})
        self.auth("me", status=401, headers={"Authorization": f"Bearer {token}"})

    def test_password_change_revokes_existing_sessions(self):
        first = json.loads(self.register()[0])["token"]
        second = json.loads(self.auth("login", self.credentials())[0])["token"]
        new_password = token_hex(32)
        change = {"current_password_hash": self.password_hash, "new_password_hash": new_password}
        self.auth("password/change", {**change, "current_password_hash": token_hex(32)}, status=400)
        pending, _ = self.auth("password/change", change, status=202)
        self.auth("me")
        self.auth("login", self.credentials(new_password), status=401)
        code = registration_code(self.login_hash + "@example.invalid", subject="Confirm your MicroTube password change")
        fields = {**json.loads(pending), "code": code}
        self.auth("password/change/verify", {**fields, "code": f"{(int(code) + 1) % 1_000_000:06d}"}, status=400)
        self.auth("password/change/verify", fields)
        for token in (first, second):
            self.auth("refresh", {}, status=401, headers={"Authorization": f"Bearer {token}"})
        self.auth("login", self.credentials(), status=401)
        self.auth("login", self.credentials(new_password))

    def test_password_reset_requires_a_verified_address(self):
        self.register()
        self.users_sql("UPDATE users SET email_verified = FALSE WHERE login_hash = :'login_hash';")
        self.auth("password/change", {"current_password_hash": self.password_hash, "new_password_hash": token_hex(32)},
                  status=400)
        self.opener = client()
        for email in (self.login_hash + "@example.invalid", "missing-" + token_hex(8) + "@example.invalid"):
            body, headers = self.auth("password/reset", {"email": email}, status=202)
            self.assertRegex(json.loads(body)["verification_id"], r"^[a-f0-9]{32}$")
            self.assertNotIn("Set-Cookie", headers)
        query = "SELECT count(*) FROM pending_email_verifications WHERE login_hash = :'login_hash' AND purpose = 'reset';"
        self.assertEqual(self.users_sql(query), "0")

    def test_password_reset_consumes_the_code_and_revokes_sessions(self):
        old_session = json.loads(self.register()[0])["token"]
        self.opener = client()
        email = self.login_hash + "@example.invalid"
        body, _ = self.auth("password/reset", {"email": email.upper()}, status=202)
        deadline = monotonic() + 10
        while (code := registration_code(email, subject="Reset your MicroTube password")) is None and monotonic() < deadline:
            sleep(0.1)
        self.assertIsNotNone(code)
        replacement = token_hex(32)
        fields = {**json.loads(body), "code": code, "new_password_hash": replacement}
        self.auth("password/reset/verify", {**fields, "code": f"{(int(code) + 1) % 1_000_000:06d}"}, status=400)
        _, headers = self.auth("password/reset/verify", fields)
        self.assertNotIn("Set-Cookie", headers)
        self.auth("password/reset/verify", fields, status=400)
        self.auth("me", status=401)
        self.auth("me", status=401, headers={"Authorization": f"Bearer {old_session}"})
        self.auth("login", self.credentials(), status=401)
        self.auth("login", self.credentials(replacement))

    def test_email_changes_only_after_owner_confirms_code(self):
        self.register()
        email = token_hex(8) + "@example.invalid"
        data = {"email": email.upper(), "current_password_hash": self.password_hash}
        self.auth("email/change", {**data, "current_password_hash": token_hex(32)}, status=400)
        pending, _ = self.auth("email/change", data, status=202)
        self.assertEqual(self.users_sql("SELECT email FROM users WHERE login_hash = :'login_hash';"),
                         self.login_hash + "@example.invalid")

        code = registration_code(email)
        fields = {**json.loads(pending), "code": code}
        other = account()
        request(other, "auth", "/api/auth/email/change/verify", data=urlencode(fields).encode(), status=400)
        self.auth("email/change/verify", {**fields, "code": f"{(int(code) + 1) % 1_000_000:06d}"}, status=400)
        self.auth("email/change/verify", fields)
        self.auth("email/change/verify", fields, status=400)
        query = "SELECT email FROM users WHERE login_hash = :'login_hash' AND email_verified;"
        self.assertEqual(self.users_sql(query), email)


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clip = make_clip(2)

    def test_upload_requires_a_session(self):
        request(client(), "upload", "/api/upload/upload", data=b"", status=401)
        request(client(), "upload", "/api/upload/part?kind=video&offset=0", data=b"part",
                headers={"Idempotency-Key": token_hex(16)}, status=401)

    def test_upload_persists_owner_duration_and_tag_order(self):
        opener = account()
        body, _ = request(opener, "auth", "/api/auth/me")
        title = "Upload " + token_hex(4)
        first, second = ("tag-" + token_hex(4) for _ in range(2))
        result = upload(opener, title, self.clip, tags=f"{first}  {second} {first}")
        self.assertEqual(result["owner_hash"], json.loads(body)["login_hash"])
        self.assertNotIn("description", result)
        self.assertEqual(result["size"], len(self.clip))
        self.assertAlmostEqual(result["duration_seconds"], 2, places=2)
        self.assertTrue(result["stored"])
        self.assertEqual(result["tag_ids"][0], result["tag_ids"][2])
        self.assertNotEqual(result["tag_ids"][0], result["tag_ids"][1])
        body, _ = request(client(), "main", f"/api/video/metadata?id={result['id']}")
        metadata = json.loads(body)
        self.assertEqual(metadata["tags"], [first, second, first])
        self.assertEqual(metadata["title"], title)
        self.assertEqual(metadata["duration_seconds"], result["duration_seconds"])

    def test_idempotency_key_is_scoped_to_owner(self):
        opener = account()
        key = token_hex(16)
        result = upload(opener, "Original upload", self.clip, tags="original", key=key)
        repeated = upload(opener, "Retried upload", self.clip, tags="retry", key=key)
        self.assertEqual(repeated, result)
        other = upload(account(), "Another owner's upload", self.clip, key=key)
        self.assertNotEqual(other["id"], result["id"])

    def test_upload_resumes_at_the_stored_offset(self):
        opener = account()
        other = account()
        key = {"Idempotency-Key": token_hex(16)}
        split = len(self.clip) // 2
        first, rest = self.clip[:split], self.clip[split:]

        def part(client, offset, data):
            body, _ = request(client, "upload", f"/api/upload/part?kind=video&offset={offset}",
                              data=data, headers=key)
            return json.loads(body)["offset"]

        def finish(client, status=200):
            data = urlencode({"title": "Resumed upload", "filename": "resumed.mp4", "size": len(self.clip)}).encode()
            body, _ = request(client, "upload", "/api/upload/upload", data=data, headers=key, status=status)
            return json.loads(body)

        self.assertEqual(part(opener, 0, first), split)
        self.assertEqual(part(opener, 0, first), split)
        self.assertEqual(part(opener, split + 1, rest), split)
        self.assertEqual(part(other, split, rest), 0)
        finish(opener, status=409)
        finish(other, status=409)
        self.assertEqual(part(opener, split, rest), len(self.clip))

        result = finish(opener)
        self.assertEqual(finish(opener), result)
        self.assertEqual(result["filename"], "resumed.mp4")
        body, _ = request(client(), "main", f"/api/video/videos?id={result['id']}")
        self.assertEqual(body, self.clip)

    def test_parallel_parts_are_resumable_and_require_complete_coverage(self):
        opener = account()
        key = {"Idempotency-Key": token_hex(16)}
        size = len(self.clip)
        split = size // 2
        first, last = self.clip[:split], self.clip[split:]

        def part(offset, data, status=200, declared_size=size):
            path = f"/api/upload/parts?offset={offset}&size={declared_size}"
            body, _ = request(opener, "upload", path, data=data, headers=key, status=status)
            return json.loads(body)

        def finish(client, status=200):
            form = urlencode({"title": "Parallel upload", "filename": "parallel.mp4", "size": size})
            body, _ = request(client, "upload", "/api/upload/upload", data=form.encode(), headers=key, status=status)
            return json.loads(body)

        self.assertEqual(part(split, last), {"offset": size})
        finish(opener, status=409)
        finish(account(), status=409)
        self.assertEqual(part(split, last[:1]), {"offset": size})
        part(split - 1, last[:2], status=409)
        part(0, first, status=409, declared_size=size + 1)
        request(opener, "upload", "/api/upload/part?kind=video&offset=0", data=first, headers=key, status=409)
        self.assertEqual(part(0, first), {"offset": split})
        result = finish(opener)
        self.assertEqual(finish(opener), result)
        body, _ = request(client(), "main", f"/api/video/videos?id={result['id']}")
        self.assertEqual(body, self.clip)

    def test_upload_normalizes_quicktime_named_mp4(self):
        clip = make_clip(2, "mov")
        self.assertEqual(clip[4:12], b"ftypqt  ")
        result = upload(account(), "QuickTime sent as MP4", clip)
        self.assertTrue(result["stored"])
        self.assertAlmostEqual(result["duration_seconds"], 2, places=2)
        body, headers = request(client(), "main", f"/api/video/videos?id={result['id']}",
                                headers={"Range": "bytes=0-11"}, status=206)
        self.assertEqual(headers.get_content_type(), "video/mp4")
        self.assertEqual(body[4:12], b"ftypisom")

    def test_deferred_upload_accepts_bytes_before_checking_the_format(self):
        opener = account()
        padding = bytes(9 * 1024 * 1024)
        valid = self.clip + pack(">I4s", len(padding) + 8, b"free") + padding
        for data, expected in ((valid, 200), (b"unreadable video", 415)):
            with self.subTest(expected=expected):
                key = {"Idempotency-Key": token_hex(16)}
                body, _ = request(opener, "upload", "/api/upload/part?kind=video&offset=0",
                                  data=data, headers=key)
                self.assertEqual(json.loads(body)["offset"], len(data))
                form = urlencode({"title": "Deferred upload", "defer_processing": "true",
                                  "filename": "video.mp4", "size": len(data)}).encode()
                body, _ = request(opener, "upload", "/api/upload/upload", data=form, headers=key, status=202)
                self.assertEqual(json.loads(body), {"processing": True})
                poll = Request(address("upload") + "/api/upload/status", headers=key)
                deadline = monotonic() + 20
                while True:
                    try:
                        response = opener.open(poll, timeout=5)
                    except HTTPError as error:
                        response = error
                    with response:
                        status = response.status
                        result = json.load(response)
                    if status == 202:
                        self.assertNotIn("idempotency_key", result)
                    if status != 202 or monotonic() >= deadline:
                        break
                    sleep(0.1)
                self.assertEqual(status, expected)
                if status == 200:
                    self.assertNotIn("description", result)
                    body, _ = request(client(), "main", f"/api/video/videos?id={result['id']}")
                    self.assertEqual(body, data)
