/* OBS invokes meter callbacks on an audio thread. Keep buffers inside OBS and
   publish only the maximum since the last read. Build with build-bridge.ps1. */
#define COBJMACROS
#include <windows.h>
#include <mmdeviceapi.h>
#include <stdbool.h>
#include <stdint.h>
#include <wchar.h>

enum { CALL_CHANNELS = 2, OBS_MAX_AUDIO_CHANNELS = 8, QUIET = -9000, UNAVAILABLE = -99900 };

typedef void (*meter_callback)(void *, const float *, const float *, const float *);

static void *(*get_output)(unsigned);
static void (*release_source)(void *);
static void *(*create_meter)(int);
static bool (*attach_meter)(void *, void *);
static void (*add_callback)(void *, meter_callback, void *);
static void (*destroy_meter)(void *);

static void *meters[CALL_CHANNELS];
static volatile LONG peaks[CALL_CHANNELS];

static void on_peak(void *context, const float *magnitude, const float *peak, const float *input_peak)
{
    (void)magnitude;
    (void)input_peak;
    volatile LONG *level = context;
    float loudest = -90.0f;
    for (unsigned i = 0; i < OBS_MAX_AUDIO_CHANNELS; ++i)
        if (peak[i] > loudest)
            loudest = peak[i];
    LONG value = (LONG)((loudest > 0.0f ? 0.0f : loudest) * 100.0f);
    LONG old = InterlockedCompareExchange(level, 0, 0);
    while (value > old) {
        LONG seen = InterlockedCompareExchange(level, value, old);
        if (seen == old)
            break;
        old = seen;
    }
}

__declspec(dllexport) void meter_stop(void)
{
    for (unsigned i = 0; i < CALL_CHANNELS; ++i) {
        if (meters[i]) {
            destroy_meter(meters[i]);
            meters[i] = NULL;
        }
    }
}

__declspec(dllexport) void meter_start(void)
{
    meter_stop();
    HMODULE obs = GetModuleHandleW(L"obs.dll");
    if (!obs)
        return;
    get_output = (void *(*)(unsigned))GetProcAddress(obs, "obs_get_output_source");
    release_source = (void (*)(void *))GetProcAddress(obs, "obs_source_release");
    create_meter = (void *(*)(int))GetProcAddress(obs, "obs_volmeter_create");
    attach_meter = (bool (*)(void *, void *))GetProcAddress(obs, "obs_volmeter_attach_source");
    add_callback = (void (*)(void *, meter_callback, void *))GetProcAddress(obs, "obs_volmeter_add_callback");
    destroy_meter = (void (*)(void *))GetProcAddress(obs, "obs_volmeter_destroy");
    if (!get_output || !release_source || !create_meter || !attach_meter || !add_callback || !destroy_meter)
        return;

    const unsigned outputs[CALL_CHANNELS] = {3, 1}; /* Microphone, call audio */
    for (unsigned i = 0; i < CALL_CHANNELS; ++i) {
        void *source = get_output(outputs[i]);
        if (!source)
            continue;
        void *meter = create_meter(2); /* OBS_FADER_LOG */
        InterlockedExchange(&peaks[i], QUIET);
        if (meter && attach_meter(meter, source)) {
            add_callback(meter, on_peak, (void *)&peaks[i]);
            meters[i] = meter;
        } else if (meter) {
            destroy_meter(meter);
        }
        release_source(source);
    }
}

__declspec(dllexport) int meter_peak(unsigned channel)
{
    if (channel >= CALL_CHANNELS || !meters[channel])
        return UNAVAILABLE;
    return InterlockedExchange(&peaks[channel], QUIET);
}

/* OBS provides UTF-8 paths, while the Windows Lua runtime's io.open uses
   the current ANSI code page. Keep file handoffs Unicode-safe and atomic. */
static wchar_t *wide(const char *text)
{
    int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, NULL, 0);
    if (size <= 0) return NULL;
    wchar_t *p = HeapAlloc(GetProcessHeap(), 0, sizeof(*p) * size);
    if (p) MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, p, size);
    return p;
}

/* Freeze the Windows console-role endpoint at Start. The GUIDs name
   Microsoft COM interfaces; individual device identifiers are never embedded. */
static int default_endpoint(EDataFlow flow, char *out, int capacity)
{
    static const GUID enumerator_class =
        {0xbcde0395, 0xe52f, 0x467c, {0x8e,0x3d,0xc4,0x57,0x92,0x91,0x69,0x2e}};
    static const GUID enumerator_iid =
        {0xa95664d2, 0x9614, 0x4f35, {0xa7,0x46,0xde,0x8d,0xb6,0x36,0x17,0xe6}};
    HRESULT init = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    if (FAILED(init) && init != RPC_E_CHANGED_MODE) return 0;
    IMMDeviceEnumerator *enumerator = NULL;
    IMMDevice *device = NULL;
    LPWSTR identifier = NULL;
    int written = 0;
    if (SUCCEEDED(CoCreateInstance(&enumerator_class, NULL, CLSCTX_INPROC_SERVER,
                                   &enumerator_iid, (void **)&enumerator)) &&
        SUCCEEDED(IMMDeviceEnumerator_GetDefaultAudioEndpoint(enumerator, flow, eConsole, &device)) &&
        SUCCEEDED(IMMDevice_GetId(device, &identifier))) {
        written = WideCharToMultiByte(CP_UTF8, 0, identifier, -1, out, capacity, NULL, NULL);
    }
    if (identifier) CoTaskMemFree(identifier);
    if (device) IMMDevice_Release(device);
    if (enumerator) IMMDeviceEnumerator_Release(enumerator);
    if (SUCCEEDED(init)) CoUninitialize();
    return written;
}

__declspec(dllexport) int cc_default_microphone(char *out, int capacity)
{
    return default_endpoint(eCapture, out, capacity);
}

__declspec(dllexport) int cc_default_output(char *out, int capacity)
{
    return default_endpoint(eRender, out, capacity);
}

__declspec(dllexport) int cc_read(const char *name, char *out, unsigned capacity)
{
    wchar_t *path = wide(name);
    if (!path || capacity < 2) return -1;
    HANDLE file = CreateFileW(path, GENERIC_READ | DELETE, FILE_SHARE_READ | FILE_SHARE_WRITE |
                              FILE_SHARE_DELETE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    HeapFree(GetProcessHeap(), 0, path);
    if (file == INVALID_HANDLE_VALUE) return -1;
    DWORD size = GetFileSize(file, NULL), count = 0;
    BOOL ok = size < capacity && ReadFile(file, out, size, &count, NULL) && size == count;
    /* Only commands use this reader. Remove *this handle's file*, so a later
       atomically replaced command cannot be lost between read and deletion. */
    FILE_DISPOSITION_INFO info = {TRUE};
    ok = SetFileInformationByHandle(file, FileDispositionInfo, &info, sizeof(info)) && ok;
    CloseHandle(file);
    return ok ? (int)count : -1;
}

__declspec(dllexport) int cc_write(const char *name, const char *bytes, unsigned length)
{
    wchar_t *path = wide(name);
    if (!path) return 0;
    size_t chars = wcslen(path);
    wchar_t *tmp = HeapAlloc(GetProcessHeap(), 0, (chars + 5) * sizeof(*tmp));
    BOOL ok = FALSE;
    if (tmp) {
        memcpy(tmp, path, chars * sizeof(*tmp));
        memcpy(tmp + chars, L".tmp", 5 * sizeof(*tmp));
        HANDLE f = CreateFileW(tmp, GENERIC_WRITE, FILE_SHARE_READ, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        if (f != INVALID_HANDLE_VALUE) {
            DWORD count = 0;
            ok = WriteFile(f, bytes, length, &count, NULL) && count == length;
            if (!CloseHandle(f)) ok = FALSE;
            if (ok) ok = MoveFileExW(tmp, path, MOVEFILE_REPLACE_EXISTING);
            if (!ok) DeleteFileW(tmp);
        }
        HeapFree(GetProcessHeap(), 0, tmp);
    }
    HeapFree(GetProcessHeap(), 0, path);
    return ok;
}

__declspec(dllexport) void cc_remove(const char *name)
{
    wchar_t *path = wide(name);
    if (path) {
        DeleteFileW(path);
        HeapFree(GetProcessHeap(), 0, path);
    }
}

static BOOL CALLBACK close_obs(HWND window, LPARAM unused)
{
    (void)unused;
    DWORD pid = 0;
    GetWindowThreadProcessId(window, &pid);
    if (pid != GetCurrentProcessId() || GetWindow(window, GW_OWNER)) return TRUE;
    wchar_t title[128] = {0};
    GetWindowTextW(window, title, 128);
    if (wcsncmp(title, L"OBS ", 4) == 0) {
        PostMessageW(window, WM_CLOSE, 0, 0);
        return FALSE;
    }
    return TRUE;
}

__declspec(dllexport) void cc_exit(void)
{
    EnumWindows(close_obs, 0);
}
