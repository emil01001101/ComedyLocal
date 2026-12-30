/* ComedyLocal.exe and ComedyLocalService.exe: they load the Python that lies beside them and run
   one module with it. So Windows shows our name and icon, not those of Python. */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdlib.h>
#include <wchar.h>

#ifndef MODULE
#error "MODULE is the Python module to run"
#endif

typedef int (*python_main)(int, wchar_t **);

static int fail(const wchar_t *what)
{
#ifndef SERVICE
    MessageBoxW(NULL, what, L"ComedyLocal", MB_ICONERROR);
#else
    (void)what;
#endif
    return 3;
}

int WINAPI wWinMain(HINSTANCE self, HINSTANCE before, PWSTR line, int show)
{
    static wchar_t program[32768], path[32768];
    (void)self; (void)before; (void)line; (void)show;

    /* Libraries come from our folder and from Windows, never from the current folder. */
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);

    DWORD length = GetModuleFileNameW(NULL, program, 32000);
    if (!length || length >= 32000)
        return fail(L"The program folder is not known.");
    wcscpy(path, program);
    wchar_t *name = wcsrchr(path, L'\\');
    if (!name)
        return fail(L"The program folder is not known.");
    wcscpy(name + 1, L"python\\" PYTHON_DLL);
    HMODULE python = LoadLibraryExW(path, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    if (!python)
        return fail(L"A part of ComedyLocal is missing. Please install it again.");
    python_main run = (python_main)(void *)GetProcAddress(python, "Py_Main");
    if (!run)
        return fail(L"A part of ComedyLocal is damaged. Please install it again.");

    int count;
    wchar_t **given = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!given)
        return fail(L"The command line cannot be read.");
    wchar_t **arguments = calloc((size_t)count + 3, sizeof *arguments);
    if (!arguments)
        return fail(L"There is not enough memory.");
    arguments[0] = program;
    arguments[1] = L"-m";
    arguments[2] = MODULE;
    for (int i = 1; i < count; i++)
        arguments[i + 2] = given[i];
    return run(count + 2, arguments);
}
