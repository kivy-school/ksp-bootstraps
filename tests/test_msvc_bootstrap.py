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

            import hashlib

            main_c = (dist_dir / "main.c").read_text(encoding="utf-8")
            self.assertIn("python313.zip", main_c)
            self.assertIn('PyUnicode_FromString("my_app_demo")', main_c)
            expected_short_hash = hashlib.sha256(b"my_app_demo").hexdigest()[:12]
            full_hash = hashlib.sha256(b"my_app_demo").hexdigest()
            self.assertIn(f'"{expected_short_hash}"', main_c)
            self.assertNotIn(full_hash, main_c)

            rc = (dist_dir / "resources.rc").read_text(encoding="utf-8")
            self.assertIn("101 RCDATA", rc)
            self.assertIn("1 ICON", rc)
            self.assertIn("1 24", rc)
            manifest = (dist_dir / "app.manifest").read_text(encoding="utf-8")
            self.assertIn('level="requireAdministrator"', manifest)
            self.assertIn("<longPathAware", manifest)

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

    def test_prepare_payload_preserves_package_data_docs(self) -> None:
        from ksp_bootstraps.bootstraps.kivy.msvc_build_files import MsvcBuildFiles

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_dir = _seed_fake_env(root, package_name="carboninstaller")
            data_dir = env_dir / "Lib" / "site-packages" / "carboninstaller" / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "LICENSE.rst").write_text("License\n", encoding="utf-8")
            (data_dir / "PRIVACY.md").write_text("Privacy\n", encoding="utf-8")
            (data_dir / "TERMS.md").write_text("Terms\n", encoding="utf-8")
            (data_dir / "docs").mkdir()
            (data_dir / "docs" / "extra.html").write_text("<p>ok</p>", encoding="utf-8")

            dist_dir = root / "project_dist" / "windows"
            dist_dir.mkdir(parents=True, exist_ok=True)
            payload_zip = MsvcBuildFiles.prepare_payload(
                "carboninstaller",
                dist_dir,
                env_dir,
                python_version="3.13.5",
                optimize=False,
                fmt="standalone",
            )
            with zipfile.ZipFile(payload_zip) as zf:
                names = set(zf.namelist())
            self.assertIn("Lib/site-packages/carboninstaller/data/LICENSE.rst", names)
            self.assertIn("Lib/site-packages/carboninstaller/data/PRIVACY.md", names)
            self.assertIn("Lib/site-packages/carboninstaller/data/TERMS.md", names)
            self.assertIn("Lib/site-packages/carboninstaller/data/docs/extra.html", names)

    def test_manifest_non_admin_still_enables_long_paths(self) -> None:
        from ksp_bootstraps.bootstraps.kivy.msvc_build_files import MsvcBuildFiles

        with tempfile.TemporaryDirectory() as tmp:
            dist_dir = Path(tmp)
            MsvcBuildFiles.write_resources_rc(dist_dir, require_admin=False)
            self.assertIn("1 24", (dist_dir / "resources.rc").read_text(encoding="utf-8"))
            manifest = (dist_dir / "app.manifest").read_text(encoding="utf-8")
            self.assertIn('level="asInvoker"', manifest)
            self.assertIn("<longPathAware", manifest)

    def test_prepare_payload_strips_staging_dir_from_pyc(self) -> None:
        import marshal
        import sys
        from unittest import mock

        from ksp_bootstraps.bootstraps.kivy.msvc_build_files import MsvcBuildFiles

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_dir = _seed_fake_env(root)
            dist_dir = root / "project_dist" / "windows"
            dist_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch(
                "ksp_bootstraps.bootstraps.kivy.msvc_build_files.subprocess.check_output",
                return_value=sys.executable,
            ):
                payload_zip = MsvcBuildFiles.prepare_payload(
                    "my_app_demo",
                    dist_dir,
                    env_dir,
                    python_version="3.13.5",
                    optimize=True,
                    fmt="standalone",
                )
            with zipfile.ZipFile(payload_zip) as zf:
                pyc_bytes = zf.read("Lib/site-packages/my_app_demo/__main__.pyc")
            code = marshal.loads(pyc_bytes[16:])
            self.assertNotIn("payload_staging", code.co_filename)
            self.assertEqual(
                code.co_filename, r"Lib\site-packages\my_app_demo\__main__.py"
            )

    def test_write_resources_rc_emits_version_info(self) -> None:
        from ksp_bootstraps.bootstraps.kivy.msvc_build_files import MsvcBuildFiles

        with tempfile.TemporaryDirectory() as tmp:
            dist_dir = Path(tmp)
            MsvcBuildFiles.write_resources_rc(
                dist_dir,
                require_admin=False,
                version_info={
                    "company_name": 'Acme "Labs" \\ Co',
                    "file_description": "Demo\nApp",
                    "file_version": "2.3.4rc1",
                    "internal_name": "demo_app",
                    "legal_copyright": "Copyright (c) Acme",
                    "original_filename": "DemoApp.exe",
                    "product_name": "DemoApp",
                    "product_version": "2.3.4rc1",
                },
            )
            rc = (dist_dir / "resources.rc").read_text(encoding="utf-8")
            self.assertIn("1 VERSIONINFO", rc)
            self.assertIn("FILEVERSION 2,3,4,1", rc)
            self.assertIn("PRODUCTVERSION 2,3,4,1", rc)
            self.assertIn('VALUE "CompanyName", "Acme \\"Labs\\" \\\\ Co"', rc)
            self.assertIn('VALUE "FileDescription", "Demo App"', rc)
            self.assertIn('VALUE "OriginalFilename", "DemoApp.exe"', rc)
            self.assertIn('VALUE "ProductName", "DemoApp"', rc)
            self.assertIn('VALUE "Translation", 0x409, 1200', rc)

    def test_standalone_generate_includes_version_info_from_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_fake_env(root)
            pp = _fake_pyproject()
            pp.tool.kivy_school.windows.publisher = "Kivy School"
            bootstrap = get_bootstrap("kivy", pp, _FakeDelegate(root))
            dist_dir = bootstrap.generate(
                platform="windows", fmt="standalone", variant="debug"
            )
            assert dist_dir is not None
            rc = (dist_dir / "resources.rc").read_text(encoding="utf-8")
            self.assertIn("1 VERSIONINFO", rc)
            self.assertIn("FILEVERSION 1,2,3,0", rc)
            self.assertIn('VALUE "CompanyName", "Kivy School"', rc)
            self.assertIn('VALUE "FileDescription", "Demo Windows app"', rc)
            self.assertIn('VALUE "OriginalFilename", "MyApp.exe"', rc)


if __name__ == "__main__":
    unittest.main()
