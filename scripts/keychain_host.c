// A dedicated Keychain identity for the installed MCP. Never run caller-supplied Python,
// expose a key-printing command, or give /usr/bin/security/general Python an ACL grant.
#include <Python.h>
#include <Security/Security.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <sys/stat.h>
#include <unistd.h>

#ifdef PORTABLE
#include <pwd.h>
static char install_dir[PATH_MAX], interpreter[PATH_MAX], executable[PATH_MAX];
#define INSTALL_ROOT install_dir
#define PYTHON interpreter
#define HOST executable
#else
#define PYTHON INSTALL_ROOT "/venv/bin/python"
#define HOST INSTALL_ROOT "/venv/bin/ds-keychain-host"
#endif

static PyObject *lookup(PyObject *self, PyObject *read_secret) {
    PyObject *args = read_secret;
    const char *account = "api";
    if (!PyArg_ParseTuple(args, "O|s", &read_secret, &account)) return NULL;
    if (strcmp(account,"api") && (strlen(account)!=64 || strspn(account,"0123456789abcdef")!=64))
        return PyErr_Format(PyExc_ValueError, "invalid provider account");
    if (!PyBool_Check(read_secret)) return PyErr_Format(PyExc_TypeError, "expected bool");
    bool read = read_secret == Py_True;
    CFStringRef name = CFStringCreateWithCString(NULL, account, kCFStringEncodingASCII);
    if (!name) return PyErr_NoMemory();
    const void *keys[] = {kSecClass, kSecAttrService, kSecAttrAccount, kSecAttrSynchronizable,
                          kSecMatchLimit, read ? kSecReturnData : kSecReturnAttributes};
    const void *values[] = {kSecClassGenericPassword, CFSTR("local.codex.deepseek.monitor.health"),
                            name, kCFBooleanFalse, kSecMatchLimitOne, kCFBooleanTrue};
    CFDictionaryRef query = CFDictionaryCreate(NULL, keys, values, 6,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFRelease(name);
    if (!query) return PyErr_NoMemory();
    CFTypeRef result = NULL;
    OSStatus status;
    Py_BEGIN_ALLOW_THREADS
    status = SecItemCopyMatching(query, &result);
    Py_END_ALLOW_THREADS
    CFRelease(query);
    if (status == errSecItemNotFound) Py_RETURN_NONE;
    if (status != errSecSuccess || !result)
        return PyErr_Format(PyExc_PermissionError, "Keychain unavailable");
    PyObject *value;
    if (!read) {
        value = Py_NewRef(Py_True);
    } else if (CFGetTypeID(result) != CFDataGetTypeID() || CFDataGetLength(result) > 512) {
        value = PyErr_Format(PyExc_ValueError, "invalid Keychain item");
    } else {
        value = PyBytes_FromStringAndSize((const char *)CFDataGetBytePtr(result),
                                          CFDataGetLength(result));
    }
    CFRelease(result);
    return value;
}

static PyMethodDef methods[] = {{"lookup", lookup, METH_VARARGS, NULL}, {NULL}};
static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_ds_keychain", NULL, -1, methods};
static PyObject *create_module(void) { return PyModule_Create(&module); }

static void checked(PyStatus status) {
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
}

int main(int argc, char **argv) {
    umask(0077);
#ifdef PORTABLE
    // Never derive the trusted runtime location from HOME, argv, or arbitrary app data.
    struct passwd *pw = getpwuid(getuid());
    if (!pw || snprintf(INSTALL_ROOT, PATH_MAX, "%s/Library/Application Support/deepseek-codex-agents", pw->pw_dir) >= PATH_MAX
        || snprintf(HOST, PATH_MAX, "%s/venv/bin/ds-keychain-host", INSTALL_ROOT) >= PATH_MAX
        || snprintf(PYTHON, PATH_MAX, "%s/venv/bin/python", INSTALL_ROOT) >= PATH_MAX) return 70;
#endif
    char path[PATH_MAX], actual[PATH_MAX];
    uint32_t size = sizeof(path);
    struct stat st;
    if (_NSGetExecutablePath(path, &size) || !realpath(path, actual) || strcmp(actual, HOST)
        || lstat(INSTALL_ROOT, &st) || st.st_uid != getuid() || !S_ISDIR(st.st_mode)
        || (st.st_mode & 0077) || chdir("/")) return 70;
    if (argc < 2 || argc > 5) return 64;
    const bool server = !strcmp(argv[1], "server");
    if (server ? argc != 2 : strcmp(argv[1], "doctor") != 0) return 64;
    // Flags are fixed before -m. The doctor CLI parses only its own options.
    char *args[10] = {PYTHON, "-I", "-m", server ? "deepseek_agents.server" : "deepseek_agents.cli"};
    int n = 4;
    if (!server) for (int i = 1; i < argc; ++i) args[n++] = argv[i];
    unsetenv("DEEPSEEK_API_KEY");
    if (PyImport_AppendInittab("_ds_keychain", create_module) == -1) return 70;
    PyPreConfig pre;
    PyPreConfig_InitIsolatedConfig(&pre);
    pre.utf8_mode = 1;
    checked(Py_PreInitialize(&pre));
    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.parse_argv = 1;
    checked(PyConfig_SetBytesString(&config, &config.program_name, PYTHON));
    checked(PyConfig_SetBytesString(&config, &config.executable, PYTHON));
    checked(PyConfig_SetBytesArgv(&config, n, args));
    checked(Py_InitializeFromConfig(&config));
    PyConfig_Clear(&config);
    return Py_RunMain();
}
