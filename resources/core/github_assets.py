"""Restore Pilot-format assets for individual app checkouts."""

import hashlib
import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

ASSET_MAPS = ("assets.json", "assets-rtl.json")


def release_url(checkout, state, run):
    source = run(
        "git", "config", "--get", "remote.upstream.url", cwd=checkout, capture=True
    ).strip()
    if source.startswith("git@github.com:"):
        source = source.removeprefix("git@github.com:")
    else:
        url = urlsplit(source)
        if url.scheme not in {"https", "http", "ssh"} or url.hostname != "github.com":
            return None
        source = url.path
    repo = source.strip("/").removesuffix(".git")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or any(
        part in {".", ".."} for part in repo.split("/")
    ):
        return None

    ref = state["resolution"].get("branch", "")
    branch = state["resolution"].get("assets_branch")
    if not branch:
        branch = run(
            "git", "rev-parse", "--abbrev-ref", "HEAD", cwd=checkout, capture=True
        ).strip()
        if branch == "HEAD":
            branch = (
                ref.removeprefix("refs/heads/")
                if ref.startswith("refs/heads/")
                else None
            )
        if not branch and repo.lower() in {"frappe/frappe", "frappe/erpnext"}:
            branch = "version-16"
    if not branch:
        return None
    tag = quote(f"assets-{branch.replace('/', '-')}", safe="")
    return f"https://github.com/{repo}/releases/download/{tag}"


def download(archive, release):
    checksum = archive.with_suffix(".gz.sha256")
    for path in (checksum, archive):
        subprocess.run(
            [
                "curl",
                "-fsSL",
                "--connect-timeout",
                "10",
                "--max-time",
                "60",
                "--output",
                str(path),
                f"{release}/{path.name}",
            ],
            check=True,
        )
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    expected = checksum.read_text().split(maxsplit=1)
    if not expected or actual != expected[0]:
        raise ValueError(f"Checksum mismatch for {archive.name}")


def unpack(archive, directory, app, commit):
    with tarfile.open(archive, "r:gz") as package:
        manifest_entry = package.getmember("manifest.json")
        if not manifest_entry.isfile():
            raise ValueError(f"Invalid manifest in {archive.name}")
        with package.extractfile(manifest_entry) as stream:
            manifest = json.load(stream)
        if not isinstance(manifest, dict) or (
            manifest.get("app"),
            manifest.get("commit"),
        ) != (app, commit):
            raise ValueError(f"Wrong app or commit in {archive.name}")
        paths = manifest.get("paths")
        if not isinstance(paths, list) or not all(
            isinstance(path, str) for path in paths
        ):
            raise ValueError(f"Missing or invalid output paths in {archive.name}")
        outputs = [PurePosixPath(path) for path in paths]
        roots = (PurePosixPath(app, "public"), PurePosixPath(app, "www"))
        for index, path in enumerate(outputs):
            if ".." in path.parts or not any(root in path.parents for root in roots):
                raise ValueError(f"Unexpected asset output: {path}")
            if any(
                path.is_relative_to(other) or other.is_relative_to(path)
                for other in outputs[:index]
            ):
                raise ValueError(f"Overlapping asset output: {path}")
        seen = set()
        for member in package.getmembers():
            path = PurePosixPath(member.name)
            if (
                path in seen
                or ".." in path.parts
                or not (member.isfile() or member.isdir())
                or (
                    path != PurePosixPath("manifest.json")
                    and not any(path.is_relative_to(output) for output in outputs)
                )
            ):
                raise ValueError(f"Unexpected asset archive entry: {member.name}")
            seen.add(path)
        package.extractall(directory, filter="data")
    return manifest, outputs


def prepare(staging, checkout, state, app, release, maps):
    commit = state["resolution"]["commit_hash"]
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError(f"Invalid Git commit for {app}")
    archive = staging / f"{app}-{commit}.tar.gz"
    download(archive, release)
    extracted = staging / "files"
    manifest, paths = unpack(archive, extracted, app, commit)
    outputs = []
    for path in paths:
        source = extracted / path
        destination = checkout / path
        if (
            not source.exists()
            or destination.exists()
            or destination.resolve() != destination
        ):
            raise ValueError(f"Cannot install asset output: {path}")
        outputs.append((source, destination))

    # Older archives may omit Studio exports. Let the source build handle them.
    if not (extracted / app / "public/app_builds").is_dir() and any(
        path.stem == path.parent.name.replace(" ", "_").replace("-", "_").lower()
        for path in checkout.glob("studio/*/*.json")
    ):
        raise ValueError("Archive has no compiled Studio apps")

    prefix = f"/assets/{app}/"
    for name in ASSET_MAPS:
        entries = manifest.get(name)
        if not isinstance(entries, dict) or not all(
            isinstance(url, str) for url in entries.values()
        ):
            raise ValueError(f"Invalid {name} for {app}")
        if (
            app == "frappe"
            and name == "assets.json"
            and "desk.bundle.js" not in entries
        ):
            raise ValueError("Archive does not contain the Desk bundle")
        if maps[name].keys() & entries.keys():
            raise ValueError(f"Duplicate entry in {name}")
        for url in entries.values():
            if not url.startswith(prefix):
                raise ValueError(f"Unexpected asset URL: {url}")
            path = PurePosixPath(url.removeprefix(prefix))
            if (
                path.is_absolute()
                or ".." in path.parts
                or not (extracted / app / "public" / path).is_file()
            ):
                raise ValueError(f"Missing asset for URL: {url}")
    return outputs, manifest


def restore_github_assets(bench, states, run):
    """Restore valid archives independently and return the app names restored."""
    maps = {name: {} for name in ASSET_MAPS}
    restored = []
    for app, state in states.items():
        checkout = bench / "apps" / app
        with tempfile.TemporaryDirectory(dir=checkout) as temporary:
            try:
                release = release_url(checkout, state, run)
                if not release:
                    continue
                outputs, manifest = prepare(
                    Path(temporary), checkout, state, app, release, maps
                )
            except (
                OSError,
                EOFError,
                KeyError,
                ValueError,
                tarfile.TarError,
                subprocess.CalledProcessError,
            ) as error:
                print(
                    f"GitHub assets unavailable for {app} ({error}). Building from source.",
                    flush=True,
                )
                continue

            for source, destination in outputs:
                destination.parent.mkdir(parents=True, exist_ok=True)
                source.rename(destination)
            for name in ASSET_MAPS:
                maps[name].update(manifest[name])
        restored.append(app)
        print(f"Restored official GitHub release assets for {app}.", flush=True)

    if restored:
        assets = bench / "sites/assets"
        assets.mkdir(parents=True, exist_ok=True)
        for name, entries in maps.items():
            (assets / name).write_text(json.dumps(entries, indent=2) + "\n")
    return restored
