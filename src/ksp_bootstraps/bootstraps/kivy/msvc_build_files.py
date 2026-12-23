"""Writes MSVC project files, C bootstraps, and payload zips."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from ...tools import get_uv

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class MsvcBuildError(Exception):
    pass


def _parse_win_version_tuple(version: str) -> tuple[int, int, int, int]:
    """Parse a version string into a 4-part Windows VERSIONINFO numeric tuple."""
    parts = [min(int(p), 65535) for p in re.findall(r"\d+", version)[:4]]
    if not parts:
        return (1, 0, 0, 0)
    while len(parts) < 4:
        parts.append(0)
    return (parts[0], parts[1], parts[2], parts[3])


def _escape_rc_string(value: str) -> str:
    """Escape a string literal for inclusion inside a Win32 .rc file."""
    return (
        value.replace("\r", " ")
        .replace("\n", " ")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .strip()
    )


class MsvcBuildFiles:

    @staticmethod
    def cythonize_app_module(site_packages_dir: Path, package_name: str) -> None:
        """
        Compiles the application's Python source files into Cython extensions (.pyd)
        and removes the original .py and generated .c files to hide the source code.
        """
        app_dir = site_packages_dir / package_name

        if not app_dir.exists():
            print(
                f"[ksproject] App module not found at {app_dir}, skipping Cythonization."
            )
            return

        try:
            import Cython  # noqa: F401
        except ImportError:
            print(
                "[ksproject] Warning: Cython is not installed. Skipping source obfuscation."
            )
            return

        print(
            f"[ksproject] Cythonizing app module '{package_name}'\nObfuscating python source..."
        )

        setup_py_path = site_packages_dir / "setup.py"
        setup_py_content = f"""
import os
from setuptools import setup, Extension
from Cython.Build import cythonize
from pathlib import Path

os.environ["CL"] = "/utf-8"

package_name = "{package_name}"
extensions = []

for p in Path(package_name).rglob('*.py'):
    if p.name not in ('__init__.py', '__main__.py'):
        rel_path = p.as_posix()
        module_name = rel_path.replace('.py', '').replace('/', '.')
        extensions.append(Extension(module_name, [rel_path]))

setup(
    packages=[],
    py_modules=[],
    ext_modules=cythonize(
        extensions,
        compiler_directives={{'language_level': '3', 'always_allow_keywords': True}},
        quiet=True
    )
)
"""
        setup_py_path.write_text(setup_py_content, encoding="utf-8")

        short_temp_dir = Path(tempfile.gettempdir()) / "kspmsvcbuild"
        short_lib_dir = Path(tempfile.gettempdir()) / "kspmsvclib"
        short_temp_dir.mkdir(exist_ok=True)
        short_lib_dir.mkdir(exist_ok=True)

        print("            Building C extensions (this may take a moment)...")
        result = subprocess.run(
            [
                sys.executable,
                "setup.py",
                "build_ext",
                "--inplace",
                "--build-temp",
                str(short_temp_dir),
                "--build-lib",
                str(short_lib_dir),
            ],
            cwd=site_packages_dir,
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            print("[ksproject] Error during Cythonization:")
            print(result.stdout)
            print(result.stderr)
            setup_py_path.unlink(missing_ok=True)
            return

        print("            Cythonization successful. Scrubbing source files...")

        for py_file in app_dir.rglob("*.py"):
            if py_file.name not in ("__init__.py", "__main__.py"):
                py_file.unlink(missing_ok=True)

        for c_file in app_dir.rglob("*.c"):
            c_file.unlink(missing_ok=True)

        setup_py_path.unlink(missing_ok=True)

        build_dir = site_packages_dir / "build"
        if build_dir.exists() and build_dir.is_dir():
            shutil.rmtree(build_dir)

        print("[ksproject] Source code hidden successfully.")

    @staticmethod
    def prepare_payload(
        package_name: str,
        build_dir: Path,
        env_dir: Path,
        python_version: str,
        optimize: bool = True,
        fmt: str = "standalone",
    ) -> Path:
        staging_dir = build_dir / "payload_staging"

        print("[ksproject] Staging files for payload optimization...")
        if staging_dir.exists():
            shutil.rmtree(staging_dir)

        # Copy the entire provisioned --prefix environment
        shutil.copytree(env_dir, staging_dir)

        staged_sp = staging_dir / "Lib" / "site-packages"
        if staged_sp.exists():
            MsvcBuildFiles.cythonize_app_module(staged_sp, package_name)

        if optimize:
            print(
                f"[ksproject] Resolving uv Python {python_version} executable path..."
            )
            try:
                uv = get_uv() or "uv"
                python_exe = subprocess.check_output(
                    [uv, "python", "find", python_version],
                    text=True,
                    creationflags=_CREATE_NO_WINDOW,
                ).strip()

                print(f"[ksproject] Byte-compiling payload using: {python_exe}")

                subprocess.run(
                    [
                        python_exe,
                        "-m",
                        "compileall",
                        "-b",
                        "-o",
                        "2",
                        "-j",
                        "0",
                        "-s",
                        str(staging_dir),
                        "-q",
                        str(staging_dir),
                    ],
                    check=False,
                    creationflags=_CREATE_NO_WINDOW,
                )

            except (subprocess.CalledProcessError, FileNotFoundError):
                print(
                    f"[ksproject] Failed to find Python {python_version} via uv. Skipping optimization."
                )

        print("[ksproject] Stripping junk files and unneeded source code...")
        junk_exts = {
            ".pyi",
            ".c",
            ".cpp",
            ".h",
            ".pyx",
            ".pxd",
            ".md",
            ".rst",
            ".chm",
            ".html",
            ".htm",
        }
        if optimize:
            junk_exts.add(".py")
        junk_dirs = {
            "tests",
            "test",
            "docs",
            "doc",
            "examples",
            "example",
            "tutorials",
            "benchmarks",
            "perf",
            ".mypy_cache",
            ".pytest_cache",
            "__pycache__",
            "unittest",
            "demos",
            "scripts",
        }

        protected_dir = (staged_sp / package_name / "data").resolve()
        for root, dirs, files in os.walk(staging_dir, topdown=False):
            root_path = Path(root).resolve()
            if root_path == protected_dir or protected_dir in root_path.parents:
                continue

            for file in files:
                p = Path(root) / file
                if p.suffix in junk_exts:
                    try:
                        p.unlink()
                    except OSError:
                        pass

            for d in dirs:
                if d.lower() in junk_dirs:
                    p = Path(root) / d
                    try:
                        shutil.rmtree(p)
                    except OSError:
                        pass

        if fmt == "directory":
            # For directory format, we rename staging_dir to env and we're done
            final_env_dir = build_dir / "env"
            if final_env_dir.exists():
                shutil.rmtree(final_env_dir)
            staging_dir.rename(final_env_dir)
            return final_env_dir

        payload_path = build_dir / "payload.zip"
        print("[ksproject] Assembling optimized zip archive...")
        try:
            with zipfile.ZipFile(payload_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for root, _, files in os.walk(staging_dir):
                    for file in files:
                        file_path = Path(root) / file
                        arcname = file_path.relative_to(staging_dir)
                        zf.write(file_path, arcname)
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

        return payload_path

    @staticmethod
    def write_resources_rc(
        build_dir: Path,
        payload_path: Path | None = None,
        icon_path: Path | None = None,
        require_admin: bool = False,
        version_info: dict[str, str] | None = None,
    ) -> None:
        """Writes the MSVC resource script (.rc), UAC/DPI/long-path manifest, and VERSIONINFO."""
        rc_content = ""
        if payload_path and payload_path.is_file():
            rc_content += f'101 RCDATA "{payload_path.absolute().as_posix()}"\n'

        if icon_path and icon_path.exists():
            rc_content += f'1 ICON "{icon_path.absolute().as_posix()}"\n'

        if version_info:
            file_ver_str = str(version_info.get("file_version") or "1.0.0")
            prod_ver_str = str(version_info.get("product_version") or file_ver_str)
            fv = _parse_win_version_tuple(file_ver_str)
            pv = _parse_win_version_tuple(prod_ver_str)
            string_entries = (
                ("CompanyName", str(version_info.get("company_name") or "")),
                ("FileDescription", str(version_info.get("file_description") or "")),
                ("FileVersion", file_ver_str),
                ("InternalName", str(version_info.get("internal_name") or "")),
                ("LegalCopyright", str(version_info.get("legal_copyright") or "")),
                ("OriginalFilename", str(version_info.get("original_filename") or "")),
                ("ProductName", str(version_info.get("product_name") or "")),
                ("ProductVersion", prod_ver_str),
            )
            value_lines = "\n".join(
                f'            VALUE "{key}", "{_escape_rc_string(val)}"'
                for key, val in string_entries
            )
            rc_content += (
                f"\n1 VERSIONINFO\n"
                f"FILEVERSION {fv[0]},{fv[1]},{fv[2]},{fv[3]}\n"
                f"PRODUCTVERSION {pv[0]},{pv[1]},{pv[2]},{pv[3]}\n"
                f"FILEFLAGSMASK 0x3FL\n"
                f"FILEFLAGS 0x0L\n"
                f"FILEOS 0x40004L\n"
                f"FILETYPE 0x1L\n"
                f"FILESUBTYPE 0x0L\n"
                f"BEGIN\n"
                f'    BLOCK "StringFileInfo"\n'
                f"    BEGIN\n"
                f'        BLOCK "040904B0"\n'
                f"        BEGIN\n"
                f"{value_lines}\n"
                f"        END\n"
                f"    END\n"
                f'    BLOCK "VarFileInfo"\n'
                f"    BEGIN\n"
                f'        VALUE "Translation", 0x409, 1200\n'
                f"    END\n"
                f"END\n\n"
            )

        exec_level = "requireAdministrator" if require_admin else "asInvoker"
        manifest_content = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}}"/>
      <supportedOS Id="{{1f676c76-80e1-4239-95bb-83d0f6d0da78}}"/>
      <supportedOS Id="{{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}}"/>
      <supportedOS Id="{{35138b9a-5d96-4fbd-8e2d-a2440225f93a}}"/>
    </application>
  </compatibility>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="{exec_level}" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
      <windowsSettings>
          <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness>
          <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true</dpiAware>
          <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
      </windowsSettings>
  </application>
</assembly>"""
        manifest_path = build_dir / "app.manifest"
        manifest_path.write_text(manifest_content, encoding="utf-8")
        rc_content += f'1 24 "{manifest_path.absolute().as_posix()}"\n'

        (build_dir / "resources.rc").write_text(rc_content, encoding="utf-8")

    @staticmethod
    def write_main_c(build_dir: Path, package_name: str, python_version: str) -> None:
        """Generates the C bootstrap code to extract the payload and initialize Python."""

        py_dll_ver = python_version.replace(".", "")[:3]
        py_zip = f"python{py_dll_ver}.zip"
        package_name_hash = hashlib.sha256(package_name.encode("utf-8")).hexdigest()[:12]

        content = f"""\
#define PY_SSIZE_T_CLEAN
#include <windows.h>
#include <Python.h>
#include <stdio.h>
#include <stdlib.h>

#ifndef KSP_FORMAT_DIRECTORY
void ExtractPayload(const char* zipPath) {{
    HRSRC hRes = FindResource(NULL, MAKEINTRESOURCE(101), RT_RCDATA); 
    if (!hRes) return;
    HGLOBAL hMem = LoadResource(NULL, hRes);
    DWORD size = SizeofResource(NULL, hRes);
    void* data = LockResource(hMem);

    FILE* f = fopen(zipPath, "wb");
    if (f) {{
        fwrite(data, 1, size, f);
        fclose(f);
    }}
}}

void RunCommandSilent(const char* cmd) {{
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_HIDE; // Ensure no window is shown
    ZeroMemory(&pi, sizeof(pi));

    char cmdBuf[2048];
    sprintf_s(cmdBuf, 2048, "cmd.exe /c %s", cmd);

    if (CreateProcessA(NULL, cmdBuf, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi)) {{
        WaitForSingleObject(pi.hProcess, INFINITE);
        CloseHandle(pi.hProcess);
        CloseHandle(pi.hThread);
    }}
}}
#endif

int WINAPI WinMain(HINSTANCE hInstance, HINSTANCE hPrevInstance, LPSTR lpCmdLine, int nCmdShow) {{
    SetProcessDPIAware();

    char extractDir[MAX_PATH];

#ifdef KSP_FORMAT_DIRECTORY
    GetModuleFileNameA(NULL, extractDir, MAX_PATH);
    char *lastSlash = strrchr(extractDir, '\\\\');
    if (lastSlash) {{
        *lastSlash = '\\0';
    }}
    strcat_s(extractDir, MAX_PATH, "\\\\env");
#else
    char tempPath[MAX_PATH];
    GetTempPathA(MAX_PATH, tempPath);

    char zipPath[MAX_PATH];
    sprintf_s(zipPath, MAX_PATH, "%s%s_payload.zip", tempPath, "{package_name}");

    sprintf_s(extractDir, MAX_PATH, "%s%s_env", tempPath, "{package_name_hash}");

    ExtractPayload(zipPath);

    char extractCmd[1024];
    sprintf_s(extractCmd, 1024, "mkdir \\"%s\\" 2>nul & tar -xf \\"%s\\" -C \\"%s\\"", extractDir, zipPath, extractDir);

    RunCommandSilent(extractCmd);
#endif

    wchar_t wExtractDir[MAX_PATH];
    size_t converted_ext;
    mbstowcs_s(&converted_ext, wExtractDir, MAX_PATH, extractDir, _TRUNCATE);

    wchar_t libsDir[MAX_PATH];
    swprintf_s(libsDir, MAX_PATH, L"%hs\\\\Lib\\\\site-packages\\\\libs", extractDir);
    
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS | LOAD_LIBRARY_SEARCH_USER_DIRS);
    
    // Capture the cookies so we can remove them later
    DLL_DIRECTORY_COOKIE extractCookie = AddDllDirectory(wExtractDir); 
    DLL_DIRECTORY_COOKIE libsCookie = AddDllDirectory(libsDir);     

    char pyPath[2048];
    sprintf_s(pyPath, 2048, "%s\\\\{py_zip};%s;%s\\\\Lib\\\\site-packages;%s\\\\Lib\\\\site-packages\\\\{package_name}", extractDir, extractDir, extractDir, extractDir);
    
    wchar_t wPyPath[2048];
    size_t converted;
    mbstowcs_s(&converted, wPyPath, 2048, pyPath, _TRUNCATE);
    Py_SetPath(wPyPath);
    
    // Set Environment Variables Natively
    SetEnvironmentVariableA("KIVY_DEPS_ROOT", extractDir);
    
    char pathEnv[8192];
    if (GetEnvironmentVariableA("PATH", pathEnv, sizeof(pathEnv))) {{
        char newPath[8192];
        sprintf_s(newPath, 8192, "%s;%s", extractDir, pathEnv);
        SetEnvironmentVariableA("PATH", newPath);
    }} else {{
        SetEnvironmentVariableA("PATH", extractDir);
    }}
    
    char tclRoot[MAX_PATH];
    sprintf_s(tclRoot, MAX_PATH, "%s\\\\tcl", extractDir);
    if (GetFileAttributesA(tclRoot) != INVALID_FILE_ATTRIBUTES) {{
        char tclLib[MAX_PATH];
        sprintf_s(tclLib, MAX_PATH, "%s\\\\tcl8.6", tclRoot); // Approximate, you might want to glob natively if it varies
        SetEnvironmentVariableA("TCL_LIBRARY", tclLib);
        
        char tkLib[MAX_PATH];
        sprintf_s(tkLib, MAX_PATH, "%s\\\\tk8.6", tclRoot);
        SetEnvironmentVariableA("TK_LIBRARY", tkLib);
    }}

    Py_Initialize();
    PySys_SetArgvEx(__argc, __wargv, 0);

    char sysSetupCmd[1024];
    sprintf_s(sysSetupCmd, 1024, 
        "import sys, os\\n"
        "sys.prefix = r'''%s'''\\n"
        "sys.exec_prefix = sys.prefix\\n"
        "libs_dir = os.path.join(sys.prefix, 'Lib', 'site-packages', 'libs')\\n"
        "if hasattr(os, 'add_dll_directory') and os.path.exists(libs_dir):\\n"
        "    os.add_dll_directory(libs_dir)\\n", 
        extractDir);
    PyRun_SimpleString(sysSetupCmd);
    
    PyObject *runpy = PyImport_ImportModule("runpy");
    if (!runpy) {{
        MessageBoxA(NULL, "Failed to import runpy module!", "Fatal Error", MB_OK | MB_ICONERROR);
        Py_FinalizeEx();
        return 1;
    }}

    PyObject *func = PyObject_GetAttrString(runpy, "run_module");
    PyObject *args_tuple = PyTuple_Pack(1, PyUnicode_FromString("{package_name}"));
    PyObject *kwargs = Py_BuildValue("{{s:s, s:i}}", "run_name", "__main__", "alter_sys", 1);

    PyObject *result = PyObject_Call(func, args_tuple, kwargs);

    if (!result) {{
        if (PyErr_Occurred()) {{
            PyErr_Print();
        }}
        MessageBoxA(NULL, "The Python application crashed! Build in debug mode to see the console trace.", "Fatal Error", MB_OK | MB_ICONERROR);
    }} else {{
        Py_DECREF(result);
    }}

    Py_DECREF(args_tuple);
    Py_DECREF(kwargs);
    Py_DECREF(func);
    Py_DECREF(runpy);

    Py_FinalizeEx();

    if (extractCookie) {{
        RemoveDllDirectory(extractCookie);
    }}
    if (libsCookie) {{
        RemoveDllDirectory(libsCookie);
    }}

    return 0;
}}

int main(int argc, char** argv) {{
    return WinMain(GetModuleHandle(NULL), NULL, GetCommandLineA(), SW_SHOWDEFAULT);
}}
"""
        (build_dir / "main.c").write_text(content, encoding="utf-8")

    @staticmethod
    def write_uninstall_c(build_dir: Path, app_name: str) -> Path:
        """Generates a standalone Win32 C uninstaller that reads uninstall.dat."""
        safe_app_name = app_name.replace("\\", "\\\\").replace('"', '\\"')
        content = f"""\
#define _CRT_SECURE_NO_WARNINGS
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

static void TrimLineA(char* line) {{
    size_t len = strlen(line);
    while (len > 0 && (line[len - 1] == '\\r' || line[len - 1] == '\\n' || line[len - 1] == ' ' || line[len - 1] == '\\t')) {{
        line[--len] = '\\0';
    }}
}}

static int Utf8ToWide(const char* src, wchar_t* dst, int dstChars) {{
    if (!src || dstChars <= 0) return 0;
    return MultiByteToWideChar(CP_UTF8, 0, src, -1, dst, dstChars);
}}

static void StripTrailingSlash(wchar_t* path) {{
    size_t len = wcslen(path);
    while (len > 3 && (path[len - 1] == L'\\\\' || path[len - 1] == L'/')) {{
        path[--len] = L'\\0';
    }}
}}

static BOOL IsSafeInstallDir(const wchar_t* dir) {{
    if (!dir) return FALSE;
    size_t len = wcslen(dir);
    if (len < 4) return FALSE;
    /* Must not be a drive root like C:\\ */
    if (len == 3 && dir[1] == L':' && (dir[2] == L'\\\\' || dir[2] == L'/')) return FALSE;
    /* Reject bare UNC roots or relative paths */
    if (!(dir[1] == L':' && (dir[2] == L'\\\\' || dir[2] == L'/'))) return FALSE;
    return TRUE;
}}

static HKEY ParseHive(const wchar_t* name) {{
    if (_wcsicmp(name, L"HKLM") == 0 || _wcsicmp(name, L"HKEY_LOCAL_MACHINE") == 0) return HKEY_LOCAL_MACHINE;
    if (_wcsicmp(name, L"HKCU") == 0 || _wcsicmp(name, L"HKEY_CURRENT_USER") == 0) return HKEY_CURRENT_USER;
    if (_wcsicmp(name, L"HKCR") == 0 || _wcsicmp(name, L"HKEY_CLASSES_ROOT") == 0) return HKEY_CLASSES_ROOT;
    if (_wcsicmp(name, L"HKU") == 0 || _wcsicmp(name, L"HKEY_USERS") == 0) return HKEY_USERS;
    return NULL;
}}

static void DeleteRegistryEntry(const wchar_t* spec) {{
    const wchar_t* slash = wcschr(spec, L'\\\\');
    if (!slash) return;
    wchar_t hiveName[64];
    size_t hiveLen = (size_t)(slash - spec);
    if (hiveLen == 0 || hiveLen >= 64) return;
    wcsncpy_s(hiveName, 64, spec, hiveLen);
    hiveName[hiveLen] = L'\\0';
    HKEY hive = ParseHive(hiveName);
    if (!hive) return;
    const wchar_t* subkey = slash + 1;
    if (!subkey[0]) return;
    RegDeleteTreeW(hive, subkey);
}}

static BOOL HasSilentFlag(void) {{
    int argc = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return FALSE;
    BOOL silent = FALSE;
    for (int i = 1; i < argc; ++i) {{
        if (_wcsicmp(argv[i], L"/S") == 0 || _wcsicmp(argv[i], L"--silent") == 0) {{
            silent = TRUE;
            break;
        }}
    }}
    LocalFree(argv);
    return silent;
}}

int WINAPI WinMain(HINSTANCE hInstance, HINSTANCE hPrevInstance, LPSTR lpCmdLine, int nCmdShow) {{
    (void)hInstance;
    (void)hPrevInstance;
    (void)lpCmdLine;
    (void)nCmdShow;

    BOOL silent = HasSilentFlag();

    wchar_t exePath[MAX_PATH];
    if (!GetModuleFileNameW(NULL, exePath, MAX_PATH)) return 1;

    wchar_t exeDir[MAX_PATH];
    wcscpy_s(exeDir, MAX_PATH, exePath);
    wchar_t* lastSlash = wcsrchr(exeDir, L'\\\\');
    if (!lastSlash) return 1;
    *lastSlash = L'\\0';
    StripTrailingSlash(exeDir);

    wchar_t datPath[MAX_PATH];
    swprintf_s(datPath, MAX_PATH, L"%s\\\\uninstall.dat", exeDir);

    FILE* fp = _wfopen(datPath, L"rb");
    if (!fp) {{
        if (!silent) {{
            MessageBoxW(
                NULL,
                L"Could not find uninstall.dat next to uninstall.exe.",
                L"{safe_app_name} Uninstall",
                MB_OK | MB_ICONERROR
            );
        }}
        return 1;
    }}

    /* First pass: read APP and DIR for confirmation prompt */
    wchar_t appName[256] = L"{safe_app_name}";
    wchar_t installDir[MAX_PATH] = L"";
    char line[4096];

    while (fgets(line, sizeof(line), fp)) {{
        TrimLineA(line);
        if (strncmp(line, "APP=", 4) == 0) {{
            Utf8ToWide(line + 4, appName, 256);
        }} else if (strncmp(line, "DIR=", 4) == 0) {{
            Utf8ToWide(line + 4, installDir, MAX_PATH);
            StripTrailingSlash(installDir);
        }}
    }}

    if (!installDir[0]) {{
        wcscpy_s(installDir, MAX_PATH, exeDir);
    }}

    wchar_t title[320];
    swprintf_s(title, 320, L"%s Uninstall", appName);

    if (!silent) {{
        wchar_t prompt[512];
        swprintf_s(prompt, 512, L"Are you sure you want to completely remove %s and its shortcuts?", appName);
        if (MessageBoxW(NULL, prompt, title, MB_YESNO | MB_ICONQUESTION) != IDYES) {{
            fclose(fp);
            return 0;
        }}
    }}

    /* Second pass: remove shortcuts (FILE=) and registry trees (REG=) */
    fseek(fp, 0, SEEK_SET);
    while (fgets(line, sizeof(line), fp)) {{
        TrimLineA(line);
        wchar_t val[2048];
        if (strncmp(line, "FILE=", 5) == 0) {{
            if (Utf8ToWide(line + 5, val, 2048) > 0 && val[0]) {{
                DeleteFileW(val);
            }}
        }} else if (strncmp(line, "REG=", 4) == 0) {{
            if (Utf8ToWide(line + 4, val, 2048) > 0 && val[0]) {{
                DeleteRegistryEntry(val);
            }}
        }}
    }}
    fclose(fp);

    DeleteFileW(datPath);

    if (!silent) {{
        wchar_t doneMsg[512];
        swprintf_s(doneMsg, 512, L"%s has been uninstalled.", appName);
        MessageBoxW(NULL, doneMsg, title, MB_OK | MB_ICONINFORMATION);
    }}

    /* Schedule self-removal of the install directory after this process exits */
    if (IsSafeInstallDir(installDir) && _wcsicmp(exeDir, installDir) == 0) {{
        wchar_t tempDir[MAX_PATH];
        if (!GetTempPathW(MAX_PATH, tempDir)) {{
            wcscpy_s(tempDir, MAX_PATH, L"C:\\\\");
        }}
        SetCurrentDirectoryW(tempDir);

        wchar_t cmdBuf[2048];
        swprintf_s(
            cmdBuf,
            2048,
            L"cmd.exe /c \\"ping -n 3 127.0.0.1 >nul & rmdir /s /q \\"%s\\"\\"",
            installDir
        );

        STARTUPINFOW si;
        PROCESS_INFORMATION pi;
        ZeroMemory(&si, sizeof(si));
        si.cb = sizeof(si);
        si.dwFlags = STARTF_USESHOWWINDOW;
        si.wShowWindow = SW_HIDE;
        ZeroMemory(&pi, sizeof(pi));

        if (CreateProcessW(NULL, cmdBuf, NULL, NULL, FALSE, CREATE_NO_WINDOW | DETACHED_PROCESS, NULL, tempDir, &si, &pi)) {{
            CloseHandle(pi.hProcess);
            CloseHandle(pi.hThread);
        }}
    }}

    return 0;
}}
"""
        out_path = build_dir / "uninstall.c"
        out_path.write_text(content, encoding="utf-8")
        return out_path

