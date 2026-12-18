-- ASCII Choir Live: a local, user-started preview for Synthesizer V Studio 1.
-- Only the generated preview document is accepted. The request file is plain
-- note data, never code. No network, subprocesses or clipboard access.
local projectFile = __PROJECT__
local folder = projectFile:match("^(.*/)")
local wavFile = folder .. "ASCII Choir WAV.svp"
local wavMode = false
local names = {"AC1 Kasane Teto", "AC2 GUMI AI", "AC3 Kasane Teto", "AC4 GUMI AI"}
local token, phase, duration, waitTicks = "-", "IDLE", 0, 0
local previous = {{}, {}, {}, {}}
local lastCommand, lastIdle = "", 0

function getClientInfo()
    return {name = "ASCII Choir Live", author = "ASCII Choir",
            versionNumber = 3, minEditorVersion = 68352}
end

local function current()
    local p = SV:getProject()
    if not p then return nil end
    local path = (p:getFileName() or ""):gsub("\\", "/")
    if path:lower() ~= (wavMode and wavFile or projectFile):lower() or p:getNumTracks() ~= 4 then return nil end
    for i, name in ipairs(names) do
        if p:getTrack(i):getName() ~= name then return nil end
    end
    return p
end

local function status(position)
    local f = assert(io.open(folder .. "status.txt", "wb"))
    f:write(string.format("%s %s %s %d OK\n", wavMode and "AC2" or "AC1", token, phase, position or 0))
    f:close()
end

local function command()
    local f = io.open(folder .. "request.txt", "rb")
    if not f then return "" end
    local header = f:read("*l") or ""
    f:close()
    return header
end

local function readNotes(header)
    local f = assert(io.open(folder .. "request.txt", "rb"))
    local data = f:read(16777216) or ""
    f:close()
    assert(data:sub(1, #header + 1) == header .. "\n" and data:sub(-5) == "\nEND\n")
    local groups = {{}, {}, {}, {}}
    local count = 0
    for line in data:sub(#header + 2, -5):gmatch("[^\n]+") do
        local track, at, len, key, gain, lyric =
            line:match("^([1-4])\t(%d+)\t(%d+)\t(%d+)\t(%-?%d+)\t([^\t\r\n]+)$")
        local notes = groups[tonumber(track)]
        at, len, key, gain = tonumber(at), tonumber(len), tonumber(key), tonumber(gain)
        count = count + 1
        assert(notes and count <= 10000 and len > 0 and at + len < 1.1e13)
        assert(key <= 127 and gain >= -4800 and gain <= 1200 and #lyric <= 1024)
        assert(#notes == 0 or notes[#notes].at + notes[#notes].len <= at)
        notes[#notes + 1] = {at = at, len = len, key = key, db = gain / 100, lyric = lyric}
    end
    return groups
end

-- Stop if a user has changed the notes since the last request. Never erase
-- existing content when the script is started on a saved, nonempty project.
local function checkGroups(p)
    for i, old in ipairs(previous) do
        local track = p:getTrack(i)
        assert(track:getNumGroups() == 1)
        local group = track:getGroupReference(1):getTarget()
        assert(group:getNumNotes() == #old)
        for j, note in ipairs(old) do
            local n = group:getNote(j)
            assert(n:getPitch() == note.key and n:getOnset() == note.at and
                n:getDuration() == note.len and n:getLyrics() == note.lyric)
        end
    end
end

local function replace(p, groups, dry)
    checkGroups(p)
    for i, notes in ipairs(groups) do
        local g = p:getTrack(i):getGroupReference(1):getTarget()
        local loudness = g:getParameter("loudness")
        for n = g:getNumNotes(), 1, -1 do g:removeNote(n) end
        if #previous[i] > 0 then loudness:remove(0, 11000000000000) end
        for _, v in ipairs(notes) do
            local n = SV:create("Note")
            n:setOnset(v.at)
            n:setDuration(v.len)
            n:setPitch(v.key)
            n:setLyrics(v.lyric)
            g:addNote(n)
            -- Dry WAVs are mixed locally. Adding thousands of zero-valued
            -- automation points needlessly invalidates Studio's render cache.
            if not dry then
                loudness:add(v.at, v.db)
                if v.len > 2 then loudness:add(v.at + v.len - 1, v.db) end
            end
        end
    end
    previous = groups
end

local function stop(p)
    SV:getPlayback():stop()
    replace(p, {{}, {}, {}, {}})
    phase = "STOPPED"
    status()
end

local function poll()
    local p = current()
    if not p then return false end
    local playback = SV:getPlayback()
    local header = command()
    if header ~= lastCommand then
        lastCommand = header
        local action, id, ms = header:match("^(%u+) (%x+) (%d+)$")
        if (action == "PLAY" or (wavMode and action == "WAV")) and
            id and #id == 32 and tonumber(ms) <= 7200000 then
            token, duration = id, tonumber(ms)
            playback:stop()
            replace(p, readNotes(header), action == "WAV")
            playback:seek(0)
            -- A WAV request leaves the transport stopped. Studio's Render
            -- panel writes the dry stems while the local mixer waits.
            phase, waitTicks = action == "WAV" and "READY" or "PREPARING", 16
            status()
        elseif header == "STOP " .. token and phase ~= "STOPPED" then
            stop(p)
        end
    end
    if phase == "PREPARING" then
        waitTicks = waitTicks - 1
        if waitTicks <= 0 then
            playback:play()
            phase, waitTicks = "STARTING", 60
        end
    elseif phase == "STARTING" or phase == "PLAYING" then
        local pos = math.floor(playback:getPlayhead() * 1000 + 0.5) - 1000
        if playback:getStatus() == "playing" and pos < duration then
            phase = "PLAYING"
            status(pos)
        elseif phase == "STARTING" and waitTicks > 0 then
            waitTicks = waitTicks - 1
        else
            stop(p)
        end
    else
        lastIdle = lastIdle + 1
        if lastIdle >= 10 then status(); lastIdle = 0 end
    end
    return true
end

local function tick()
    local ok, keep = pcall(poll)
    if not ok then
        phase = "ERROR"
        pcall(status)
        SV:showMessageBox("ASCII Choir Live", tostring(keep))
    end
    if ok and not keep then
        phase = "OFFLINE"
        pcall(status)
    end
    if not ok or not keep then
        SV:finish()
        return
    end
    local idle = phase == "IDLE" or phase == "STOPPED"
    SV:setTimeout(idle and 100 or 40, tick)
end

function main()
    local project = SV:getProject()
    wavMode = project and (project:getFileName() or ""):gsub("\\", "/"):lower() == wavFile:lower()
    local p = current()
    if not p or not pcall(checkGroups, p) then
        SV:showMessageBox("ASCII Choir Live", "请先打开专用的空白试听工程。\n" .. projectFile)
        SV:finish()
        return
    end
    local axis = p:getTimeAxis()
    if math.abs(axis:getSecondsFromBlick(SV.QUARTER) - 0.5) > 0.00001 then
        SV:showMessageBox("ASCII Choir Live", "请将专用试听工程保持在 120 BPM。")
        SV:finish()
        return
    end
    lastCommand = command()
    status()
    tick()
end
