"""技能安装（install_skill）的单元测试。

覆盖：本地目录、zip（单/多技能）、tar.gz、zip-slip 与符号链接拒绝、
URL（raw SKILL.md）、覆盖前归档、require_approval 落草稿、启用/禁用、
卸载归档、allow_network / allow_local_path / allowed_hosts 闸门、
frontmatter name 重写，以及 Git 仓库安装。
"""
from __future__ import annotations

import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from plugins.skills import installer
from plugins.skills.manager import SkillManager

SKILL_TEXT = """---
name: {name}
description: {desc}
---

# {name}

按手册做事。
"""

INSTALL_DEFAULTS = {
    "enabled": True,
    "allow_network": True,
    "allow_git": True,
    "allow_local_path": True,
    "allowed_hosts": [],
    "max_bytes": 5_000_000,
    "max_files": 200,
    "overwrite": False,
    "require_approval": False,
    "auto_enable": True,
    "timeout": 30,
}


def make_skill(directory: Path, name: str = "", description: str = "demo") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        SKILL_TEXT.format(name=name or directory.name, desc=description),
        encoding="utf-8",
    )
    return directory


class SkillsInstallTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manager = self._make_manager()

    def tearDown(self):
        self._tmp.cleanup()

    def _make_manager(self, **overrides) -> SkillManager:
        base = self.root / "data"
        paths = {
            "base": base,
            "skills": base / "skills",
            "drafts": base / "state" / "skill-drafts",
            "archive": base / "state" / "skill-archive",
            "state": base / "state",
        }
        config = {"install": dict(INSTALL_DEFAULTS), "draft_ttl_days": 30}
        config["install"].update(overrides)
        return SkillManager(paths, config)

    # --------------------------------------------------------------- 本地来源

    def test_install_local_directory_rewrites_frontmatter_name(self):
        src = make_skill(self.root / "pkg" / "my-skill",
                         name="Pretty Name", description="来自本地目录")
        result = self.manager.install(str(src))
        self.assertTrue(result["success"], result)
        self.assertEqual([item["id"] for item in result["installed"]], ["my-skill"])

        record = self.manager.get("my-skill")
        self.assertIsNotNone(record)
        self.assertEqual(record["name"], "my-skill")
        self.assertEqual(record["description"], "来自本地目录")
        self.assertTrue(record["valid"], "frontmatter name 必须被重写为目录名")
        self.assertIn("name: my-skill",
                      Path(record["path"]).read_text(encoding="utf-8"))

    def test_install_zip_with_multiple_skills(self):
        archive = self.root / "bundle.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            for name in ("alpha", "beta"):
                zf.writestr(f"{name}/SKILL.md",
                            SKILL_TEXT.format(name=name, desc=name))
        result = self.manager.install(str(archive))
        self.assertTrue(result["success"], result)
        self.assertEqual(sorted(i["id"] for i in result["installed"]),
                         ["alpha", "beta"])
        self.assertEqual({s["id"] for s in self.manager.list_skills()},
                         {"alpha", "beta"})

    def test_install_zip_with_root_skill_md(self):
        archive = self.root / "root-skill.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("SKILL.md",
                        SKILL_TEXT.format(name="rooted", desc="单技能包"))
        result = self.manager.install(str(archive))
        self.assertTrue(result["success"], result)
        self.assertEqual(result["installed"][0]["id"], "rooted")

    def test_install_tar_gz(self):
        src = make_skill(self.root / "tarsrc" / "tarball-skill")
        archive = self.root / "skill.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            tf.add(src, arcname="tarball-skill")
        manager = self._make_manager()
        result = manager.install(str(archive))
        self.assertTrue(result["success"], result)
        self.assertEqual(result["installed"][0]["id"], "tarball-skill")

    def test_subdir_selects_nested_skill(self):
        src = make_skill(self.root / "repo" / "skills" / "nested")
        result = self.manager.install(str(self.root / "repo"), subdir="skills/nested")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["installed"][0]["id"], "nested")
        self.assertIsNotNone(self.manager.get("nested"))
        self.assertEqual(len(self.manager.list_skills()), 1)

    # ------------------------------------------------------------------ 安全

    def test_zip_slip_is_rejected(self):
        archive = self.root / "evil.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../evil.txt", "pwned")
            zf.writestr("ok/SKILL.md",
                        SKILL_TEXT.format(name="ok", desc="ok"))
        result = self.manager.install(str(archive))
        self.assertFalse(result["success"])
        self.assertIn("越界", result["error"])
        self.assertFalse((self.root / "evil.txt").exists())
        self.assertFalse((self.root / "data" / "evil.txt").exists())

    def test_zip_symlink_is_rejected(self):
        archive = self.root / "link.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            info = zipfile.ZipInfo("link")
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc/passwd")
        with self.assertRaises(installer.InstallError):
            installer.safe_extract_zip(archive, self.root / "out")

    def test_archive_size_limit(self):
        manager = self._make_manager(max_bytes=64)
        archive = self.root / "big.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("big/SKILL.md", "x" * 4096)
        result = manager.install(str(archive))
        self.assertFalse(result["success"])
        self.assertIn("上限", result["error"])

    # ------------------------------------------------------------- 开关闸门

    def test_network_can_be_disabled(self):
        manager = self._make_manager(allow_network=False)
        result = manager.install("https://example.com/SKILL.md")
        self.assertFalse(result["success"])
        self.assertIn("allow_network", result["error"])

    def test_local_path_can_be_disabled(self):
        manager = self._make_manager(allow_local_path=False)
        src = make_skill(self.root / "local" / "blocked")
        result = manager.install(str(src))
        self.assertFalse(result["success"])
        self.assertIn("allow_local_path", result["error"])

    def test_host_whitelist_blocks_unknown_host(self):
        manager = self._make_manager(allowed_hosts=["example.com"])
        result = manager.install("https://evil.test/SKILL.md")
        self.assertFalse(result["success"])
        self.assertIn("白名单", result["error"])

    def test_install_disabled(self):
        manager = self._make_manager(enabled=False)
        src = make_skill(self.root / "off" / "off-skill")
        result = manager.install(str(src))
        self.assertFalse(result["success"])
        self.assertIn("install.enabled", result["error"])

    # ---------------------------------------------------------- 覆盖 / 状态

    def test_overwrite_requires_flag_and_archives_old_copy(self):
        first = make_skill(self.root / "src1" / "demo", description="v1")
        self.assertTrue(self.manager.install(str(first))["success"])
        second = make_skill(self.root / "src2" / "demo", description="v2")

        failed = self.manager.install(str(second))
        self.assertFalse(failed["success"])
        self.assertIn("overwrite", failed["error"])
        self.assertEqual(self.manager.get("demo")["description"], "v1")

        ok = self.manager.install(str(second), overwrite=True)
        self.assertTrue(ok["success"], ok)
        self.assertEqual(self.manager.get("demo")["description"], "v2")
        backups = [p for p in self.manager.archive_dir.iterdir() if p.is_dir()]
        self.assertEqual(len(backups), 1)

    def test_install_respects_auto_enable_and_set_enabled(self):
        src = make_skill(self.root / "s" / "toggle")
        result = self.manager.install(str(src), enable=False)
        self.assertTrue(result["success"], result)
        self.assertFalse(self.manager.get("toggle")["enabled"])
        self.assertTrue(self.manager.set_enabled("toggle", True)["success"])
        self.assertTrue(self.manager.get("toggle")["enabled"])

    def test_uninstall_archives_by_default(self):
        src = make_skill(self.root / "s" / "bye")
        self.assertTrue(self.manager.install(str(src))["success"])
        self.manager._installs["bye"] = {"id": "bye", "source": str(src)}
        result = self.manager.uninstall("bye")
        self.assertTrue(result["success"], result)
        self.assertIsNone(self.manager.get("bye"))
        self.assertTrue(Path(result["archived"]).is_dir())
        self.assertNotIn("bye", self.manager.list_installs())

    def test_uninstall_without_backup(self):
        src = make_skill(self.root / "s" / "gone")
        self.assertTrue(self.manager.install(str(src))["success"])
        result = self.manager.uninstall("gone", backup=False)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["archived"], "")
        self.assertFalse((self.root / "data" / "skills" / "gone").exists())

    def test_require_approval_lands_in_drafts(self):
        manager = self._make_manager(require_approval=True)
        src = make_skill(self.root / "s" / "pending")
        result = manager.install(str(src))
        self.assertTrue(result["success"], result)
        self.assertTrue(result["installed"][0]["draft"])
        self.assertIsNone(manager.get("pending"))
        self.assertEqual(len(manager.list_drafts()), 1)
        self.assertTrue(manager.publish_draft("pending")["success"])
        self.assertIsNotNone(manager.get("pending"))

    # -------------------------------------------------------------------- URL

    def test_install_from_url(self):
        webroot = self.root / "webroot"
        webroot.mkdir()
        (webroot / "SKILL.md").write_text(
            SKILL_TEXT.format(name="remote-skill", desc="from web"),
            encoding="utf-8")
        handler = partial(SimpleHTTPRequestHandler, directory=str(webroot))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{httpd.server_address[1]}/SKILL.md"
            result = self.manager.install(url)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(2)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["installed"][0]["id"], "remote-skill")
        self.assertIn("http://127.0.0.1",
                      self.manager.list_installs()["remote-skill"]["url"])

    # -------------------------------------------------------------------- Git

    @unittest.skipUnless(shutil.which("git"), "需要 git 命令")
    def test_install_from_git_repository(self):
        repo = self.root / "repo"
        make_skill(repo / "git-skill", description="from git")
        commands = [
            ["git", "init", "-q"],
            ["git", "add", "."],
            ["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
             "commit", "-qm", "init"],
        ]
        for cmd in commands:
            subprocess.run(cmd, cwd=str(repo), check=True,
                           capture_output=True, text=True)
        result = self.manager.install(str(repo), kind="git")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["installed"][0]["id"], "git-skill")
        self.assertEqual(self.manager.list_installs()["git-skill"]["kind"], "git")


class InstallerHelperTest(unittest.TestCase):
    def test_detect_kind(self):
        self.assertEqual(installer.detect_kind("https://x/a.zip"), "zip")
        self.assertEqual(installer.detect_kind("https://x/a.tar.gz"), "tar")
        self.assertEqual(installer.detect_kind("https://x/a/SKILL.md"), "md")
        self.assertEqual(installer.detect_kind("https://x/a"), "url")
        self.assertEqual(installer.detect_kind("git@github.com:a/b.git"), "git")
        self.assertEqual(installer.detect_kind("https://x/a.git"), "git")

    def test_rewrite_name_without_frontmatter_is_noop(self):
        text = "# hello\n"
        self.assertEqual(installer.rewrite_skill_name(text, "demo"), text)

    def test_rewrite_name_inserts_missing_field(self):
        text = "---\ndescription: d\n---\n\nbody\n"
        out = installer.rewrite_skill_name(text, "demo")
        self.assertIn("name: demo", out)
        self.assertIn("description: d", out)

    def test_guess_id(self):
        self.assertEqual(installer.guess_id("https://x/a/SKILL.md"), "a")
        self.assertEqual(installer.guess_id("https://x/skill-pack.zip"), "skill-pack")
        self.assertEqual(installer.guess_id("https://x/SKILL.md"), "")


if __name__ == "__main__":
    unittest.main()
