import re
import subprocess
import sys
import tarfile
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from platform import machine
from tempfile import TemporaryDirectory
from urllib.request import urlopen

VERSION = "0.28.2"
CHECKSUMS = {
    "linux-x64": "9573bb2233aab0f9ea7647d5cca9726113cc1768de61d66b17267f4db84488f6",
    "linux-arm64": "a96dbfa41d3ef5dbd1ef22b1c10d5187be9267e86093a870f06402a7ec931596",
    "darwin-x64": "abb6a7a895aaf2cc0df36fecc3bf0042479ffec51a643a056d54e9109f27db55",
    "darwin-arm64": "1980cde09749094452b20d36ff267585ccb3f72749c7bc97291cd9996ccf5a2a",
}
INLINE_SCRIPT = re.compile(r"<script>(.*?)</script>", re.DOTALL)


def fetch_esbuild(path):
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(machine(), machine())
    package = f"{sys.platform}-{arch}"
    if package not in CHECKSUMS:
        raise RuntimeError(f"Unsupported esbuild platform: {package}")
    url = f"https://registry.npmjs.org/@esbuild/{package}/-/{package}-{VERSION}.tgz"
    with urlopen(url, timeout=40) as response:
        archive = response.read()
    if sha256(archive).hexdigest() != CHECKSUMS[package]:
        raise RuntimeError("Unexpected esbuild package checksum")
    with tarfile.open(fileobj=BytesIO(archive), mode="r:gz") as tar:
        with tar.extractfile("package/bin/esbuild") as binary:
            path.write_bytes(binary.read())
    path.chmod(0o700)


def minify(binary, source, path):
    return subprocess.run(
        [str(binary), "--loader=js", "--minify", "--format=iife", "--target=es2020",
         f"--sourcefile={path}"],
        input=source, text=True, encoding="utf-8", stdout=subprocess.PIPE, check=True,
    ).stdout.rstrip()


def build(root, binary):
    # Only process the copied build directory. External script tags stay intact.
    for path in root.rglob("*.js"):
        path.write_text(minify(binary, path.read_text(encoding="utf-8"), path), encoding="utf-8")
    for path in root.rglob("*.html"):
        html = path.read_text(encoding="utf-8")
        result = INLINE_SCRIPT.sub(
            lambda match: f"<script>{minify(binary, match[1], path)}</script>", html,
        )
        if result != html:
            path.write_text(result, encoding="utf-8")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        binary = Path(directory) / "esbuild"
        fetch_esbuild(binary)
        build(Path(sys.argv[1]), binary)
