import asyncio
import importlib.util
import json
import logging
import os
import re
from hashlib import sha256
from http.cookiejar import CookieJar, DefaultCookiePolicy
from ipaddress import ip_address
from pathlib import Path
import secrets
import subprocess
import sys
from time import monotonic

import modal

ROOT = Path(__file__).resolve().parent if modal.is_local() else Path("/app")
app = modal.App("microtube")
credentials = modal.Secret.from_name("microtube", required_keys=["POSTGRES_PASSWORD", "MICROTUBE_SERVICE_TOKEN"])
media = modal.Volume.from_name("microtube-videos", create_if_missing=True, version=2)
postgres18_volume = os.getenv("MICROTUBE_POSTGRES18_VOLUME")
postgres = modal.Volume.from_name(postgres18_volume or "microtube-postgres",
                                  create_if_missing=not postgres18_volume, version=2)
models = modal.Volume.from_name("microtube-models", create_if_missing=True, version=2)
runtime = (
    modal.Image.from_registry("python:3.13-slim-trixie")
    .pip_install("fastapi", "uvicorn", "python-multipart", "psycopg2-binary", "requests", "httpx", "av")
    .env({"PYTHONPATH": "/app/backend/shared", "POSTGRES_USER": "admin", "AUTH_COOKIE_SECURE": "true",
          "MICROTUBE_MODAL_APP": app.name, "VIDEO_STORAGE_DIR": "/videos"})
)
image = (
    runtime.add_local_dir(ROOT / "backend", "/app/backend", copy=True)
    .add_local_dir(ROOT / "frontend", "/app/frontend", copy=True)
    .add_local_dir(ROOT / "assets", "/app/assets", copy=True)
)
frontend_image = image.run_commands(
    "python /app/frontend/build-js.py /app/frontend",
    "python /app/frontend/main/build-player-assets.py /app/player-assets",
)
auth_image = image.pip_install("argon2-cffi")
upload_worker_image = runtime.apt_install("ffmpeg").add_local_dir(ROOT / "backend", "/app/backend", copy=True)

def cache_model():
    from huggingface_hub import snapshot_download
    snapshot_download("google/embeddinggemma-2")
    models.commit()


gpu_image = (
    runtime.pip_install("torch", "torchvision", index_url="https://download.pytorch.org/whl/cu128")
    .pip_install("transformers", "accelerate", "pillow")
    .run_function(cache_model, volumes={"/root/.cache/huggingface": models})
    .env({"HF_HUB_OFFLINE": "1", "USE_HUB_KERNELS": "0"})
    .add_local_dir(ROOT / "backend", "/app/backend", copy=True)
)
pg_tag = "0.8.7-pg18-trixie" if postgres18_volume else "pg16"
pg_image = modal.Image.from_registry(f"pgvector/pgvector:{pg_tag}", add_python="3.13").entrypoint([]).add_local_dir(
    ROOT / "db", "/app/db", copy=True,
)
if postgres18_volume:
    # Database containers resolve the same named volume when they commit.
    pg_image = pg_image.env({"MICROTUBE_POSTGRES18_VOLUME": postgres18_volume})
cpu = dict(image=image, secrets=[credentials], cpu=0.125, memory=256,
           min_containers=0, max_containers=16, scaledown_window=600, timeout=3600)
upload_worker = {**cpu, "image": upload_worker_image, "cpu": 2, "memory": 4096,
                 "max_containers": 1, "timeout": 86400, "scaledown_window": 60}
gpu = dict(image=gpu_image, secrets=[credentials], gpu=os.getenv("MICROTUBE_GPU", "T4"),
           cpu=2, memory=4096, min_containers=0, max_containers=2, timeout=600, startup_timeout=1200,
           scaledown_window=2, volumes={"/videos": media.with_mount_options(read_only=True),
                                        "/root/.cache/huggingface": models.with_mount_options(read_only=True)})


@app.cls(image=pg_image, secrets=[credentials], volumes={"/data": postgres},
         cpu=0.125, memory=256, min_containers=0, max_containers=1, scaledown_window=600)
class Database:
    name: str = modal.parameter()

    @modal.enter()
    def start(self):
        if self.name not in ("videos", "users"):
            raise ValueError("Unknown database")
        pg18 = os.environ["PG_MAJOR"] == "18"
        migrated_root = Path("/data/pg18")
        if not pg18 and (migrated_root / "migration.json").is_file():
            raise RuntimeError("Set MICROTUBE_POSTGRES18_VOLUME to use the migrated PostgreSQL 18 data")
        data_root = migrated_root if pg18 else Path("/data")
        self.directory = data_root / self.name
        version_file = self.directory / "PG_VERSION"
        if pg18 and (not (data_root / "migration.json").is_file() or
                     not version_file.is_file() or version_file.read_text().strip() != "18"):
            raise RuntimeError("The selected volume must contain a completed PostgreSQL 18 migration")
        self.directory.mkdir(exist_ok=True)
        subprocess.run(["chown", "postgres:postgres", str(self.directory)], check=True)
        self.pg = ["runuser", "-u", "postgres", "--"]
        if not version_file.exists():
            password = Path("/tmp/postgres-password")
            password.write_text(os.environ["POSTGRES_PASSWORD"])
            password.chmod(0o600)
            subprocess.run(["chown", "postgres:postgres", str(password)], check=True)
            try:
                subprocess.run([*self.pg, "initdb", "-D", str(self.directory), "-U", "admin",
                                "--auth-local=trust", "--auth-host=scram-sha-256", f"--pwfile={password}"], check=True)
            finally:
                password.unlink(missing_ok=True)
        self.forwarding = modal.forward(5432, unencrypted=True)
        tunnel = self.forwarding.__enter__()
        self.host, self.port = tunnel.tcp_socket
        key, certificate = "/tmp/server.key", "/tmp/server.crt"
        key_algorithm = "ML-DSA-65" if pg18 else "rsa:2048"
        try:
            ip_address(self.host)
        except ValueError:
            san = "DNS:" + self.host
        else:
            san = "IP:" + self.host
        subprocess.run(["openssl", "req", "-x509", "-newkey", key_algorithm, "-nodes", "-keyout", key,
                        "-out", certificate, "-days", "365", "-subj", "/CN=" + self.host,
                        "-addext", "subjectAltName=" + san],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["chown", "postgres:postgres", key, certificate], check=True)
        Path(key).chmod(0o600)
        (self.directory / "pg_hba.conf").write_text(
            "local all all trust\nhostssl all all all scram-sha-256\nhostnossl all all all reject\n"
        )
        tls_options = " -c ssl_min_protocol_version=TLSv1.3 -c ssl_groups=X25519MLKEM768" if pg18 else ""
        subprocess.run([*self.pg, "pg_ctl", "-D", str(self.directory), "-l", "/tmp/postgres.log", "-w", "start",
                        "-o", f"-c listen_addresses='*' -c shared_buffers=32MB -c max_connections=40 "
                              f"-c ssl=on -c ssl_cert_file={certificate} -c ssl_key_file={key}{tls_options}"], check=True)
        # A rolling release can receive traffic before CD calls migrate().
        self.ensure_schema()

    def ensure_schema(self):
        schemas = sorted((Path("/app/db") / self.name).glob("*.sql"))
        revision = sha256(b"".join(sha256(schema.read_bytes()).digest() for schema in schemas)).hexdigest()
        marker = self.directory / ".microtube-schema"
        if marker.is_file() and marker.read_text() == revision:
            return revision

        exists = subprocess.run([*self.pg, "psql", "-U", "admin", "-At", "-v", f"name={self.name}",
                                 "-v", "ON_ERROR_STOP=1", "postgres"],
                                input="SELECT 1 FROM pg_database WHERE datname = :'name';",
                                check=True, capture_output=True, text=True).stdout.strip()
        if not exists:
            if os.environ["PG_MAJOR"] == "18":
                raise RuntimeError(f"The migrated PostgreSQL 18 cluster is missing the {self.name} database")
            subprocess.run([*self.pg, "createdb", "-U", "admin", self.name], check=True)
        for schema in schemas:
            subprocess.run([*self.pg, "psql", "-U", "admin", "-d", self.name,
                            "-v", "ON_ERROR_STOP=1", "-f", str(schema)], check=True)
        pending = marker.with_suffix(".tmp")
        pending.write_text(revision)
        pending.replace(marker)
        postgres.commit()
        return revision

    @modal.method()
    def migrate(self):
        return self.ensure_schema()

    @modal.method()
    def ready(self):
        options = {"host": self.host, "port": self.port, "certificate": Path("/tmp/server.crt").read_text()}
        if os.environ["PG_MAJOR"] == "18":
            # libpq's SCRAM-PLUS needs a digest associated with the certificate signature.
            options["channel_binding"] = "disable"
        return options

    @modal.method()
    def flush(self):
        postgres.commit()

    @modal.exit()
    def stop(self):
        subprocess.run([*self.pg, "pg_ctl", "-D", str(self.directory), "-m", "fast", "-w", "stop"], check=True)
        postgres.commit()
        self.forwarding.__exit__(None, None, None)


def load_service(name):
    directory = Path("/app/backend") / name / "app"
    sys.path.insert(0, str(directory))
    spec = importlib.util.spec_from_file_location("microtube_backend_" + name.replace("/", "_"), directory / "main.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def upload_failed(call_id):
    try:
        modal.FunctionCall.from_id(call_id).get(timeout=0)
    except (modal.exception.FunctionTimeoutError, modal.exception.OutputExpiredError):
        return True
    except (modal.exception.TimeoutError, modal.exception.ConnectionError, modal.exception.ServiceError):
        return False
    except Exception:
        logging.exception("Upload processing failed on Modal")
        return True
    return False


def serve(name):
    from fastapi import Request
    from fastapi.responses import JSONResponse

    module = load_service(name)
    if name == "auth":
        module.app.mount("/", module.internal)
    if name == "upload":
        module.app.state.submit_upload = backend_upload_process.spawn
        module.app.state.upload_failed = upload_failed
        module.app.state.submit_playback = backend_upload_playback.spawn

    @module.app.middleware("http")
    async def internal_request(request: Request, call_next):
        if not secrets.compare_digest(request.headers.get("X-Microtube-Service", ""), os.environ["MICROTUBE_SERVICE_TOKEN"]):
            return JSONResponse({"detail": "Internal service"}, status_code=403)
        if name == "auth":
            request.state.auth_client_ip = request.headers.get("x-microtube-client-ip")
        request.scope["scheme"] = "https"
        host = request.headers.get("X-Microtube-Host")
        if host:
            request.scope["headers"] = [(key, value) for key, value in request.scope["headers"] if key != b"host"]
            request.scope["headers"].append((b"host", host.encode("ascii")))
        path = request.url.path
        reads_video_files = name == "video" and (
            path in ("/metadata", "/thumbnail") or (path == "/videos" and "id" in request.query_params)
        )
        if reads_video_files or name == "ai/video":
            await media.reload.aio()
        response = await call_next(request)
        if name == "video" and getattr(request.state, "thumbnail_written", False):
            await media.commit.aio()
        if name == "auth" and path == "/auth/refresh":
            return response
        auth_write = name == "auth" and getattr(request.state, "auth_db_write", False)
        feed_write = name == "video" and getattr(request.state, "feed_written", False)
        if auth_write or (response.status_code < 400 and (request.method in ("POST", "DELETE") or feed_write)):
            video_write = path.startswith("/videos/")
            if name == "upload" and not video_write and (path != "/upload" or response.status_code != 200):
                return response
            database = "users" if name == "auth" else "videos"
            await Database(name=database).flush.remote.aio()
            if name == "upload":
                await backend_publish_catalog.spawn.aio()
                if request.method == "POST":
                    await backend_indexing.spawn.aio()
        return response

    return module.app


@app.function(**{**cpu, "image": auth_image, "max_containers": 1, "memory": 128}, name="backend-auth")
@modal.asgi_app()
def backend_auth():
    return serve("auth")


# Prepare the ASGI app before the snapshot. Database connections are opened by handlers.
video_app = serve("video") if not modal.is_local() and os.getenv("MICROTUBE_PRELOAD_VIDEO") else None


@app.function(**cpu, name="backend-video", volumes={"/videos": media},
              enable_memory_snapshot=True, env={"MICROTUBE_PRELOAD_VIDEO": "1"})
@modal.asgi_app()
def backend_video():
    return video_app if video_app is not None else serve("video")


@app.function(**{**cpu, "max_containers": 1, "scaledown_window": 60},
              name="backend-publish-catalog", volumes={"/videos": media}, retries=3)
def backend_publish_catalog():
    from contextlib import closing

    import psycopg2
    from microtube_catalog import publish_catalog
    from microtube_services import database_options

    with closing(psycopg2.connect(database="videos", user=os.environ["POSTGRES_USER"],
                                  password=os.environ["POSTGRES_PASSWORD"], connect_timeout=5,
                                  **database_options("videos"))) as connection, connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('microtube:catalog'))")
        count = publish_catalog(cursor)
        media.commit()
        return count


@app.function(**{**cpu, "max_containers": 1, "memory": 512}, name="backend-upload", volumes={"/videos": media})
@modal.concurrent(max_inputs=16)
@modal.asgi_app()
def backend_upload():
    return serve("upload")


@app.function(**upload_worker, name="backend-upload-process", volumes={"/videos": media}, retries=3)
def backend_upload_process(owner_hash, key):
    def published():
        Database(name="videos").flush.remote()
        backend_publish_catalog.spawn()
        backend_indexing.spawn()

    video_id = load_service("upload").process_upload(owner_hash, key, after_publish=published)
    if video_id:
        backend_upload_playback.spawn(video_id)


@app.function(**upload_worker, name="backend-upload-playback", volumes={"/videos": media}, retries=3)
def backend_upload_playback(video_id):
    load_service("upload").prepare_playback(video_id)


@app.function(**cpu, name="backend-text")
@modal.asgi_app()
def backend_text():
    return serve("text")


@app.function(**gpu, name="backend-ai-video")
@modal.asgi_app()
def backend_ai_video():
    return serve("ai/video")


@app.function(**gpu, name="backend-ai-text")
@modal.asgi_app()
def backend_ai_text():
    return serve("ai/text")


@app.function(**{**cpu, "max_containers": 1}, name="backend-indexing",
              retries=modal.Retries(max_retries=3, initial_delay=10))
def backend_indexing():
    worker = load_service("indexing")
    failed = False
    try:
        for video in worker.watcher():
            try:
                worker.run(video)
            except Exception:
                logging.exception("Indexing failed for %s", video["hash"])
                failed = True
    finally:
        Database(name="videos").flush.remote()
    if failed:
        raise RuntimeError("Some videos could not be indexed")


@app.function(**{**cpu, "image": frontend_image}, name="frontend",
              volumes={"/videos": media.with_mount_options(read_only=True)})
@modal.concurrent(max_inputs=4)
@modal.asgi_app()
def frontend():
    import httpx
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, StreamingResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.background import BackgroundTask
    from microtube_auth import COOKIE_NAME
    from microtube_catalog import public_catalog, render_guest_home
    from microtube_services import service_headers, service_url
    from microtube_storage import playback_path, thumbnail_path

    web = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    # Forward cookies from the current browser request only.
    client = httpx.AsyncClient(timeout=1200, follow_redirects=True,
                               cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())))
    routes = {"8080": "/", "8081": "/monitor/", "8082": "/upload/", "8083": "/auth/"}
    headers_to_skip = {b"connection", b"transfer-encoding", b"keep-alive", b"upgrade"}
    media_lock = asyncio.Lock()
    media_idle = asyncio.Event()
    media_idle.set()
    media_readers = 0
    catalog_loaded_at = monotonic()

    class MediaFile(FileResponse):
        async def __call__(self, scope, receive, send):
            nonlocal media_readers
            path = Path(self.path)
            async with media_lock:
                if not path.is_file():
                    # Let current responses close their files before reloading the Volume.
                    await media_idle.wait()
                    await media.reload.aio()
                    if not path.is_file():
                        raise HTTPException(404)
                media_readers += 1
                media_idle.clear()
            try:
                await super().__call__(scope, receive, send)
            finally:
                media_readers -= 1
                if not media_readers:
                    media_idle.set()

    async def current_catalog():
        nonlocal catalog_loaded_at
        async with media_lock:
            if not media_readers and monotonic() - catalog_loaded_at > 5:
                catalog_loaded_at = monotonic()
                try:
                    await media.reload.aio()
                except (modal.exception.Error, OSError):
                    logging.warning("Could not reload the public catalog volume", exc_info=True)
            return public_catalog()

    async def upstream(request, service, path):
        target = await asyncio.to_thread(service_url, service, "") + path
        headers = {key: value for key, value in request.headers.items() if not key.lower().startswith("modal-")}
        headers.update(service_headers())
        headers.pop("connection", None)
        headers["X-Microtube-Host"] = headers.pop("host")
        if service == "backend-auth":
            headers["x-microtube-client-ip"] = request.client.host if request.client else ""
        try:
            return await client.send(client.build_request(
                request.method, target, params=request.query_params,
                headers=headers, content=None if request.method in ("GET", "HEAD") else request.stream(),
            ), stream=True)
        except httpx.HTTPError as error:
            raise HTTPException(502, "Service unavailable") from error

    async def proxy(request, service, path):
        response = await upstream(request, service, path)
        result = StreamingResponse(response.aiter_raw(), status_code=response.status_code,
                                   background=BackgroundTask(response.aclose))
        result.raw_headers = [(key, value) for key, value in response.headers.raw
                              if key.lower() not in headers_to_skip and not key.lower().startswith(b"modal-")]
        return result

    @web.api_route("/api/{service}/{path:path}", methods=["GET", "HEAD", "POST", "DELETE"])
    async def api(request: Request, service: str, path: str):
        if service not in ("auth", "upload", "video"):
            raise HTTPException(404)
        if service == "auth" and path not in ("register", "register/verify", "password/change", "password/change/verify",
                                             "password/reset", "password/reset/verify", "email/change", "email/change/verify",
                                             "login", "logout", "me", "refresh", "channel", "channels"):
            raise HTTPException(404)
        if service == "video" and path == "thumbnail" and request.method in ("GET", "HEAD"):
            id = request.query_params.get("id")
            catalog = await current_catalog()
            if catalog and id in catalog and request.query_params.get("v") in (None, catalog[id][2]):
                try:
                    preview = thumbnail_path(id)
                    if preview.is_file() and preview.stat().st_size:
                        return MediaFile(preview, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})
                except (OSError, ValueError):
                    pass
        return await proxy(request, "backend-" + service, ("/auth/" if service == "auth" else "/") + path)

    @web.get("/api/search")
    async def search(request: Request):
        return await proxy(request, "backend-text", "/search")

    @web.get("/checks/{name}")
    async def check(request: Request, name: str):
        if name in ("main", "auth-ui", "upload-ui", "monitor"):
            return {"status": "ok"}
        checks = {"auth-api": ("backend-auth", "/health"), "video-api": ("backend-video", "/videos"),
                  "upload-api": ("backend-upload", "/docs"), "text-api": ("backend-text", "/health")}
        if name in ("ai-video", "ai-text"):
            await asyncio.to_thread(service_url, "backend-" + name, "")
            return {"status": "deployed"}
        if name not in checks:
            raise HTTPException(404)
        return await proxy(request, *checks[name])

    web.mount("/shared", StaticFiles(directory="/app/frontend/shared"))
    web.mount("/assets", StaticFiles(directory="/app/assets"))
    web.mount("/vendor", StaticFiles(directory="/app/player-assets"))

    @web.api_route("/hls/{prefix}/{suffix}/{name}", methods=["GET", "HEAD"])
    async def hls(prefix: str, suffix: str, name: str):
        types = {".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4", ".m4s": "video/iso.segment"}
        if len(prefix) != 2 or not re.fullmatch(r"[A-Za-z0-9_-]{8}", prefix + suffix):
            raise HTTPException(404)
        if not re.fullmatch(r"(?:master|720|1080|2160)\.m3u8|(?:720|1080|2160)(?:\.mp4|-(?:init\.mp4|[0-9]+\.m4s))", name):
            raise HTTPException(404)
        path = playback_path(prefix + suffix) / name
        return MediaFile(path, media_type=types[path.suffix], headers={"Cache-Control": "public, max-age=3600"})

    @web.get("/app.js")
    def script():
        return FileResponse("/app/frontend/main/app/app.js", media_type="text/javascript")

    @web.api_route("/favicon.ico", methods=["GET", "HEAD"])
    def favicon():
        return FileResponse(ROOT / "frontend/shared/icons/favicon.ico", media_type="image/x-icon")

    @web.api_route("/apple-touch-icon.png", methods=["GET", "HEAD"])
    def apple_touch_icon():
        return FileResponse(ROOT / "frontend/shared/icons/apple-touch-icon.png", media_type="image/png")

    @web.api_route("/humans.txt", methods=["GET", "HEAD"])
    def humans_txt():
        return FileResponse(ROOT / "frontend/main/app/humans.txt", media_type="text/plain")

    @web.api_route("/manifest.webmanifest", methods=["GET", "HEAD"])
    def manifest():
        return FileResponse(ROOT / "frontend/main/app/manifest.webmanifest", media_type="application/manifest+json")

    @web.api_route("/robots.txt", methods=["GET", "HEAD"])
    def robots(request: Request):
        return PlainTextResponse(f"User-agent: *\nDisallow:\n\nSitemap: {request.base_url}sitemap.xml\n")

    @web.api_route("/sitemap.xml", methods=["GET", "HEAD"])
    async def sitemap(request: Request):
        return await proxy(request, "backend-video", "/sitemap.xml")

    @web.api_route("/.well-known/security.txt", methods=["GET", "HEAD"])
    def security_txt():
        return FileResponse(ROOT / "frontend/main/app/.well-known/security.txt", media_type="text/plain")

    @web.get("/")
    @web.get("/{page}/")
    async def page(request: Request, page: str = "main"):
        if page not in ("main", "auth", "upload", "monitor"):
            raise HTTPException(404)
        headers = {"Cache-Control": "no-cache"}
        if page == "upload":
            session = await upstream(request, "backend-auth", "/auth/me")
            await session.aclose()
            headers["Cache-Control"] = "private, no-store"
            if session.status_code == 401:
                return RedirectResponse(routes["8083"], status_code=302, headers=headers)
            if session.status_code != 200:
                raise HTTPException(503, "Authentication service unavailable")
        html = (Path("/app/frontend") / page / "app/index.html").read_text()
        if (page == "main" and not request.cookies.get(COOKIE_NAME) and not request.headers.get("authorization")
                and not {"video", "channel", "search"}.intersection(request.query_params)):
            catalog = await current_catalog()
            if catalog is not None:
                html = html.replace("<p>Loading…</p>", render_guest_home(catalog), 1)
        config = "<script>window.MICROTUBE_URLS=" + json.dumps(routes) + ";</script>"
        return HTMLResponse(html.replace("<head>", "<head>" + config, 1), headers=headers)

    return web


if __name__ == "__main__":
    try:
        credentials.hydrate()
    except modal.exception.NotFoundError:
        modal.Secret.objects.create("microtube", {"POSTGRES_PASSWORD": secrets.token_urlsafe(32),
                                                  "MICROTUBE_SERVICE_TOKEN": secrets.token_urlsafe(32)})
    subprocess.run([sys.executable, "-m", "modal", "deploy", "--strategy", "rolling",
                    str(Path(__file__).resolve())], check=True)
    database = modal.Cls.from_name(app.name, "Database")
    for name in ("users", "videos"):
        revision = database(name=name).migrate.remote()
        print(f"Database {name} schema ready ({revision[:12]})", flush=True)
    cards = modal.Function.from_name(app.name, "backend-publish-catalog").remote()
    print(f"Published {cards} public video cards", flush=True)
    modal.Function.from_name(app.name, "backend-indexing").spawn()
    print(modal.Function.from_name(app.name, "frontend").get_web_url())
