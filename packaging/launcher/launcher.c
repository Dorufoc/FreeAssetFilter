/* SPK-Launcher -- Sopeek discrete-GPU-enforcing tiny launcher.
 *
 * W1 (performance-ceiling-optimization, todo 10): on hybrid-graphics
 * machines the NVIDIA Optimus / AMD PowerXpress driver decides the adapter
 * by scanning the *PE export table* of the process image for
 *   - NvOptimusEnablement = 1
 *   - AmdPowerXpressRequestHighPerformance = 1
 * A ctypes global inside python.exe can never be an export, so the two
 * DWORDs must live in (and be exported from) this launcher EXE. The driver
 * keys off the launcher image; the child python process inherits the
 * high-performance adapter selection.
 *
 * Semantics:
 *   - Zero UI: built with /SUBSYSTEM:WINDOWS, creates no window, spawns
 *     the child with CREATE_NO_WINDOW, never touches GPU/D3D itself.
 *   - Spawns the real app via CreateProcessW (NOT system()/cmd.exe).
 *     Target selection:
 *       1. a sibling `Sopeek.exe` in this EXE's directory or up to
 *          three parent directories (installed layout: launcher lives in
 *          `<install>\_internal\launcher`), so frozen builds work;
 *       2. otherwise `python -m sopeek.app.main` against the
 *          project root (parent dir of this EXE, walked up until
 *          `sopeek/app/main.py` is found) for source runs.
 *     Extra launcher argv are forwarded verbatim to the child.
 *   - Test override: env SPK_LAUNCHER_CMD, when non-empty, is used as the
 *     full child command line instead (lets QA prove exit-code
 *     propagation without booting the GUI).
 *   - Environment passthrough: the caller (sopeek.app.main) sets
 *     SPK_GPU_LAUNCHED=1 and SPK_GPU_PARENT_PID=<caller pid>;
 *     CreateProcessW with lpEnvironment=NULL inherits this process's
 *     environment unchanged, so the child receives both.
 *   - Waits (WaitForSingleObject) and propagates the child exit code.
 *
 * Build (MSVC, from repo root):
 *   launcher\\build_launcher.ps1
 * or directly:
 *   cl launcher\\launcher.c launcher\\launcher.def /O2 /nologo ^
 *      /Fe:launcher\\SPK-Launcher.exe /link /SUBSYSTEM:WINDOWS
 *
 * Verify:
 *   dumpbin /exports launcher\\SPK-Launcher.exe   (must list BOTH names)
 */

#define WIN32_LEAN_AND_MEAN
#ifndef UNICODE
#define UNICODE
#endif
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <string.h>

/* ---- W1 GPU exports (PE export table of this EXE image) ---- */
__declspec(dllexport) DWORD NvOptimusEnablement = 1;
__declspec(dllexport) DWORD AmdPowerXpressRequestHighPerformance = 1;

/* Keep the exports referenced so no linker GC pass can drop them. */
static DWORD keep_gpu_exports_alive(void) {
    volatile DWORD keep =
        NvOptimusEnablement + AmdPowerXpressRequestHighPerformance;
    return (DWORD)keep;
}

#define CMDLINE_CAP 32768

/* Append one argv element with Win32 quoting rules. */
static BOOL append_quoted(
    wchar_t *dst, size_t cap, size_t *len, const wchar_t *arg) {
    size_t i, bs;
    BOOL need_quote = (arg[0] == L'\0');
    for (i = 0; arg[i] != L'\0'; i++) {
        if (arg[i] == L' ' || arg[i] == L'\t' || arg[i] == L'"') {
            need_quote = TRUE;
            break;
        }
    }
    if (need_quote) {
        if (*len + 1 >= cap) return FALSE;
        dst[(*len)++] = L'"';
    }
    for (i = 0, bs = 0; ; i++) {
        wchar_t c = arg[i];
        if (c == L'\\') {
            bs++;
        } else if (c == L'"') {
            /* Escape pending backslashes (doubled) + the quote. */
            size_t k;
            for (k = 0; k < bs * 2 + 1; k++) {
                if (*len + 1 >= cap) return FALSE;
                dst[(*len)++] = L'\\';
            }
            if (*len + 1 >= cap) return FALSE;
            dst[(*len)++] = L'"';
            bs = 0;
        } else {
            size_t k;
            /* Win32 rule: when a quoted argument ends with backslash(es),
             * they must be doubled before the closing quote — otherwise the
             * final '\' escapes the closing quote and corrupts the child
             * command line (e.g. "C:\my dir\"). Backslashes before ordinary
             * characters are flushed as-is. See review report 3.1#4. */
            size_t bs_out = (c == L'\0' && need_quote) ? bs * 2 : bs;
            for (k = 0; k < bs_out; k++) {
                if (*len + 1 >= cap) return FALSE;
                dst[(*len)++] = L'\\';
            }
            bs = 0;
            if (c == L'\0') break;
            if (*len + 1 >= cap) return FALSE;
            dst[(*len)++] = c;
        }
    }
    if (need_quote) {
        if (*len + 1 >= cap) return FALSE;
        dst[(*len)++] = L'"';
    }
    if (*len + 1 >= cap) return FALSE;
    dst[*len] = L'\0';
    return TRUE;
}

/* Walk exe_dir upward (<=3 levels) for src/sopeek/app/main.py or sopeek/app/main.py. */
static BOOL find_project_root(const wchar_t *exe_dir,
                              wchar_t *root, DWORD root_cap) {
    static const wchar_t *markers[] = {
        L"src\\sopeek\\app\\main.py",
        L"sopeek\\app\\main.py"
    };
    wchar_t cur[MAX_PATH];
    int up;
    size_t n = wcslen(exe_dir);
    if (n + 1 > MAX_PATH) return FALSE;
    wcscpy_s(cur, MAX_PATH, exe_dir);
    for (up = 0; up <= 3; up++) {
        int m;
        for (m = 0; m < 2; m++) {
            wchar_t probe[MAX_PATH];
            _snwprintf_s(probe, MAX_PATH, _TRUNCATE, L"%s\\%s", cur, markers[m]);
            if (GetFileAttributesW(probe) != INVALID_FILE_ATTRIBUTES) {
                wcsncpy_s(root, root_cap, cur, _TRUNCATE);
                return TRUE;
            }
        }
        /* Strip one trailing component. */
        {
            wchar_t *sep = wcsrchr(cur, L'\\');
            if (sep == NULL || sep == cur) break;
            /* Don't strip a drive root like C:. */
            if (sep == cur + 2 && cur[1] == L':') break;
            *sep = L'\0';
        }
    }
    wcsncpy_s(root, root_cap, exe_dir, _TRUNCATE);
    return FALSE;
}

static BOOL file_exists(const wchar_t *path) {
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

/* Walk a directory upward (<=3 levels) looking for Sopeek.exe. */
static BOOL find_app_exe(const wchar_t *start_dir,
                         wchar_t *out, DWORD out_cap) {
    wchar_t cur[MAX_PATH];
    int up;
    size_t n = wcslen(start_dir);
    if (n + 1 > MAX_PATH) return FALSE;
    wcscpy_s(cur, MAX_PATH, start_dir);
    for (up = 0; up <= 3; up++) {
        wchar_t probe[MAX_PATH];
        _snwprintf_s(probe, MAX_PATH, _TRUNCATE,
                     L"%s\\Sopeek.exe", cur);
        if (GetFileAttributesW(probe) != INVALID_FILE_ATTRIBUTES) {
            wcsncpy_s(out, out_cap, probe, _TRUNCATE);
            return TRUE;
        }
        {
            wchar_t *sep = wcsrchr(cur, L'\\');
            if (sep == NULL || sep == cur) break;
            if (sep == cur + 2 && cur[1] == L':') break;
            *sep = L'\0';
        }
    }
    return FALSE;
}

/* Copy the directory part of a full path into out. */
static BOOL dirname_of(const wchar_t *path, wchar_t *out, DWORD out_cap) {
    const wchar_t *sep = wcsrchr(path, L'\\');
    size_t dn = (sep != NULL) ? (size_t)(sep - path) : 0;
    if (dn == 0 || dn >= out_cap) return FALSE;
    wcsncpy_s(out, out_cap, path, dn);
    return TRUE;
}

/* Forward argv[1..] of the launcher to the child command line. */
static BOOL append_forwarded_args(
    wchar_t *dst, size_t cap, size_t *len) {
    int i, argc = 0;
    LPWSTR *argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argv == NULL) return TRUE;
    for (i = 1; i < argc; i++) {
        if (*len + 1 >= cap) break;
        dst[(*len)++] = L' ';
        dst[*len] = L'\0';
        if (!append_quoted(dst, cap, len, argv[i])) break;
    }
    LocalFree(argv);
    return TRUE;
}

int WINAPI WinMain(HINSTANCE inst, HINSTANCE prev,
                   LPSTR cmd_ansi, int show) {
    wchar_t exe_path[MAX_PATH];
    wchar_t exe_dir[MAX_PATH];
    wchar_t root[MAX_PATH];
    wchar_t app_exe[MAX_PATH];
    wchar_t work_dir[MAX_PATH];
    wchar_t cmdline[CMDLINE_CAP];
    size_t cmdlen = 0;
    wchar_t *mutable_cmd = NULL;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    DWORD child_code = 1;
    (void)inst;
    (void)prev;
    (void)cmd_ansi;
    (void)show;

    keep_gpu_exports_alive();

    if (!GetModuleFileNameW(NULL, exe_path, MAX_PATH)) return 1;
    {
        wchar_t *sep = wcsrchr(exe_path, L'\\');
        size_t dn = (sep != NULL) ? (size_t)(sep - exe_path) : 0;
        if (dn == 0 || dn >= MAX_PATH) return 1;
        wcsncpy_s(exe_dir, MAX_PATH, exe_path, dn);
    }
    find_project_root(exe_dir, root, MAX_PATH);
    wcsncpy_s(work_dir, MAX_PATH, root, _TRUNCATE);

#ifdef SPK_ENABLE_TEST_OVERRIDE
    /* Test/QA override: full child command line from the environment (disabled in production). */
    {
        DWORD need = GetEnvironmentVariableW(L"SPK_LAUNCHER_CMD", NULL, 0);
        if (need > 1 && need <= CMDLINE_CAP) {
            static wchar_t override_cmd[CMDLINE_CAP];
            GetEnvironmentVariableW(
                L"SPK_LAUNCHER_CMD", override_cmd, CMDLINE_CAP);
            wcsncpy_s(cmdline, CMDLINE_CAP, override_cmd, _TRUNCATE);
            goto spawn;
        }
    }
#endif

    /* Preferred target: installed/frozen app exe next to (or above) us. */
    if (find_app_exe(exe_dir, app_exe, MAX_PATH) &&
        dirname_of(app_exe, work_dir, MAX_PATH)) {
        if (!append_quoted(cmdline, CMDLINE_CAP, &cmdlen, app_exe))
            return 1;
        append_forwarded_args(cmdline, CMDLINE_CAP, &cmdlen);
        goto spawn;
    }

    /* Fallback target: <python> -m sopeek.app.main [fwd args]. */
    {
        wchar_t python[MAX_PATH];
        wchar_t venv_py[MAX_PATH];

        /* 1) explicit env, 2) repo .venv, 3) PATH `python`. */
        {
            DWORD py_len = GetEnvironmentVariableW(
                L"SPK_PYTHON", python, MAX_PATH);
            if (py_len > 0 && py_len < MAX_PATH) {
                /* use as-is */
            } else {
                _snwprintf_s(venv_py, MAX_PATH, _TRUNCATE,
                             L"%s\\.venv\\Scripts\\python.exe", root);
                if (file_exists(venv_py)) {
                    wcsncpy_s(python, MAX_PATH, venv_py, _TRUNCATE);
                } else {
                    wcsncpy_s(python, MAX_PATH, L"python", _TRUNCATE);
                }
            }
        }
        if (!append_quoted(cmdline, CMDLINE_CAP, &cmdlen, python))
            return 1;
        {
            static const wchar_t *fixed_args[] = {
                L"-m", L"sopeek.app.main"
            };
            int i;
            for (i = 0; i < 2; i++) {
                if (cmdlen + 1 >= CMDLINE_CAP) return 1;
                cmdline[cmdlen++] = L' ';
                cmdline[cmdlen] = L'\0';
                if (!append_quoted(
                        cmdline, CMDLINE_CAP, &cmdlen, fixed_args[i]))
                    return 1;
            }
        }
        append_forwarded_args(cmdline, CMDLINE_CAP, &cmdlen);
    }

spawn:
    mutable_cmd = (wchar_t *)HeapAlloc(
        GetProcessHeap(), 0, CMDLINE_CAP * sizeof(wchar_t));
    if (mutable_cmd == NULL) return 1;
    wcsncpy_s(mutable_cmd, CMDLINE_CAP, cmdline, _TRUNCATE);

    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));
    if (!CreateProcessW(NULL, mutable_cmd,
                        NULL, NULL, FALSE,
                        CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
                        NULL, work_dir, &si, &pi)) {
        DWORD err = GetLastError();
        wchar_t msg[512];
        _snwprintf_s(msg, 512, _TRUNCATE,
                     L"SPK-Launcher: failed to start child process "
                     L"(error %lu).\nCommand: %.380s",
                     err, mutable_cmd);
        MessageBoxW(NULL, msg, L"SPK-Launcher", MB_OK | MB_ICONERROR);
        HeapFree(GetProcessHeap(), 0, mutable_cmd);
        return 1;
    }
    HeapFree(GetProcessHeap(), 0, mutable_cmd);
    WaitForSingleObject(pi.hProcess, INFINITE);
    if (!GetExitCodeProcess(pi.hProcess, &child_code)) child_code = 1;
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (child_code == STILL_ACTIVE) child_code = 1;
    return (int)child_code;
}
