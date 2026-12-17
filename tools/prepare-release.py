#!/usr/bin/env python3
"""Verify package versions and write the versioned release metadata/notes."""
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
dist = Path(sys.argv[1]).resolve()
version = re.search(r'^VERSION = "([0-9]+\.[0-9]+\.[0-9]+)"$',
                    (root / "src/pynextcloud_sync/__init__.py").read_text(), re.MULTILINE).group(1)
manifest_path = root / "version.json"
manifest = json.loads(manifest_path.read_text())
assert manifest["version"] == version and type(manifest["mandatory"]) is bool
assert manifest["schema_version"] == 1
assert manifest["changelog"] and all(isinstance(c, str) and c.strip() for c in manifest["changelog"])
version_file = dist / f"version-{version}.json"
shutil.copyfile(manifest_path, version_file)
artifacts = [dist / f"pynextcloud-sync_{version}_all.deb",
             dist / f"PyNextCloud-Sync-{version}.zip", version_file]
for path in artifacts:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Missing release artifact: {path.name}")
hashes = "\n".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in artifacts)
notes = (
    f"# PyNextCloud Sync {version}\n\n"
    + manifest["summary"].strip() + "\n\n"
    + "## Changes\n\n" + "\n".join("- " + c for c in manifest["changelog"]) + "\n\n"
    + ("**This update is mandatory.**" if manifest["mandatory"] else "This update is optional.") + "\n\n"
    + "## Validation\n\n"
    + "The GitHub Actions build runs the automated test suite, validates translations, "
      "builds the Debian package and source ZIP, and verifies the package version and contents.\n\n"
    + "## SHA-256\n\n" + "```text\n" + hashes + "\n```\n"
)
(dist / f"PyNextCloud-Sync-{version}-Release.md").write_text(notes, encoding="utf-8")
