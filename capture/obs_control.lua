local obs = obslua
local control
local phase = "booting"
local live = false
local stopping = false
local discard = false
local started_at = 0
local fixture_mic, fixture_call
local microphone_id
local recording_mode = "browser"
local ticks = 0
local sources = {}
local meters
local ffi = require("ffi")
local preparing = false
local requested = false
local stop_since
local session_path
local previous_path
local discard_marked = false
local start_error
local last_mic_stamp
local last_mic_data = 0
local waiting_for_live_audio = false

local function write(path, text)
    return meters.cc_write(path, text, #text) ~= 0
end

local function mic_has_data()
    if not sources[3] then return false end
    local stamp = obs.obs_source_get_audio_timestamp(sources[3])
    if stamp and stamp > 0 and stamp ~= last_mic_stamp then
        last_mic_stamp = stamp
        last_mic_data = os.time()
    end
    return last_mic_stamp ~= nil and os.time() - last_mic_data < 2
end

local function update_levels()
    if not meters then return end
    local mic = meters.meter_peak(0)
    if not mic_has_data() then mic = -99900 end
    write(control .. "obs.levels", string.format("%d %d %s\n", mic, meters.meter_peak(1), recording_mode))
end

local function status()
    write(control .. "obs.status", phase .. "\n")
end

local function clear_sources()
    if meters then meters.meter_stop() end
    meters.cc_remove(control .. "obs.levels")
    for channel, source in pairs(sources) do
        obs.obs_set_output_source(channel, nil)
        obs.obs_source_release(source)
    end
    sources = {}
end

local function add_source(channel, kind, name, mixers, values)
    local settings = obs.obs_data_create()
    for key, value in pairs(values) do
        if type(value) == "boolean" then
            obs.obs_data_set_bool(settings, key, value)
        elseif type(value) == "number" then
            obs.obs_data_set_int(settings, key, value)
        else
            obs.obs_data_set_string(settings, key, value)
        end
    end
    local source = obs.obs_source_create_private(kind, name, settings)
    obs.obs_data_release(settings)
    if not source then return false end
    obs.obs_source_set_audio_mixers(source, mixers)
    obs.obs_set_output_source(channel, source)
    sources[channel] = source
    return true
end

local function capture_sources(enabled)
    clear_sources()
    if not enabled then return true end
    if fixture_mic then
        local function media(channel, name, mixers, path)
            return add_source(channel, "ffmpeg_source", name, mixers,
                              {is_local_file=true, local_file=path, looping=false, restart_on_activate=true})
        end
        return media(3, "Synthetic microphone", 3, fixture_mic) and
               (recording_mode == "mic-only" or media(1, "Synthetic call", 5, fixture_call))
    end
    if microphone_id == nil or microphone_id == "default" then
        local identifier = ffi.new("char[2048]")
        if meters.cc_default_microphone(identifier, 2048) == 0 then
            start_error = "No default Windows microphone. Select an input in Windows Sound settings."
            return false
        end
        microphone_id = ffi.string(identifier)
    end
    local browser = true
    if recording_mode == "browser" then
        browser = add_source(1, "wasapi_process_output_capture", "Firefox call audio", 5,
                             {window = "Mozilla Firefox:MozillaWindowClass:firefox.exe", priority = 2})
    end
    local microphone = add_source(3, "wasapi_input_capture", "Call microphone", 3,
                                  {device_id = microphone_id})
    return browser and microphone
end

local function recording_path()
    local output = obs.obs_frontend_get_recording_output()
    if not output then return nil end
    local settings = obs.obs_output_get_settings(output)
    local path = settings and obs.obs_data_get_string(settings, "path")
    if settings then obs.obs_data_release(settings) end
    obs.obs_output_release(output)
    if path and path:lower():match("%.mkv$") then return path end
end

local function mark_finished()
    if not session_path then return false end
    if discard and discard_marked then return true end
    local marker = session_path .. (discard and ".discard" or ".ready")
    local ok = write(marker, discard and "CallCapture F4 discard\n" or
                     "OBS stopped\n" .. recording_mode .. "\n")
    if discard and ok then discard_marked = true end
    return ok
end

local function reset_session()
    live, stopping, preparing, requested, discard, discard_marked = false, false, false, false, false, false
    stop_since, session_path, start_error, last_mic_stamp = nil, nil, nil, nil
    waiting_for_live_audio = false
    previous_path = obs.obs_frontend_get_last_recording()
    started_at = os.time()
end

local function request_stop()
    if discard and session_path then mark_finished() end
    stopping = true
    waiting_for_live_audio = false
    stop_since = os.time()
    phase = discard and "discarding" or "stopping"
    obs.obs_frontend_recording_stop()
end

local function event(e)
    if e == obs.OBS_FRONTEND_EVENT_FINISHED_LOADING then
        capture_sources(false)
        for channel = 1, 6 do obs.obs_set_output_source(channel, nil) end
        phase = "idle"
    elseif e == obs.OBS_FRONTEND_EVENT_RECORDING_STARTING then
        if not requested then
            reset_session()
            start_error = "Start recording from CallCapture so the microphone can be checked."
        end
        phase = discard and "discarding" or "starting"
    elseif e == obs.OBS_FRONTEND_EVENT_RECORDING_STARTED then
        live = true
        session_path = recording_path()
        if discard or start_error then
            request_stop()
        elseif not mic_has_data() then
            waiting_for_live_audio = true
            phase = "starting"
        else
            phase = "recording"
            if meters then meters.meter_start() end
        end
        if fixture_mic and not start_error and not discard then
            for _, source in pairs(sources) do obs.obs_source_media_restart(source) end
        end
    elseif e == obs.OBS_FRONTEND_EVENT_RECORDING_STOPPING then
        phase = discard and "discarding" or "stopping"
        stop_since = stop_since or os.time()
        -- Only request_stop() confirms an intentional CallCapture Save. A
        -- spontaneous stop or an OBS exit leaves the MKV for manual review.
    elseif e == obs.OBS_FRONTEND_EVENT_RECORDING_STOPPED then
        capture_sources(false)
        local output = obs.obs_frontend_get_recording_output()
        local err = output and obs.obs_output_get_last_error(output)
        if output then obs.obs_output_release(output) end
        local last = obs.obs_frontend_get_last_recording()
        if live and not session_path and last and last ~= previous_path and last:lower():match("%.mkv$") then
            session_path = last
        end
        local saved = live and (discard or (stopping and not start_error and (not err or err == ""))) and mark_finished()
        obs.obs_frontend_save()
        live, requested, stopping, waiting_for_live_audio, stop_since = false, false, false, false, nil
        if saved then phase = "idle"
        elseif start_error then phase = "error: " .. start_error
        elseif discard then phase = "error: Could not confirm discard. Check the recording folder."
        else phase = "error: OBS did not confirm a saved recording" end
    end
    status()
end

local function poll()
    ticks = ticks + 1
    if phase == "recording" then update_levels() end
    if waiting_for_live_audio then
        if mic_has_data() then
            waiting_for_live_audio = false
            phase = "recording"
            if meters then meters.meter_start() end
        elseif os.time() - started_at > 8 then
            start_error = "No audio from the selected microphone. Check Windows input."
            request_stop()
        end
    elseif preparing and mic_has_data() then
        preparing, requested = false, true
        started_at = os.time()
        obs.obs_frontend_recording_start()
    elseif (phase == "starting" or (discard and requested and not live)) and os.time() - started_at > 8
       and not obs.obs_frontend_recording_active() then
        capture_sources(false)
        phase = preparing and "error: No audio from the selected microphone. Check Windows input." or "error: OBS could not start recording"
        preparing, requested = false, false
    elseif stop_since and os.time() - stop_since >= 12 then
        if obs.obs_frontend_recording_active() then
            phase = discard and "discard delayed" or "save delayed"
        else
            -- The file may still be closing. Never queue an unconfirmed save.
            capture_sources(false)
            phase = "stop unconfirmed"
            stop_since = nil
        end
    end
    if ticks % 4 == 0 then status() end
    local command_path = control .. "obs.command"
    local buffer = ffi.new("char[4096]")
    local size = meters.cc_read(command_path, buffer, 4096)
    if size < 1 then return end
    local text = ffi.string(buffer, size):gsub("\r", "")
    local command, issued, input_id, requested_mode, token =
        text:match("^([^\n]+)\n(%d+)\n([^\n]*)\n([^\n]+)\n(%d+)\n?$")
    issued = tonumber(issued)
    if not issued or math.abs(os.time() - issued) > 3 then return end
    if command == "quit" and not live and not preparing and not requested and not obs.obs_frontend_recording_active() then
        meters.cc_exit()
    elseif command == "discard" and preparing then
        capture_sources(false)
        preparing = false
        phase = "idle"
    elseif command == "discard" and waiting_for_live_audio then
        discard = true
        request_stop()
    elseif command == "discard" and requested and not live then
        discard = true
        phase = "discarding"
    elseif (command == "stop" or command == "discard") and
           (phase == "recording" or phase == "discard delayed" or phase == "save delayed") then
        discard = discard or command == "discard"
        request_stop()
    elseif command == "start" and (requested_mode == "browser" or requested_mode == "mic-only") and
           (phase == "idle" or phase:match("^error:")) and
           not obs.obs_frontend_recording_active() then
        reset_session()
        microphone_id = input_id ~= "" and input_id or nil
        recording_mode = requested_mode
        if capture_sources(true) then
            preparing = true
            phase = "starting"
        else
            capture_sources(false)
            phase = "error: " .. (start_error or "Could not create OBS audio sources")
        end
    end
    status()
    if token and token:match("^%d+$") then
        write(control .. "obs.ack", token .. "\n")
    end
end

function script_description()
    return "Controls the dedicated CallCapture instance and marks closed MKV files for local transcription."
end

function script_load(settings)
    control = obs.obs_data_get_string(settings, "control_directory") .. "/"
    fixture_mic = obs.obs_data_get_string(settings, "fixture_mic")
    fixture_call = obs.obs_data_get_string(settings, "fixture_call")
    if fixture_mic == "" and fixture_call == "" then
        fixture_mic, fixture_call = nil, nil
    elseif fixture_mic == "" or fixture_call == "" then
        obs.script_log(obs.LOG_ERROR, "Both synthetic fixtures are required.")
        return
    end
    local loaded, library = pcall(function()
        ffi.cdef[[
            int __stdcall MultiByteToWideChar(unsigned,int,const char*,int,uint16_t*,int);
            void* __stdcall LoadLibraryW(const uint16_t*);
            void* __stdcall GetProcAddress(void*, const char*);
            int __stdcall FreeLibrary(void*);
        ]]
        local path = script_path() .. "meter_bridge.dll"
        local count = ffi.C.MultiByteToWideChar(65001, 8, path, -1, nil, 0)
        assert(count > 0, "invalid UTF-8 install path")
        local wide = ffi.new("uint16_t[?]", count)
        ffi.C.MultiByteToWideChar(65001, 8, path, -1, wide, count)
        local handle = ffi.C.LoadLibraryW(wide)
        assert(handle ~= nil, "cannot load meter_bridge.dll")
        local api = {handle=handle}
        local signatures = {meter_start="void(*)(void)", meter_stop="void(*)(void)",
            meter_peak="int(*)(unsigned)", cc_read="int(*)(const char*,char*,unsigned)",
            cc_write="int(*)(const char*,const char*,unsigned)", cc_remove="void(*)(const char*)",
            cc_exit="void(*)(void)", cc_default_microphone="int(*)(char*,int)"}
        for name, signature in pairs(signatures) do
            local pointer = ffi.C.GetProcAddress(handle, name)
            assert(pointer ~= nil, "missing bridge function " .. name)
            api[name] = ffi.cast(signature, pointer)
        end
        return api
    end)
    if loaded then
        meters = library
    else
        obs.script_log(obs.LOG_ERROR, "CallCapture cannot initialize: " .. tostring(library))
        return
    end
    obs.obs_frontend_add_event_callback(event)
    obs.timer_add(poll, 125)
end

function script_unload()
    if not meters then return end
    capture_sources(false)
    obs.timer_remove(poll)
    obs.obs_frontend_remove_event_callback(event)
    meters.cc_remove(control .. "obs.status")
    ffi.C.FreeLibrary(meters.handle)
    meters = nil
end
