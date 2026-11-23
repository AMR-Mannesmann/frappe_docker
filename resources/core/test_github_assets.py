import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from github_assets import release_url, restore_github_assets


class GitHubAssetsTest(unittest.TestCase):
    def test_locked_custom_app_uses_its_publishing_branch(self):
        state = {"resolution": {"branch": "v1.0.0", "assets_branch": "release/v1"}}

        def run(*args, **kwargs):
            return "git@github.com:example/my-repo.git\n"

        self.assertEqual(
            release_url(Path("."), state, run),
            "https://github.com/example/my-repo/releases/download/assets-release-v1",
        )

    def test_missing_archive_keeps_other_apps_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            bench = Path(directory).resolve()
            states = {
                app: {"resolution": {"commit_hash": commit * 40, "branch": "main"}}
                for app, commit in (
                    ("framework", "a"),
                    ("missing_app", "b"),
                    ("spa_only", "c"),
                )
            }
            registries = {bench / "apps" / app: app for app in states}
            for path in registries:
                path.mkdir(parents=True)

            def run(*command, cwd, capture):
                if command[1] == "config":
                    return f"https://github.com/example/{registries[cwd]}-repo"
                return "main"

            def download(archive, release):
                app, commit = archive.name.removesuffix(".tar.gz").rsplit("-", 1)
                self.assertIn(f"/{app}-repo/releases/download/assets-main", release)
                if app == "missing_app":
                    raise subprocess.CalledProcessError(22, "curl")
                output = (
                    f"{app}/public/dist/base.js"
                    if app == "framework"
                    else f"{app}/public/spa/index.html"
                )
                manifest = {
                    "app": app,
                    "commit": commit,
                    "paths": [output],
                    "assets.json": (
                        {"base.js": f"/assets/{app}/dist/base.js"}
                        if app == "framework"
                        else {}
                    ),
                    "assets-rtl.json": {},
                }
                with tarfile.open(archive, "w:gz") as package:
                    for name, value in (
                        ("manifest.json", json.dumps(manifest)),
                        (output, "asset content"),
                    ):
                        content = value.encode()
                        entry = tarfile.TarInfo(name)
                        entry.size = len(content)
                        package.addfile(entry, io.BytesIO(content))

            with patch("github_assets.download", side_effect=download):
                restored = restore_github_assets(bench, states, run)

            self.assertEqual(restored, ["framework", "spa_only"])
            self.assertFalse(list((bench / "apps/missing_app").iterdir()))
            self.assertTrue(
                (bench / "apps/spa_only/spa_only/public/spa/index.html").is_file()
            )
            self.assertEqual(
                json.loads((bench / "sites/assets/assets.json").read_text()),
                {"base.js": "/assets/framework/dist/base.js"},
            )


if __name__ == "__main__":
    unittest.main()
