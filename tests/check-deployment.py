import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import Request, urlopen

import modal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy import app

FUNCTIONS = (
    "frontend", "backend-auth", "backend-upload", "backend-video", "backend-text",
    "backend-indexing", "backend-ai-video", "backend-ai-text", "backend-publish-catalog",
)


def check_modal():
    modal.App.lookup(app.name)
    for name in FUNCTIONS:
        function = modal.Function.from_name(app.name, name)
        minimum = function.autoscaler.settings().min_containers or 0
        if function.get_current_stats().num_total_runners < minimum:
            raise RuntimeError(f"{name} is still starting")
    for name in ("users", "videos"):
        connection = modal.Cls.from_name(app.name, "Database")(name=name).ready.remote()
        if not connection.get("host") or not connection.get("port"):
            raise RuntimeError(f"Database {name} is not ready")
    url = modal.Function.from_name(app.name, "frontend").get_web_url()
    if not url or not url.startswith("https://"):
        raise RuntimeError("Modal did not return a public HTTPS URL")
    return url.rstrip("/")


def get(url, content_type, *, final_url=None):
    request = Request(url, headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=20) as response:
        if response.status != 200 or response.headers.get_content_type() != content_type:
            raise RuntimeError(f"Unexpected response from {url}")
        if final_url and response.geturl() != final_url:
            raise RuntimeError(f"Expected {url} to redirect to {final_url}")
        return response.read()


def expected_script_digest():
    with TemporaryDirectory(prefix="microtube-cd-") as directory:
        script = Path(directory) / "app.js"
        copyfile(ROOT / "frontend/main/app/app.js", script)
        subprocess.run([sys.executable, str(ROOT / "frontend/build-js.py"), directory], check=True)
        return sha256(script.read_bytes()).digest()


def check_http(url, expected_digest):
    home = get(url + "/", "text/html")
    for path in ("/", "/auth/", "/monitor/"):
        html = home if path == "/" else get(url + path, "text/html")
        if b"microtube" not in html.lower():
            raise RuntimeError(f"Unexpected HTML at {path}")
        if b'href="/shared/icons/favicon.png"' not in html:
            raise RuntimeError(f"Missing favicon link at {path}")
    get(url + "/upload/", "text/html", final_url=url + "/auth/")
    get(url + "/shared/base.css", "text/css")
    icons = (("/shared/icons/favicon.png", "image/png"), ("/favicon.ico", "image/x-icon"),
             ("/apple-touch-icon.png", "image/png"))
    for path, media_type in icons:
        name = Path(path).name
        if get(url + path, media_type) != (ROOT / "frontend/shared/icons" / name).read_bytes():
            raise RuntimeError(f"The frontend is serving a different {name}")
    get(url + "/.well-known/security.txt", "text/plain")
    get(url + "/humans.txt", "text/plain")
    manifest = json.loads(get(url + "/manifest.webmanifest", "application/manifest+json"))
    if manifest.get("name") != "microtube" or manifest.get("start_url") != "/":
        raise RuntimeError("Unexpected MicroTube web app manifest")
    if f"Sitemap: {url}/sitemap.xml".encode() not in get(url + "/robots.txt", "text/plain"):
        raise RuntimeError("robots.txt does not point to the public sitemap")
    get(url + "/sitemap.xml", "application/xml")
    script = get(url + "/app.js", "text/javascript")
    if sha256(script).digest() != expected_digest:
        raise RuntimeError("The frontend is serving a different app.js")
    for name in ("catalog", "feed"):
        listing = json.loads(get(url + f"/api/video/{name}?limit=1", "application/json"))
        if not isinstance(listing, dict) or not isinstance(listing.get("items"), list):
            raise RuntimeError(f"The {name} returned an invalid response")
        if name == "feed" and listing["items"] and b'class="video-card" href="/?video=' not in home:
            raise RuntimeError("The guest homepage did not render video links in its HTML")
    for name in ("auth-api", "video-api", "text-api"):
        result = json.loads(get(url + "/checks/" + name, "application/json"))
        if result.get("status") != "ok":
            raise RuntimeError(f"{name} is not healthy")
    get(url + "/checks/upload-api", "text/html")


def wait_for(check, timeout):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return check()
        except Exception as error:
            if time.monotonic() >= deadline:
                raise
            print(f"Waiting for deployment: {error}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=int, default=240)
    arguments = parser.parse_args()
    expected_digest = expected_script_digest()
    url = wait_for(check_modal, arguments.timeout)
    print(f"Modal services are ready at {url}", flush=True)
    wait_for(lambda: check_http(url, expected_digest), arguments.timeout)
    print("HTTP deployment checks passed", flush=True)
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write(f"Deployment checks passed. [Open MicroTube]({url}).\n")
