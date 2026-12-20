"""Unit tests for the Windows / MSVC Kivy bootstrap."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from ksp_bootstraps.bootstrap import MsvcProjectDelegate
from ksp_bootstraps.bootstraps import get_bootstrap
from ksp_bootstraps.platforms import WindowsArm64Platform, WindowsX86_64Platform


class _FakeDelegate:
    def __init__(self, working_dir: Path, py_version: str = "3.13.5") -> None:
        self.working_dir = working_dir
        self.py_version = py_version

    def install_cpython(self) -> Path:
        env_dir = self.working_dir / "project_dist" / "windows" / "windows_env"
        env_dir.mkdir(parents=True, exist_ok=True)
        return env_dir


def _fake_pyproject(
    name: str = "My-App.Demo",
    app_name: str = "MyApp",
    require_admin: bool = False,
    include_files: list[tuple[str, list[str]]] | None = None,
) -> SimpleNamespace:
    windows = SimpleNamespace(
        icon=None,
        python_version="3.13.5",
        require_admin=require_admin,
        include_files=include_files or [],
        pre_build=None,
        post_build=None,
        byte_compile_python=False,
        include_tkinter=False,
    )
    kivy_school = SimpleNamespace(
        app_name=app_name,
        android=None,
        apple=None,
        windows=windows,
    )
    return SimpleNamespace(
        project=SimpleNamespace(name=name),
        tool=SimpleNamespace(kivy_school=kivy_school),
        data={
            "project": {
                "name": name,
                "version": "1.2.3",
                "description": "Demo Windows app",
                "authors": [{"name": "Tester"}],
            }
        },
    )


def _seed_fake_env(working_dir: Path, package_name: str = "my_app_demo") -> Path:
    env_dir = working_dir / "project_dist" / "windows" / "windows_env"
    pkg_dir = env_dir / "Lib" / "site-packages" / package_name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "__main__.py").write_text("print('hi')\n", encoding="utf-8")
    (env_dir / "Lib" / "site-packages" / "helper.dll").write_bytes(b"dll")
    return env_dir


class TestMsvcBootstrap(unittest.TestCase):
    def test_windows_platforms(self) -> None:
        x64 = WindowsX86_64Platform("/proj")
        self.assertEqual(x64.sdk_platform, "windows")
        self.assertEqual(x64.pip_platform, "x86_64-pc-windows-msvc")
        self.assertEqual(x64.site_packages, "/proj/project_dist/windows/site_packages/windows")

        arm = WindowsArm64Platform("/proj")
        self.assertEqual(arm.pip_platform, "aarch64-pc-windows-msvc")
        self.assertEqual(arm.pip_arch, "arm64")

    def test_delegate_protocol_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            delegate = _FakeDelegate(Path(tmp))
            self.assertIsInstance(delegate, MsvcProjectDelegate)

    def test_standalone_generate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_fake_env(root)
            extra = root / "asset.txt"
            extra.write_text("hello", encoding="utf-8")

            pp = _fake_pyproject(
                require_admin=True,
                include_files=[("assets", ["asset.txt"])],
            )
            delegate = _FakeDelegate(root)
            bootstrap = get_bootstrap("kivy", pp, delegate)
            dist_dir = bootstrap.generate(
                platform="windows", fmt="standalone", variant="debug"
            )

            self.assertEqual(dist_dir, root / "project_dist" / "windows")
            assert dist_dir is not None
            self.assertTrue((dist_dir / "main.c").is_file())
            self.assertTrue((dist_dir / "resources.rc").is_file())
            self.assertTrue((dist_dir / "app.manifest").is_file())
            self.assertTrue((dist_dir / "payload.zip").is_file())
            self.assertFalse((dist_dir / "payload_staging").exists())
            self.assertTrue((dist_dir / "assets" / "asset.txt").is_file())

            main_c = (dist_dir / "main.c").read_text(encoding="utf-8")
            self.assertIn("python313.zip", main_c)
            self.assertIn('PyUnicode_FromString("my_app_demo")', main_c)

            rc = (dist_dir / "resources.rc").read_text(encoding="utf-8")
            self.assertIn("101 RCDATA", rc)
            self.assertIn("1 ICON", rc)
            self.assertIn("1 24", rc)

            from ksp_bootstraps.bootstraps.kivy.msvc_build_files import MsvcBuildFiles

            uninst_c = MsvcBuildFiles.write_uninstall_c(dist_dir, "MyApp")
            self.assertTrue(uninst_c.is_file())
            self.assertIn("RegDeleteTreeW", uninst_c.read_text(encoding="utf-8"))

            with zipfile.ZipFile(dist_dir / "payload.zip") as zf:
                names = set(zf.namelist())
            self.assertIn("Lib/site-packages/libs/helper.dll", names)

    def test_directory_generate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_fake_env(root)
            pp = _fake_pyproject()
            bootstrap = get_bootstrap("kivy", pp, _FakeDelegate(root))
            dist_dir = bootstrap.generate(
                platform="windows", fmt="directory", variant="debug"
            )
            assert dist_dir is not None
            self.assertTrue((dist_dir / "env" / "Lib" / "site-packages" / "libs" / "helper.dll").is_file())
            self.assertNotIn("101 RCDATA", (dist_dir / "resources.rc").read_text(encoding="utf-8"))

    def test_payload_generate_writes_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_fake_env(root)
            (root / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
            (root / "PRIVACY.md").write_text("Privacy text\n", encoding="utf-8")
            (root / "TERMS.txt").write_text("Terms text\n", encoding="utf-8")
            pp = _fake_pyproject()
            bootstrap = get_bootstrap("kivy", pp, _FakeDelegate(root))
            dist_dir = bootstrap.generate(
                platform="windows", fmt="payload", variant="debug"
            )
            assert dist_dir is not None
            self.assertTrue((dist_dir / "payload.zip").is_file())
            self.assertFalse((dist_dir / "payload_staging").exists())
            self.assertTrue((dist_dir / "LICENSE").is_file())
            self.assertTrue((dist_dir / "PRIVACY.md").is_file())
            self.assertTrue((dist_dir / "TERMS.txt").is_file())
            meta = (dist_dir / "metadata.toml").read_text(encoding="utf-8")
            self.assertIn('name = "MyApp"', meta)
            self.assertIn('version = "1.2.3"', meta)
            self.assertIn('author = "Tester"', meta)
            self.assertIn('entrypoint = "my_app_demo"', meta)
            self.assertIn('extract_dir = "env"', meta)
            self.assertIn('license_file = "LICENSE"', meta)
            self.assertIn('privacy_file = "PRIVACY.md"', meta)
            self.assertIn('terms_file = "TERMS.txt"', meta)
            self.assertNotIn("101 RCDATA", (dist_dir / "resources.rc").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
