import asyncio
import os
import secrets
import time
from contextlib import asynccontextmanager, closing, suppress
from threading import Lock, Thread
from uuid import UUID

import psycopg2
import uvicorn
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from microtube_auth import COOKIE_NAME, bearer, check_origin, user_token
from microtube_services import database_options
from rate_limit import limit_attempt, limit_ip_attempt, prune_attempts
from registration_email import CODE_TTL_MINUTES, code_digest, send_code, send_email

TOKEN_TTL = int(os.getenv("AUTH_TOKEN_TTL_SECONDS", "3600"))
if TOKEN_TTL <= 0:
    raise ValueError("AUTH_TOKEN_TTL_SECONDS must be positive")
tokens = {}
session_versions = {}
session_time = time.monotonic
if os.getenv("MICROTUBE_MODAL_APP"):
    import modal
    tokens = modal.Dict.from_name("microtube-sessions", create_if_missing=True)
    session_versions = modal.Dict.from_name("microtube-session-versions", create_if_missing=True)
    session_time = time.time
token_lock = Lock()
HANDLE = r"^@?[A-Za-z0-9_]{3,40}$"
EMAIL = r"^[^\s@\x00]+@[^\s@\x00]+\.[^\s@\x00]+$"
PROFILE_COLUMNS = "channel_id::text, handle, display_name, bio"
ARGON2ID_PREFIX = "$argon2id$"
password_hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1, type=Type.ID)
# Bound memory used by password hashing in each auth worker.
password_lock = Lock()


def prune_expired():
    prune_attempts()
    if isinstance(tokens, dict):
        with token_lock:
            now = session_time()
            for token in [key for key, session in tokens.items() if session["expires_at"] <= now]:
                del tokens[token]


async def cleanup():
    while True:
        await asyncio.sleep(60)
        await run_in_threadpool(prune_expired)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(cleanup())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(lifespan=lifespan, dependencies=[Depends(check_origin)])
internal = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class Credentials(BaseModel):
    login_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    password_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class Registration(Credentials):
    handle: str | None = Field(default=None, pattern=HANDLE)
    email: str = Field(max_length=254, pattern=EMAIL)


class EmailCode(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")


class RegistrationCode(EmailCode):
    registration_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class VerificationCode(EmailCode):
    verification_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class EmailChange(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL)
    current_password_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class PasswordChange(BaseModel):
    current_password_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    new_password_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class PasswordResetRequest(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL)


class PasswordReset(VerificationCode):
    new_password_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class Profile(BaseModel):
    handle: str = Field(pattern=HANDLE)
    name: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=500)


def profile(row):
    id, handle, name, description = row
    return {"id": id, "handle": handle, "name": name or handle, "description": description}


def connect():
    return psycopg2.connect(
        database="users", **database_options("users"),
        user=os.getenv("POSTGRES_USER", "admin"),
        password=os.environ["POSTGRES_PASSWORD"], connect_timeout=5,
    )


def hash_password(password_digest):
    with password_lock:
        return password_hasher.hash(password_digest)


def password_matches(password_digest, stored_hash):
    if not stored_hash.startswith(ARGON2ID_PREFIX):
        return secrets.compare_digest(password_digest.encode(), stored_hash.encode())
    with password_lock:
        try:
            return password_hasher.verify(stored_hash, password_digest)
        except (InvalidHashError, VerificationError):
            return False


def session_user(token, *, renew=False):
    if token is None:
        return None
    with token_lock:
        session = tokens.get(token)
        now = session_time()
        if (session is not None and session["expires_at"] > now
                and session.get("version") == session_versions.get(session["login_hash"])):
            if renew:
                tokens[token] = {**session, "expires_at": now + TOKEN_TTL}
            return session["login_hash"]
        tokens.pop(token, None)
    return None


def set_session_cookie(response, token):
    response.set_cookie(
        COOKIE_NAME, token, max_age=TOKEN_TTL, httponly=True, samesite="strict",
        secure=os.getenv("AUTH_COOKIE_SECURE", "false").lower() == "true",
    )
    response.headers["Cache-Control"] = "no-store"


def start_session(login_hash, response):
    token = secrets.token_urlsafe(32)
    with token_lock:
        tokens[token] = {"login_hash": login_hash, "expires_at": session_time() + TOKEN_TTL,
                         "version": session_versions.get(login_hash)}
    set_session_cookie(response, token)
    return {"token": token, "expires_in": TOKEN_TTL}


@app.get("/health")
def health():
    return {"status": "ok"}


def prepare_email_code(email, *, rate_limit="register_email"):
    if not os.getenv("GMAIL_ADDRESS", "").strip() or not os.getenv("GMAIL_APP_PASSWORD", "").strip():
        raise HTTPException(503, "Email verification is unavailable.")
    limit_attempt(rate_limit, code_digest("email", email))
    return secrets.token_hex(16), f"{secrets.randbelow(1_000_000):06d}"


def save_email_code(cursor, verification_id, code, login_hash, email, purpose, *, password_hash=None, handle=None):
    cursor.execute(
        "INSERT INTO pending_email_verifications "
        "(id, login_hash, purpose, password_hash, handle, email, code_digest, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, clock_timestamp() + make_interval(mins => %s))",
        (verification_id, login_hash, purpose, password_hash, handle, email,
         code_digest(verification_id, code), CODE_TTL_MINUTES),
    )


def consume_email_code(request, cursor, verification_id, code, purpose, login_hash=None):
    submitted = code_digest(verification_id, code)
    cursor.execute(
        "SELECT login_hash, password_hash, handle, email, code_digest "
        "FROM pending_email_verifications WHERE id = %s AND purpose = %s "
        "AND (%s IS NULL OR login_hash = %s) AND expires_at > clock_timestamp() "
        "AND attempts_left > 0 FOR UPDATE", (verification_id, purpose, login_hash, login_hash),
    )
    row = cursor.fetchone()
    if row is not None:
        if secrets.compare_digest(row[4], submitted):
            cursor.execute("DELETE FROM pending_email_verifications WHERE id = %s", (verification_id,))
            return row[:4]
        cursor.execute("UPDATE pending_email_verifications SET attempts_left = attempts_left - 1 WHERE id = %s",
                       (verification_id,))
        request.state.auth_db_write = True
    return None


@app.post("/auth/register", status_code=202)
def register(request: Request, response: Response, data: Registration = Form()):
    email = data.email.lower()
    limit_ip_attempt("register_ip", request)
    limit_attempt("register", data.login_hash)
    registration_id, code = prepare_email_code(email)
    handle = (data.handle or "user_" + secrets.token_hex(8)).removeprefix("@").lower()
    with closing(connect()) as connection, connection, connection.cursor() as cursor:
        cursor.execute("SELECT login_hash FROM users WHERE login_hash = %s OR handle = %s",
                       (data.login_hash, handle))
        existing = cursor.fetchall()
        if existing:
            if (data.login_hash,) in existing:
                raise HTTPException(409, "Username already exists")
            raise HTTPException(409, "This channel handle is already taken.")
        cursor.execute("DELETE FROM pending_email_verifications WHERE expires_at <= clock_timestamp()")
        save_email_code(cursor, registration_id, code, data.login_hash, email, "register",
                        password_hash=hash_password(data.password_hash), handle=handle)
    send_code(email, code)
    response.headers["Cache-Control"] = "no-store"
    return {"registration_id": registration_id}


@app.post("/auth/register/verify", status_code=201)
def verify_registration(request: Request, response: Response, data: RegistrationCode = Form()):
    limit_ip_attempt("register_ip", request)
    try:
        with closing(connect()) as connection, connection, connection.cursor() as cursor:
            row = consume_email_code(request, cursor, data.registration_id, data.code, "register")
            if row is not None:
                cursor.execute(
                    "INSERT INTO users (login_hash, password_hash, handle, email, email_verified) "
                    "VALUES (%s, %s, %s, %s, TRUE)", row,
                )
                return start_session(row[0], response)
    except psycopg2.errors.UniqueViolation as error:
        if error.diag.constraint_name == "users_handle_idx":
            raise HTTPException(409, "This channel handle is already taken.") from error
        if error.diag.constraint_name == "users_email_idx":
            raise HTTPException(409, "This email is already registered.") from error
        raise HTTPException(409, "Username already exists") from error
    raise HTTPException(400, "Invalid or expired code. Go back to request a new one.")


@app.post("/auth/login")
def login(request: Request, response: Response, data: Credentials = Form()):
    limit_ip_attempt("login_ip", request)
    limit_attempt("login", data.login_hash)
    with closing(connect()) as connection, connection, connection.cursor() as cursor:
        # Serialize credential checks and session issuance with password changes.
        cursor.execute("SELECT password_hash FROM users WHERE login_hash = %s FOR UPDATE", (data.login_hash,))
        row = cursor.fetchone()
        stored_hash = row[0] if row else "0" * 64
        if not password_matches(data.password_hash, stored_hash) or row is None:
            raise HTTPException(401, "not logged in", headers={"WWW-Authenticate": "Bearer"})
        if not stored_hash.startswith(ARGON2ID_PREFIX):
            cursor.execute("UPDATE users SET password_hash = %s WHERE login_hash = %s",
                           (hash_password(data.password_hash), data.login_hash))
        return start_session(data.login_hash, response)


def limit_password_check(request, token):
    limit_ip_attempt("login_ip", request)
    login_hash = me(token)["login_hash"]
    limit_attempt("login", login_hash)
    return login_hash


def lock_account(cursor, login_hash, token):
    cursor.execute("SELECT password_hash, email, email_verified FROM users WHERE login_hash = %s FOR UPDATE", (login_hash,))
    row = cursor.fetchone()
    if row is None or session_user(token) != login_hash:
        raise HTTPException(401, "not logged in")
    return row


def update_password(cursor, login_hash, password_hash):
    cursor.execute("UPDATE users SET password_hash = %s WHERE login_hash = %s",
                   (password_hash, login_hash))
    cursor.execute("DELETE FROM pending_email_verifications "
                   "WHERE login_hash = %s AND purpose IN ('change', 'password_change', 'reset')",
                   (login_hash,))
    # Revoke sessions before releasing the credential row lock.
    with token_lock:
        session_versions[login_hash] = secrets.token_hex(16)


@app.post("/auth/password/change", status_code=202)
def change_password(request: Request, response: Response, data: PasswordChange = Form(), token=Depends(user_token)):
    login_hash = limit_password_check(request, token)
    with closing(connect()) as connection, connection, connection.cursor() as cursor:
        current_hash, email, verified = lock_account(cursor, login_hash, token)
        if not password_matches(data.current_password_hash, current_hash):
            raise HTTPException(400, "Incorrect current password.")
        if not verified or not email:
            raise HTTPException(400, "Verify your email before changing your password.")
        verification_id, code = prepare_email_code(email)
        cursor.execute("DELETE FROM pending_email_verifications WHERE purpose = 'password_change' AND login_hash = %s",
                       (login_hash,))
        save_email_code(cursor, verification_id, code, login_hash, email, "password_change",
                        password_hash=hash_password(data.new_password_hash))
    send_code(email, code, subject="Confirm your MicroTube password change")
    response.headers["Cache-Control"] = "no-store"
    return {"verification_id": verification_id}


@app.post("/auth/password/change/verify")
def verify_password_change(request: Request, response: Response, data: VerificationCode = Form(), token=Depends(user_token)):
    limit_ip_attempt("password_code_ip", request)
    login_hash = me(token)["login_hash"]
    with closing(connect()) as connection, connection, connection.cursor() as cursor:
        _, email, verified = lock_account(cursor, login_hash, token)
        if verified:
            row = consume_email_code(request, cursor, data.verification_id, data.code, "password_change", login_hash)
            if row is not None and row[3] == email:
                update_password(cursor, login_hash, row[1])
                return logout(response, token)
    raise HTTPException(400, "Invalid or expired code. Go back to request a new one.")


@app.post("/auth/password/reset", status_code=202)
def request_password_reset(request: Request, response: Response, background: BackgroundTasks,
                           data: PasswordResetRequest = Form()):
    limit_ip_attempt("password_code_ip", request)
    email = data.email.lower()
    verification_id, code = prepare_email_code(email, rate_limit="reset_email")
    with closing(connect()) as connection, connection, connection.cursor() as cursor:
        cursor.execute(
            "WITH account AS (SELECT login_hash, email FROM users WHERE email = %s AND email_verified FOR UPDATE), "
            "expired AS (DELETE FROM pending_email_verifications p USING account "
            "WHERE p.login_hash = account.login_hash AND p.purpose = 'reset' AND p.expires_at <= clock_timestamp()) "
            "INSERT INTO pending_email_verifications (id, login_hash, purpose, email, code_digest, expires_at) "
            "SELECT %s, login_hash, 'reset', email, %s, clock_timestamp() + make_interval(mins => %s) "
            "FROM account RETURNING id",
            (email, verification_id, code_digest(verification_id, code), CODE_TTL_MINUTES),
        )
        issued = cursor.fetchone() is not None
    if issued:
        # SMTP latency should not reveal whether the address has a verified account.
        background.add_task(send_email, email, "Reset your MicroTube password",
                            f"Your MicroTube reset code is {code}. It expires in {CODE_TTL_MINUTES} minutes.\n\n"
                            "If you did not request a reset, you can ignore this email.")
    response.headers["Cache-Control"] = "no-store"
    return {"verification_id": verification_id}


@app.post("/auth/password/reset/verify")
def reset_password(request: Request, response: Response, background: BackgroundTasks, data: PasswordReset = Form()):
    limit_ip_attempt("password_code_ip", request)
    with closing(connect()) as connection, connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT u.login_hash, u.email FROM users u JOIN pending_email_verifications p "
            "ON p.login_hash = u.login_hash AND p.email = u.email "
            "WHERE p.id = %s AND p.purpose = 'reset' AND u.email_verified FOR UPDATE OF u", (data.verification_id,),
        )
        account = cursor.fetchone()
        if account is not None:
            login_hash, email = account
            if consume_email_code(request, cursor, data.verification_id, data.code, "reset", login_hash):
                update_password(cursor, login_hash, hash_password(data.new_password_hash))
                background.add_task(send_email, email, "Your MicroTube password was reset",
                                    "Your MicroTube password was reset. If you did not make this change, "
                                    "request a new password reset and check your email account's security.")
                response.headers["Cache-Control"] = "no-store"
                return {"password_reset": True}
    raise HTTPException(400, "Invalid or expired code. Go back to request a new one.")


@app.post("/auth/email/change", status_code=202)
def change_email(request: Request, response: Response, data: EmailChange = Form(), token=Depends(user_token)):
    login_hash = limit_password_check(request, token)
    email = data.email.lower()
    with closing(connect()) as connection, connection, connection.cursor() as cursor:
        current_hash, _, _ = lock_account(cursor, login_hash, token)
        if not password_matches(data.current_password_hash, current_hash):
            raise HTTPException(400, "Incorrect current password.")
        verification_id, code = prepare_email_code(email)
        cursor.execute("DELETE FROM pending_email_verifications WHERE purpose = 'change' AND login_hash = %s",
                       (login_hash,))
        save_email_code(cursor, verification_id, code, login_hash, email, "change")
    send_code(email, code)
    response.headers["Cache-Control"] = "no-store"
    return {"verification_id": verification_id}


@app.post("/auth/email/change/verify")
def verify_email_change(request: Request, response: Response, data: VerificationCode = Form(), token=Depends(user_token)):
    limit_ip_attempt("register_ip", request)
    login_hash = me(token)["login_hash"]
    try:
        with closing(connect()) as connection, connection, connection.cursor() as cursor:
            lock_account(cursor, login_hash, token)
            row = consume_email_code(request, cursor, data.verification_id, data.code, "change", login_hash)
            if row is not None:
                cursor.execute("UPDATE users SET email = %s, email_verified = TRUE WHERE login_hash = %s",
                               (row[3], login_hash))
                cursor.execute("DELETE FROM pending_email_verifications "
                               "WHERE login_hash = %s AND purpose IN ('password_change', 'reset')",
                               (login_hash,))
                response.headers["Cache-Control"] = "no-store"
                return {"email_verified": True}
    except psycopg2.errors.UniqueViolation as error:
        raise HTTPException(409, "This email is already registered.") from error
    raise HTTPException(400, "Invalid or expired code. Go back to request a new one.")


@app.get("/auth/me")
def me(token=Depends(user_token)):
    login_hash = session_user(token)
    if login_hash is None:
        raise HTTPException(401, "not logged in", headers={"WWW-Authenticate": "Bearer"})
    return {"login_hash": login_hash}


@app.post("/auth/refresh")
def refresh_session(response: Response, token=Depends(user_token)):
    if session_user(token, renew=True) is None:
        raise HTTPException(401, "not logged in", headers={"WWW-Authenticate": "Bearer"})
    set_session_cookie(response, token)
    return {"expires_in": TOKEN_TTL}


@app.get("/auth/channels")
def search_channels(q: str = Query(pattern=r"^@?[A-Za-z0-9_]{1,40}$")):
    with closing(connect()) as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT handle, display_name FROM users WHERE starts_with(handle, %s) ORDER BY handle LIMIT 24",
            (q.removeprefix("@").lower(),),
        )
        return [{"handle": handle, "name": name or handle} for handle, name in cursor.fetchall()]


@app.post("/auth/channel")
def edit_channel(data: Profile = Form(), token=Depends(user_token)):
    login_hash = me(token)["login_hash"]
    try:
        with closing(connect()) as connection, connection, connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE users SET handle = %s, display_name = %s, bio = %s "
                f"WHERE login_hash = %s RETURNING {PROFILE_COLUMNS}",
                (data.handle.removeprefix("@").lower(), data.name.strip(), data.description.strip(), login_hash),
            )
            row = cursor.fetchone()
            if row is None:
                raise HTTPException(404, "Channel not found")
            return profile(row)
    except psycopg2.errors.UniqueViolation as error:
        raise HTTPException(409, "This channel handle is already taken.") from error


@internal.get("/channels")
def profiles(id: UUID | None = None, owner: list[str] = Query(default=[]),
             handle: str | None = Query(default=None, pattern=r"^[a-z0-9_]{3,40}$")):
    with closing(connect()) as connection, connection.cursor() as cursor:
        cursor.execute(
            f"SELECT login_hash, {PROFILE_COLUMNS} FROM users "
            "WHERE channel_id = %s OR login_hash = ANY(%s) OR handle = %s",
            (str(id) if id else None, owner, handle),
        )
        return {row[0]: profile(row[1:]) for row in cursor.fetchall()}


@app.post("/auth/logout")
def logout(response: Response, token=Depends(user_token)):
    if token is not None:
        with token_lock:
            tokens.pop(token, None)
    response.delete_cookie(COOKIE_NAME, httponly=True, samesite="strict")
    return {"logged_in": False}


@internal.get("/check")
def check(token=Depends(bearer)):
    return session_user(token.credentials if token else None) is not None


@internal.get("/user")
def user(token=Depends(bearer)):
    return session_user(token.credentials if token else None)


if __name__ == "__main__":
    # Both listeners share the same token dictionary in one process.
    Thread(target=uvicorn.run, args=(internal,), kwargs={"host": "0.0.0.0", "port": 3034}, daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=3033, proxy_headers=False)
