local obs = obslua
local control, recordings_directory, check_directory
local phase = "booting"
local live = false
local stopping = false
local discard = false
local started_at = 0
local fixture_mic, fixture_call
local microphone_id, app_id, output_id
local catalogue = {}
local fixture_health = "ok"
local check, check_started, check_finished = false, nil, nil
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
local preview, preview_route

local function write(path, text)
    return meters.cc_write(path, text, #text) ~= 0
end

-- Ask the active plugin for its choices without creating any audio source.
local function choices(kind, field)
    local properties = obs.obs_get_source_properties(kind)
    if not properties then return nil end
    local list = obs.obs_properties_get(properties, field)
    local result = nil
    if list then
        result = {}
        for i = 0, obs.obs_property_list_item_count(list) - 1 do
            local id = obs.obs_property_list_item_string(list, i)
            local label = obs.obs_property_list_item_name(list, i)
            if id and id ~= "" and not id:find("%c") and label then
                result[id] = label:gsub("%c", " ")
            end
        end
    end
    obs.obs_properties_destroy(properties)
    return result
end

local function default_endpoint(resolve)
    local identifier = ffi.new("char[2048]")
    if resolve(identifier, 2048) > 0 then return ffi.string(identifier) end
end

local function refresh_catalogue()
    local apps, microphones, outputs, default_mic, default_output
    if fixture_mic then
        microphones = {}
        if fixture_health ~= "mic-missing" then
            default_mic = "fixture-mic"
            microphones[default_mic] = "Synthetic microphone"
        end
        apps = fixture_health == "app-missing" and {} or
               {["synthetic-call.exe"]="synthetic-call.exe", ["firefox.exe"]="firefox.exe"}
        outputs = {}
        if fixture_health ~= "output-missing" then
            default_output = "fixture-output"
            outputs[default_output] = "Synthetic output"
        end
    else
        local windows = choices("wasapi_process_output_capture", "window")
        if windows then
            apps = {}
            for descriptor in pairs(windows) do
                -- OBS encodes the title, class and executable as three
                -- colon-separated fields. Discard the title and class.
                local exe = descriptor:match("^[^:]*:[^:]*:([^:]+)$")
                if exe and exe:lower():match("%.exe$") then apps[exe:lower()] = exe end
            end
        end
        microphones = choices("wasapi_input_capture", "device_id")
        outputs = choices("wasapi_output_capture", "device_id")
        default_mic = default_endpoint(meters.cc_default_microphone)
        default_output = default_endpoint(meters.cc_default_output)
    end
    if microphones then
        microphones.default = default_mic and microphones[default_mic] and "Windows default microphone" or nil
    end
    catalogue = {apps=apps, microphones=microphones, outputs=outputs,
                 default_mic=default_mic, default_output=default_output}
    local rows = {}
    local displayed_output = default_output
    if (live or requested or preparing) and recording_mode == "system" then displayed_output = output_id end
    if outputs and outputs[displayed_output] then table.insert(rows, "output\t" .. outputs[displayed_output]) end
    if microphones then
        if apps then table.insert(rows, "mode\tapp") end
        if outputs then table.insert(rows, "mode\tsystem") end
        table.insert(rows, "mode\tmic")
    end
    for _, field in ipairs({"apps", "microphones"}) do
        local group = {}
        for id, name in pairs(catalogue[field] or {}) do
            if id == "default" then table.insert(rows, field .. "\t" .. id .. "\t" .. name)
            else table.insert(group, field .. "\t" .. id .. "\t" .. name) end
        end
        table.sort(group)
        for _, row in ipairs(group) do table.insert(rows, row) end
    end
    write(control .. "obs.sources", table.concat(rows, "\n") .. "\n")
end

local function app_connected()
    -- The process-loopback plugin can attach even while the app is silent.
    -- Its status distinguishes an unreachable process from quiet call audio.
    local result = obs.calldata_create()
    local called = obs.proc_handler_call(obs.obs_source_get_proc_handler(sources[1]), "get_hooked", result)
    local connected = called and obs.calldata_bool(result, "hooked")
    obs.calldata_destroy(result)
    return connected
end

local function health()
    if not catalogue.microphones or not catalogue.microphones[microphone_id] then return "mic-missing" end
    if recording_mode == "app" or recording_mode == "browser" then
        if not catalogue.apps or not catalogue.apps[app_id] then return "app-missing" end
        if sources[1] and not fixture_mic and not app_connected() then return "app-unconnected" end
    elseif recording_mode == "system" and (not catalogue.outputs or not catalogue.outputs[output_id]) then
        return "output-missing"
    end
    return "ok"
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
    write(control .. "obs.purpose", (check and "check" or "recording") .. "\n")
    write(control .. "obs.health", ((preparing or live or requested) and health() or "unknown") .. "\n")
end

local function clear_sources()
    if meters then meters.meter_stop() end
    meters.cc_remove(control .. "obs.levels")
    meters.cc_remove(control .. "obs.preview-levels")
    for channel, source in pairs(sources) do
        obs.obs_set_output_source(channel, nil)
        obs.obs_source_release(source)
    end
    sources = {}
    preview_route = nil
    last_mic_stamp, last_mic_data = nil, 0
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

local function add_input(channel, mode, id, meter_only)
    -- The volume meter attaches to the source itself. Preview sources feed
    -- zero output mixes, so idle audio cannot enter a recording or playback.
    local mixers = meter_only and 0 or (channel == 3 and 3 or 5)
    if fixture_mic then
        local mic = channel == 3
        return add_source(channel, "ffmpeg_source", mic and "Synthetic microphone" or "Synthetic call", mixers,
                          {is_local_file=true, local_file=mic and fixture_mic or fixture_call,
                           looping=meter_only, restart_on_activate=true})
    elseif channel == 3 then
        return add_source(channel, "wasapi_input_capture", "Call microphone", mixers, {device_id=id})
    elseif mode == "system" then
        return add_source(channel, "wasapi_output_capture", "Computer audio", mixers, {device_id=id})
    else
        return add_source(channel, "wasapi_process_output_capture", "Selected app audio", mixers,
                          {window="CallCapture unused:CallCapture unused:" .. id, priority=2})
    end
end

local function capture_sources()
    clear_sources()
    refresh_catalogue()
    if microphone_id == "default" then microphone_id = catalogue.default_mic end
    if recording_mode == "system" then output_id = catalogue.default_output end
    local missing = health()
    if missing ~= "ok" then
        local messages = {["mic-missing"]="The selected microphone is unavailable. Reconnect it or choose another.",
                          ["app-missing"]="The selected call app is unavailable. Open it or choose another.",
                          ["output-missing"]="No Windows playback device is available. Check Sound settings."}
        start_error = messages[missing]
        return false
    end
    local remote = recording_mode == "system" and output_id or (catalogue.apps or {})[app_id]
    return add_input(3, recording_mode, microphone_id, false) and
           (recording_mode == "mic-only" or add_input(1, recording_mode, remote, false))
end

local function poll_preview()
    local buffer = ffi.new("char[8192]")
    local size = meters.cc_read(control .. "obs.preview", buffer, 8192)
    local now = obs.os_gettime_ns()
    if size > 0 then
        local text = ffi.string(buffer, size):gsub("\r", "")
        local token, issued, mode, mic, app =
            text:match("^(%d+)\n(%d+)\n([%a-]+)\n([^\n]*)\n([^\n]*)\n$")
        if issued and math.abs(os.time() - tonumber(issued)) <= 3 then
            if mode == "app" or mode == "system" or mode == "mic-only" then
                preview = {token=token, mode=mode, mic=mic, app=app, expires=now + 5000000000}
            elseif mode == "off" then
                preview = nil
            end
        end
    end
    if preview and now >= preview.expires then preview = nil end
    if not preview or (phase ~= "idle" and not phase:match("^error:")) then
        if preview_route then clear_sources() end
        return
    end
    -- Preview each available source independently. A missing call app still
    -- permits the user to check the microphone before selecting another app.
    local mic = preview.mic
    if mic == "default" then mic = catalogue.default_mic end
    if not (catalogue.microphones or {})[mic] then mic = nil end
    local remote
    if preview.mode == "app" then
        remote = (catalogue.apps or {})[preview.app]
    elseif preview.mode == "system" and (catalogue.outputs or {})[catalogue.default_output] then
        remote = catalogue.default_output
    end
    if not preview_route or preview_route.mode ~= preview.mode or preview_route.mic ~= mic or
       preview_route.remote ~= remote or (preview_route.retry and now >= preview_route.retry) then
        clear_sources()
        preview_route = {mode=preview.mode, mic=mic, remote=remote}
        local mic_ok = not mic or add_input(3, preview.mode, mic, true)
        local remote_ok = not remote or add_input(1, preview.mode, remote, true)
        if not mic_ok or not remote_ok then preview_route.retry = now + 3000000000 end
        meters.meter_start()
    end
    local left = meters.meter_peak(0)
    if not mic_has_data() then left = -99900 end
    local right = meters.meter_peak(1)
    if preview.mode == "app" and sources[1] and not fixture_mic and not app_connected() then right = -99900 end
    write(control .. "obs.preview-levels", string.format("%s %d %d\n", preview.token, left, right))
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
    if check then
        local parent, name = session_path:gsub("\\", "/"):lower():match("^(.*)/([^/]+)$")
        if parent ~= check_directory:gsub("\\", "/"):lower() or not name:match("^check%-.*%.mkv$") then
            return false
        end
    end
    if discard and discard_marked then return true end
    local suffix = discard and ".discard" or (check and ".check" or ".ready")
    local extra = recording_mode == "app" and app_id .. "\n" or ""
    local ok = write(session_path .. suffix, discard and "CallCapture F4 discard\n" or
                     "OBS stopped\n" .. recording_mode .. "\n" .. extra)
    if discard and ok then
        discard_marked = true
        if check then meters.cc_remove(session_path .. ".check") end
    end
    return ok
end

local function reset_session()
    live, stopping, preparing, requested, discard, discard_marked = false, false, false, false, false, false
    stop_since, session_path, start_error, last_mic_stamp = nil, nil, nil, nil
    waiting_for_live_audio = false
    check, check_started, check_finished = false, nil, nil
    previous_path = obs.obs_frontend_get_last_recording()
    started_at = os.time()
end

local function choose_destination()
    local config = obs.obs_frontend_get_profile_config()
    local folder = check and check_directory or recordings_directory
    local format = check and "Check-%CCYY-%MM-%DD-%hh-%mm-%ss" or "%CCYY-%MM-%DD/Call-%hh-%mm-%ss"
    obs.config_set_string(config, "AdvOut", "RecFilePath", folder)
    obs.config_set_string(config, "Output", "FilenameFormatting", format)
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
        clear_sources()
        for channel = 1, 6 do obs.obs_set_output_source(channel, nil) end
        phase = "idle"
    elseif e == obs.OBS_FRONTEND_EVENT_RECORDING_STARTING then
        if not requested then
            if preview_route then clear_sources() end
            reset_session()
            start_error = "Start recording from CallCapture so the microphone can be checked."
        end
        phase = discard and "discarding" or "starting"
    elseif e == obs.OBS_FRONTEND_EVENT_RECORDING_STARTED then
        live = true
        if check then check_started = obs.os_gettime_ns() end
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
        clear_sources()
        local output = obs.obs_frontend_get_recording_output()
        local err = output and obs.obs_output_get_last_error(output)
        if output then obs.obs_output_release(output) end
        local last = obs.obs_frontend_get_last_recording()
        if live and not session_path and last and last ~= previous_path and last:lower():match("%.mkv$") then
            session_path = last
        end
        local saved = live and (discard or (stopping and not start_error and (not err or err == ""))) and mark_finished()
        if saved and check then check_finished = os.time() end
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
    -- A refresh request is a separate mailbox, so it can never replace a
    -- pending save or discard. Fixture controls cannot affect real inputs.
    local request = ffi.new("char[32]")
    local changed = meters.cc_read(control .. "obs.refresh", request, 32) > 0
    if fixture_mic then
        local size = meters.cc_read(control .. "fixture-health.command", request, 32)
        if size > 0 then
            local value = ffi.string(request, size):match("^([%a-]+)%s*$")
            if value == "ok" or value == "app-missing" or value == "mic-missing" or value == "output-missing" then
                fixture_health, changed = value, true
            end
        end
    end
    if changed or ticks % 24 == 1 then refresh_catalogue() end
    poll_preview()
    if check_started and live and not stopping and obs.os_gettime_ns() - check_started >= 10000000000 then
        request_stop()
    end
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
    elseif preparing and mic_has_data() and health() == "ok" then
        preparing, requested = false, true
        started_at = os.time()
        obs.obs_frontend_recording_start()
    elseif (phase == "starting" or (discard and requested and not live)) and os.time() - started_at > 8
       and not obs.obs_frontend_recording_active() then
        local issue = health()
        clear_sources()
        if preparing and (issue == "app-unconnected" or issue == "app-missing") then
            phase = "error: Could not connect to the selected call app. Reopen it or choose another."
        elseif preparing then phase = "error: No audio from the selected microphone. Check Windows input."
        else phase = "error: OBS could not start recording" end
        preparing, requested = false, false
    elseif stop_since and os.time() - stop_since >= 12 then
        if obs.obs_frontend_recording_active() then
            phase = discard and "discard delayed" or "save delayed"
        else
            -- The file may still be closing. Never queue an unconfirmed save.
            clear_sources()
            phase = "stop unconfirmed"
            stop_since = nil
        end
    end
    if ticks % 4 == 0 then status() end
    local command_path = control .. "obs.command"
    local buffer = ffi.new("char[8192]")
    local size = meters.cc_read(command_path, buffer, 8192)
    if size < 1 then return end
    local text = ffi.string(buffer, size):gsub("\r", "")
    local command, issued, input_id, requested_mode, token, selection =
        text:match("^([^\n]+)\n(%d+)\n([^\n]*)\n([^\n]+)\n(%d+)\n([^\n]*)\n?$")
    if not command then
        command, issued, input_id, requested_mode, token =
            text:match("^([^\n]+)\n(%d+)\n([^\n]*)\n([^\n]+)\n(%d+)\n?$")
    end
    issued = tonumber(issued)
    if not issued or math.abs(os.time() - issued) > 3 then return end
    if command == "discard-check" and check then
        -- The ten-second timer can already have asked OBS to stop, or OBS can
        -- have closed the file before this poll sees F4. Preserve the discard
        -- before removing the playable receipt. Never apply this command
        -- to a normal call, even if a stale panel sends it during recording.
        if stopping then
            discard = true
            if session_path then mark_finished() end
            phase = "discarding"
        elseif phase == "idle" and check_finished and issued <= check_finished + 3 then
            discard = true
            if not mark_finished() then phase = "error: Could not confirm sound check discard." end
        else
            command = "discard"
        end
    end
    if command == "quit" and not live and not preparing and not requested and not obs.obs_frontend_recording_active() then
        preview = nil
        if preview_route then clear_sources() end
        meters.cc_exit()
    elseif command == "discard" and preparing then
        clear_sources()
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
    elseif (command == "start" or command == "check") and
           (requested_mode == "app" or requested_mode == "system" or requested_mode == "browser" or requested_mode == "mic-only") and
           (phase == "idle" or phase:match("^error:")) and
           not obs.obs_frontend_recording_active() then
        reset_session()
        check = command == "check"
        microphone_id = input_id ~= "" and input_id or "default"
        app_id = requested_mode == "browser" and "firefox.exe" or selection
        recording_mode = requested_mode
        if capture_sources() then
            choose_destination()
            preparing = true
            phase = "starting"
        else
            clear_sources()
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
    recordings_directory = obs.obs_data_get_string(settings, "recordings_directory")
    check_directory = obs.obs_data_get_string(settings, "check_directory")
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
            cc_exit="void(*)(void)", cc_default_microphone="int(*)(char*,int)",
            cc_default_output="int(*)(char*,int)"}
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
    clear_sources()
    obs.timer_remove(poll)
    obs.obs_frontend_remove_event_callback(event)
    meters.cc_remove(control .. "obs.status")
    ffi.C.FreeLibrary(meters.handle)
    meters = nil
end
