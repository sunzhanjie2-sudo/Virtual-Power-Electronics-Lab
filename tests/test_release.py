"""Publication, retry and content-diff regressions in an isolated workbench tree."""

from pathlib import Path
import shutil
import tempfile
import unittest

from scripts import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / ".build/stage"
        self.package = self.root / ".build/dist/工作台"
        self.code = self.root / "sampling/main.py"
        self.code.parent.mkdir()
        self.code.write_text("v1", encoding="utf-8")
        self.readme = self.root / "README.md"
        self.readme.write_text("文档", encoding="utf-8")
        hashes = release.snapshot(self.root)
        entry = {
            "version": "0.9.8",
            "date": "2026-11-30",
            "baseline": True,
            "notes": ["基线"],
            "files": {"added": [], "modified": [], "removed": []},
            "source_sha256": release.fingerprint(hashes),
        }
        self.original = {"format": 1, "releases": [entry], "snapshot": hashes}
        self.record = self.root / release.HISTORY
        release.write_if_changed(self.record, release.history_text(self.original))

    def prepare(self, bump="patch", notes=()):
        return release.prepare(self.root, self.stage, bump, notes, "2026-12-06")

    def bundle(self):
        target = self.package / "_internal" / release.HISTORY
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.stage / release.HISTORY.name, target)
        return target

    def test_tracks_file_content_addition_modification_deletion_and_ignores_build_outputs(self):
        self.readme.unlink()
        self.code.write_text("v2", encoding="utf-8")
        for name in (
            "示例/单相/采样.cir",
            "tests/test_io.py",
            "scripts/build.ps1",
            "sampling/__pycache__/cache.pyc",
            "_internal/sampling/main.py",
            ".build/work/cache.py",
            "CHANGELOG.md",
            "工作台.exe",
            "我的PCS工程.json",
        ):
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"test")
        entry = self.prepare()["releases"][0]
        self.assertEqual(
            entry["files"],
            {
                "added": ["scripts/build.ps1", "tests/test_io.py", "示例/单相/采样.cir"],
                "modified": ["sampling/main.py"],
                "removed": ["README.md"],
            },
        )
        self.assertIn("修改 sampling/main.py", " ".join(entry["notes"]))
        self.assertEqual(entry["version"], "0.9.9")

    def test_completed_build_publishes_notes_and_unchanged_rebuild_repairs_the_log_without_bumping(self):
        self.code.write_text("v2", encoding="utf-8")
        candidate = self.prepare("minor", ["显示更新记录\n  核对文件属性  "])
        self.assertEqual(release.read_history(self.record), self.original)
        self.assertFalse((self.root / release.CHANGELOG).exists())
        self.assertIn(
            "filevers=(0, 10, 0, 0)", (self.stage / "version_info.txt").read_text(encoding="utf-8")
        )
        self.bundle()
        release.finish(self.root, self.stage, self.package)
        self.assertEqual(release.read_history(self.record), candidate)
        current, baseline = candidate["releases"]
        self.assertEqual(baseline, self.original["releases"][0])
        self.assertEqual(current["notes"], ["显示更新记录", "核对文件属性"])
        changelog = self.root / release.CHANGELOG
        rendered = changelog.read_text(encoding="utf-8")
        self.assertLess(rendered.index("v0.10.0"), rendered.index("v0.9.8"))
        self.assertIn("sampling/main.py", rendered)
        self.assertIn("核对文件属性", rendered)
        self.assertEqual(changelog.read_bytes(), (self.package / release.CHANGELOG).read_bytes())
        self.code.touch()
        changelog.unlink()
        self.assertEqual(self.prepare("major", ["重复构建"]), candidate)
        release.finish(self.root, self.stage, self.package)
        self.assertEqual(changelog.read_text(encoding="utf-8"), rendered)
        self.assertEqual(release.read_history(self.record), candidate)

    def test_failed_stale_and_inconsistent_builds_do_not_publish(self):
        self.code.write_text("v2", encoding="utf-8")
        self.prepare(notes=["改动"])
        with self.assertRaises(FileNotFoundError):
            release.finish(self.root, self.stage, self.package)
        target = self.bundle()
        target.write_text("错误包", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "发行包"):
            release.finish(self.root, self.stage, self.package)
        self.bundle()
        self.code.write_text("v3", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "项目文件已改变"):
            release.finish(self.root, self.stage, self.package)
        self.assertEqual(release.read_history(self.record), self.original)
        self.assertFalse((self.root / release.CHANGELOG).exists())

    def test_semantic_version_increments_and_windows_field_range(self):
        self.assertEqual(release.next_version("0.9.12", "patch"), "0.9.13")
        self.assertEqual(release.next_version("0.9.12", "minor"), "0.10.0")
        self.assertEqual(release.next_version("0.9.12", "major"), "1.0.0")
        for version in ("0.01.0", "v0.1", "1.0.beta", "0.0.65535"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                release.next_version(version, "patch")
