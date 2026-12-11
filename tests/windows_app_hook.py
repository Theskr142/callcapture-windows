"""Verify the real WASAPI app hook with two silent windows on a private desktop.

Run with the Windows test environment and --obs-archive pointing to the pinned
OBS ZIP. Uses Windows' .NET Framework compiler for two identical test programs.
Only the microphone source is replaced, with generated audio. No sound plays.
"""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

from browser_picker import launched
from capture_smoke import tone
from package_e2e import checked, close_desktop, create_desktop, until, wait

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture import backend
from setup_callcapture import OBS_SHA, digest


# Instrument the isolated OBS scripting module before loading the shipped
# script. Fail closed if the production code asks for physical input or output.
MICROPHONE_FIXTURE = r'''
local api = obslua
local properties = api.obs_get_source_properties
api.obs_get_source_properties = function(id)
    if id ~= "wasapi_input_capture" then return properties(id) end
    local result = api.obs_properties_create()
    local list = api.obs_properties_add_list(result, "device_id", "Input",
                                             api.OBS_COMBO_TYPE_LIST, api.OBS_COMBO_FORMAT_STRING)
    api.obs_property_list_add_string(list, "Generated microphone", "probe-mic")
    return result
end
local create_source = api.obs_source_create_private
api.obs_source_create_private = function(id, name, settings)
    assert(id ~= "wasapi_output_capture", "This test forbids computer-audio capture")
    if id == "wasapi_input_capture" then
        assert(api.obs_data_get_string(settings, "device_id") == "probe-mic")
        api.obs_data_set_string(settings, "local_file", script_path() .. "mic.wav")
        api.obs_data_set_bool(settings, "is_local_file", true)
        api.obs_data_set_bool(settings, "looping", true)
        return create_source("ffmpeg_source", name, settings)
    end
    assert(id == "wasapi_process_output_capture" and
           api.obs_data_get_string(settings, "window"):lower():match(":ccselectedprobe%.exe$"))
    return create_source(id, name, settings)
end
'''

HOOK_OBSERVER = r'''
-- Read the plugin's own attachment result without retaining its source.
local function observe_hook()
    local source = obs.obs_get_output_source(1)
    if not source then return end
    local reply = obs.calldata_create()
    local called = obs.proc_handler_call(obs.obs_source_get_proc_handler(source), "get_hooked", reply)
    if called and obs.calldata_bool(reply, "hooked") then
        local exe = obs.calldata_string(reply, "executable"):lower()
        if exe ~= "ccselectedprobe.exe" then write(control .. "wrong-hook", exe .. "\n") end
        write(control .. "observed-hook", exe .. "\n")
    end
    obs.calldata_destroy(reply)
    obs.obs_source_release(source)
end
obs.timer_add(observe_hook, 100)
'''


def test_programs(root):
    # Copy the same program under two different names. MessageBoxW gives
    # both top-level windows exactly the same class and title.
    code = root / "Window.cs"
    code.write_text('''
using System;
using System.Runtime.InteropServices;
class Window {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern int MessageBoxW(IntPtr owner, string text, string title, uint type);
    static void Main() { MessageBoxW(IntPtr.Zero, "Synthetic window", "Synthetic call", 0); }
}
''', encoding="utf-8")
    selected, decoy = root / "CCSelectedProbe.exe", root / "CCDecoyProbe.exe"
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/out:" + str(selected), str(code)],
                   cwd=root, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    shutil.copyfile(selected, decoy)
    return selected, decoy


def exercise(archive):
    if digest(archive) != OBS_SHA:
        raise ValueError("The archive must match the pinned official OBS ZIP.")
    with tempfile.TemporaryDirectory(prefix="CallCapture-hook-") as folder:
        root = Path(folder).resolve()
        selected, decoy = test_programs(root)
        obs_root, recordings, control = root / "obs", root / "Recordings", root / "Control"
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(obs_root)
        (obs_root / ".callcapture-owned").write_text("CallCapture portable OBS v1")
        backend.prepare(obs_root, root, recordings)
        tone(root / "mic.wav", 621)
        original = Path(backend.__file__).with_name("obs_control.lua")
        probe = root / "test.lua"
        probe.write_text(MICROPHONE_FIXTURE + original.read_text("utf-8") + HOOK_OBSERVER, encoding="utf-8")
        shutil.copyfile(original.with_name("meter_bridge.dll"), root / "meter_bridge.dll")
        collection = obs_root / "config/obs-studio/basic/scenes/CallCapture.json"
        spec = json.loads(collection.read_text("utf-8"))
        spec["modules"]["scripts-tool"][0]["path"] = probe.as_posix()
        collection.write_text(json.dumps(spec), encoding="utf-8")

        def text(name):
            try:
                return (control / name).read_text(encoding="utf-8").strip()
            except OSError:
                return None

        def command(action):
            token = str(time.time_ns())
            temporary = control / "hook-command.tmp"
            temporary.write_text(f"{action}\n{int(time.time())}\nprobe-mic\napp\n{token}\nccselectedprobe.exe\n")
            temporary.replace(control / "obs.command")
            if action != "quit":
                until(lambda: text("obs.ack") == token, "command acknowledgement for " + action)

        name = "CallCaptureHook" + uuid.uuid4().hex
        desktop = checked(create_desktop(name, None, None, 0, 0x1FF, None))
        try:
            start_obs = ("import sys; from pathlib import Path; from capture import backend; "
                         "home=Path(sys.argv[1]); sys.exit(backend.launch(home/'obs', home).wait())")
            with ExitStack() as children:
                children.enter_context(launched([decoy], root, name))
                obs = children.enter_context(launched([sys.executable, "-c", start_obs, root],
                                                       original.parents[1], name))
                with launched([selected], root, name):
                    both = {selected.name.lower(), decoy.name.lower()}
                    until(lambda: both <= {i["id"] for i in backend.read_sources(control)["apps"]},
                          "two matching windows in the real source catalogue", 60)
                    until(lambda: text("obs.status") == "idle", "ready")
                    command("start")
                    until(lambda: text("obs.status") == "recording", "production app recording")
                    until(lambda: text("observed-hook") == selected.name.lower(), "WASAPI attached to selected exe")
                backend.refresh_sources(control)
                until(lambda: text("obs.health") == "app-missing", "source loss after selected window closes")
                assert text("obs.status") == "recording"
                assert decoy.name.lower() in {i["id"] for i in backend.read_sources(control)["apps"]}
                command("stop")
                until(lambda: text("obs.status") == "idle", "save")
                receipts = list(recordings.glob("*/*.mkv.ready"))
                assert len(receipts) == 1 and receipts[0].with_suffix("").stat().st_size > 1024
                assert not (control / "wrong-hook").exists()
                command("quit")
                assert wait(obs.process, 20000) == 0, "OBS did not quit"
        finally:
            close_desktop(desktop)
        print("PASS real WASAPI target, same-title/class decoy exclusion, closed app warning and saved recording")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obs-archive", type=Path, required=True)
    exercise(parser.parse_args().obs_archive)
