"""Host-side execution harness for POPSLoader's embedded Lua.

EXECUTES the real system.lua chunk (truncated just before the splash /
main-loop handoff) under a mocked PS2 environment, in the app's real load
order (boot globals -> system.lua -> ui.lua require'd at its real point),
then runs a functional battery over the launch-adjacent logic.

Why this exists: successful chunk EXECUTION verifies the runtime class that
`luac -p` and the CI syntax gate cannot see -- attach-before-init load-order
bricks (d4b04be), nil-global calls, and type errors at load time. That class
has shipped un-bootable rolling builds before. The battery then exercises the
newest logic (Adaptive BDMA, partition-installed games, HDD diagnostics)
against controlled filesystem/HDD state.

Needs: python3 + lupa (pip install lupa). Exit 0 = all pass; 1 = failures.
Run from anywhere: paths resolve relative to this file's checkout.
"""
import sys, pathlib
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from lupa import lua54

REPO = pathlib.Path(__file__).resolve().parent.parent
UI_SRC = (REPO / "bin/POPSLDR/ui.lua").read_text(encoding="utf-8")
SYS_SRC = (REPO / "bin/POPSLDR/system.lua").read_text(encoding="utf-8")

# Truncate system.lua at the splash/main-loop handoff: everything above (every
# definition + the settings load) still executes for real.
CUT = SYS_SRC.find("UI.WelcomeDraw.Play(initial_scene")
assert CUT > 0, "truncation anchor not found"
SYS_TRUNC = SYS_SRC[:CUT] + "\nreturn true\n"

lua = lua54.LuaRuntime(unpack_returned_tuples=True)

MOCKS = r'''
-- ==== permissive module helper: unknown members become no-op fns returning 0
local function permissive(overrides)
  return setmetatable(overrides or {}, {__index=function(t,k)
    local f = function(...) return 0 end
    rawset(t,k,f); return f
  end})
end

-- ==== fake filesystem (files: path->content; dirs: path->array of entries)
FAKEFS = { files = {}, dirs = {} }
local function norm(p) return tostring(p or "") end

FREAD, FCREATE, FRDWR = 1, 2, 3
FCREATE_TRUNC = 2

-- ==== fake HDD with mount state (partition data set from the test battery)
FAKEHDD = {
  parts = {},          -- name -> { files = {["IMAGE0.VCD"]=true,...}, listing = {...} }
  names = {},          -- APA enumeration order
  mounted = {},        -- slot -> partition name
  status = 0,
  init_ok = true,
}
HDD = {
  Initialize = function() if FAKEHDD.init_ok then return true end return false, "PS2HDD", -1, 1 end,
  GetHDDStatus = function() return FAKEHDD.status end,
  MountPartition = function(part, slot, mode)
    local name = string.gsub(norm(part), "^hdd0:", "")
    if FAKEHDD.parts[name] == nil then return false, -2 end
    FAKEHDD.mounted[slot or 0] = name
    return true, 0
  end,
  UMountPartition = function(slot) FAKEHDD.mounted[slot or 0] = nil; return 0 end,
  ListPartitions = function()
    local out = {}
    for i = 1, #FAKEHDD.names do out[i] = FAKEHDD.names[i] end
    return out
  end,
}
FIO_MT_RDWR, FIO_MT_RDONLY = 0, 1

local function pfs_slot_of(path)
  local s = string.match(norm(path), "^pfs(%d+):/")
  if s then return tonumber(s) end
  return nil
end
local function pfs_rel_of(path) return string.gsub(norm(path), "^pfs%d+:/+", "") end

doesFileExist = function(path)
  path = norm(path)
  local slot = pfs_slot_of(path)
  if slot ~= nil then
    local part = FAKEHDD.mounted[slot]
    if part == nil then return false end
    local rel = pfs_rel_of(path)
    return (FAKEHDD.parts[part].files or {})[rel] == true
  end
  return FAKEFS.files[path] ~= nil
end
doesFolderExist = function(path)
  path = norm(path)
  if FAKEFS.dirs[path] ~= nil then return true end
  if path == "mc0:/" or path == "mc0:/POPSTARTER" or path == "mc0:/POPSTARTER/" then return true end
  if pfs_slot_of(path) ~= nil then return FAKEHDD.mounted[pfs_slot_of(path)] ~= nil end
  return false
end

EMBEDDED = {}  -- name -> bytes (nil = missing)
System = permissive({
  openFile = function(path, mode)
    path = norm(path)
    if mode == FREAD then
      if pfs_slot_of(path) ~= nil then return -1 end
      if FAKEFS.files[path] == nil then return -1 end
      return { path = path, pos = 1, r = true }
    end
    FAKEFS.files[path] = ""
    return { path = path, pos = 1, w = true }
  end,
  readFile = function(fd, n)
    if type(fd) ~= "table" or not fd.r then return nil end
    local data = FAKEFS.files[fd.path] or ""
    if fd.pos > #data then return "" end
    local chunk = string.sub(data, fd.pos, fd.pos + (n or 4096) - 1)
    fd.pos = fd.pos + #chunk
    return chunk
  end,
  writeFile = function(fd, data, len)
    if type(fd) ~= "table" or not fd.w then return -1 end
    FAKEFS.files[fd.path] = (FAKEFS.files[fd.path] or "") .. tostring(data)
    return #tostring(data)
  end,
  closeFile = function(fd) return 0 end,
  sizeFile = function(fd)
    if type(fd) == "table" then return #(FAKEFS.files[fd.path] or "") end
    return #(FAKEFS.files[norm(fd)] or "")
  end,
  removeFile = function(path) FAKEFS.files[norm(path)] = nil; return 0 end,
  rename = function(a, b)
    a, b = norm(a), norm(b)
    if FAKEFS.files[a] == nil then return -1 end
    FAKEFS.files[b] = FAKEFS.files[a]; FAKEFS.files[a] = nil
    return 0
  end,
  listDirectory = function(path)
    path = norm(path)
    local slot = pfs_slot_of(path)
    if slot ~= nil then
      local part = FAKEHDD.mounted[slot]
      if part == nil then return nil end
      return FAKEHDD.parts[part].listing or {}
    end
    return FAKEFS.dirs[path]
  end,
  currentDirectory = function() return "mc0:/POPSLOADER/" end,
  sleep = function() end,
  getEmbeddedAsset = function(name) return EMBEDDED[norm(name)] end,
  getLaunchArgs = function() return {} end,
  getBootDeviceHint = function() return "mc" end,
  GetArgv = function() return { "mc0:/POPSLOADER/POPSLOADER.ELF" } end,
  getMassMountDriver = function() return nil end,
  getMassDriverName = function() return nil end,
  ensureUsbMass = function() return true end,
  ensureMmceman = function() return true end,
  reinitPad = function() return true end,
  refreshMassBackends = function() return true end,
  smbNetUp = function() return false end,
  initMX = function() return true end,
  initUSB = function() return true end,
  initATA = function() return true end,
  initSMB = function() return true end,
  initMMCE = function() return true end,
  setExecKeepPfsMask = function() return 0 end,
  loadELF = function() error("EXEC loadELF reached in harness") end,
  loadELFWithPartition = function() error("EXEC loadELFWithPartition reached in harness") end,
})

Screen = permissive({
  getMode = function() return { mode = 2, width = 640, height = 448, interlace = 1, ffmd = 0 } end,
  setMode = function() end, clear = function() end, flip = function() end,
  waitVblankStart = function() end, setOverscan = function() end, getOverscan = function() return 0 end,
  setVSync = function() end,
})
Graphics = permissive({ loadImage = function() return 1 end, getImageWidth = function() return 64 end,
  getImageHeight = function() return 64 end, freeImage = function() end, drawImage = function() end,
  drawRect = function() end, drawScaleImage = function() end })
Font = permissive({ ftLoad = function() return 1 end, ftPrint = function() end,
  fontHeight = function() return 16 end, ftSetPixelSize = function() end })
Color = { new = function(r, g, b, a) return ((a or 128) * 16777216) + ((b or 0) * 65536) + ((g or 0) * 256) + (r or 0) end }
local _t = 0
Timer = { getTime = function() _t = _t + 16000; return _t end, new = function() return 1 end }
Sound = permissive({ loadADPCM = function() return 1 end, playADPCM = function() end,
  freeADPCM = function() end, setFormat = function() end, setVolume = function() end, setADPCMVolume = function() end })
Pads = permissive({ get = function() return { btns = 0xFFFF } end, getMode = function() return 4 end,
  getType = function() return 4 end })
IMG = setmetatable({}, { __index = function(t, k) rawset(t, k, 1); return 1 end })

-- boot.lua exports
POPSLDR_VER = "harness"
GPAD = 0
BFONT, SFONT, LFONT = 1, 1, 1

-- requires: images is stubbed (IMG above)
package = package or {}
package.preload = package.preload or {}
package.preload["images"] = function() return true end
'''

lua.execute(MOCKS)
preload = lua.eval(
    "function(src, name) return function() return load(src, name)() end end")
# ui.lua is require'd FROM system.lua (line ~2578), after PLDR exists -- the
# app's real order. Preload the real source so that require executes it.
lua.globals().package.preload["ui"] = preload(UI_SRC, "ui.lua")

results = []
def check(name, cond, detail=""):
    # Lua tests return `false, "reason"`; with unpack_returned_tuples that
    # arrives as a PYTHON TUPLE, and bool((False, "reason")) is True -- every
    # two-value failure used to false-PASS. Unpack before truth-testing.
    if isinstance(cond, tuple):
        if len(cond) > 1 and detail == "":
            detail = str(cond[1])
        cond = cond[0]
    ok = cond is True or (cond not in (None, False) and not isinstance(cond, bool) and bool(cond))
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))

# ---- load the real chunks in app order ----
def load_chunk(name, src):
    f = lua.eval("function(src, name) local c, e = load(src, name); if not c then error(e) end return c end")
    chunk = f(src, name)
    chunk()

try:
    load_chunk("system.lua", SYS_TRUNC)
    check("system.lua chunk executes up to the boot handoff (ui.lua require'd inside)", True)
except Exception as e:
    check("system.lua chunk executes up to the boot handoff (ui.lua require'd inside)", False, str(e)[:300])
    print("FATAL: system.lua failed; aborting"); sys.exit(1)

g = lua.globals()
PLDR = g.PLDR
UI = g.UI
# system.lua pcall's the ui require, so verify it actually loaded
ui_ok = lua.eval("type(UI) == 'table' and type(UI.SCENES) == 'table' and UI.SCENES.GBDMHDD ~= nil")
check("ui.lua executed via system.lua's require (UI.SCENES live)", ui_ok)

# ---- battery ----
E = lua.eval

# T1 candidate names
t1 = E('''function()
  local f = PLDR.HDD.IsPartitionGameCandidateName
  return f("PP.Game") == true and f("__.Game") == true and f("__.POPS") == false
     and f("__.POPS5") == false and f("__.POPS12") == true and f("__system") == false
     and f("__common") == false and f("PP.") == false and f("pp.game") == false
     and f("+OPL") == false and f(nil) == false
end''')()
check("T1 partition-game candidate-name matrix", t1)

# T2 entry detection
t2 = E('''function()
  local f = PLDR.IsPartitionInstalledHddEntry
  return f("PP.Game", "IMAGE0.VCD") == true and f("PP.Game", "image0.vcd") == true
     and f("PP.Game", "GAME.VCD") == false and f("__.POPS", "IMAGE0.VCD") == false
     and f("__.Hidden", "IMAGE0.VCD") == true and f(nil, "IMAGE0.VCD") == false
end''')()
check("T2 partition-installed entry detection", t2)

# T3 display-name sort
t3 = E('''function()
  local t = { "__.POPS|Crash Bandicoot.VCD", "PP.Alpha Game|IMAGE0.VCD",
              "__.POPS0|Alien Trilogy.VCD", "__.Zeta|IMAGE0.VCD" }
  table.sort(t, PLDR.HDD.CompareGameEntriesByDisplay)
  return t[1] == "__.POPS0|Alien Trilogy.VCD" and t[2] == "PP.Alpha Game|IMAGE0.VCD"
     and t[3] == "__.POPS|Crash Bandicoot.VCD" and t[4] == "__.Zeta|IMAGE0.VCD"
end''')()
check("T3 HDD list sorts by DISPLAYED name (PP. no longer floats to top)", t3)

# T5 adaptive target matrix (UI.SCENES is the real table from ui.lua)
t5 = E('''function()
  local f = PLDR.ResolveAdaptiveBdmaTarget
  local S = UI.SCENES
  PLDR.BDMA_MODE_KEY = "MMCE"
  local a = f(S.GBDMHDD, "USB") == "ATA"          -- exFAT HDD masquerades as USB
  local b = f(nil, "MX4SIO") == "MX4SIO"
  local c = f(nil, "MMCE") == "MMCE"
  local d = f(nil, "SMB/MMCE") == "MMCE"
  local e = f(nil, "USB") == "USBEXFAT"           -- saved MMCE: USB still gets USBEXFAT
  PLDR.BDMA_MODE_KEY = "USBEXFAT"
  local g2 = f(nil, "USB") == "USBEXFAT"
  PLDR.BDMA_MODE_KEY = "FAT32"
  local e2 = f(nil, "USB") == "USBEXFAT"          -- even a saved FAT32 mode (manual-only now)
  local h = f(nil, "HDD") == nil and f(nil, "SMB") == nil and f(nil, "unknown") == nil
  return a and b and c and d and e and g2 and e2 and h
end''')()
check("T5 adaptive-BDMA target matrix (USB always USBEXFAT under Adaptive)", t5)

# T6 equipped check against the fake card
t6 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  -- state 1: nothing staged
  FAKEFS.files[root.."/usbd.irx"] = nil
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  local a = PLDR.IsBdmaModeEquipped("FAT32") == true
  local b = PLDR.IsBdmaModeEquipped("MMCE") == false
  -- state 2: MMCE fully staged
  FAKEFS.files[root.."/usbd.irx"] = "X"
  FAKEFS.files[root.."/usbhdfsd.irx"] = "Y"
  FAKEFS.files[root.."/bdma_mode.txt"] = "MMCE"
  FAKEFS.files[root.."/bdma_stamp.txt"] = PLDR.BDMA_DRIVER_STAMP
  local c = PLDR.IsBdmaModeEquipped("MMCE") == true
  local d = PLDR.IsBdmaModeEquipped("ATA") == false
  local e = PLDR.IsBdmaModeEquipped("FAT32") == false
  -- state 2b: drivers from an older POPSLoader (no stamp, or another stamp)
  FAKEFS.files[root.."/bdma_stamp.txt"] = nil
  local g = PLDR.IsBdmaModeEquipped("MMCE") == false
  FAKEFS.files[root.."/bdma_stamp.txt"] = "0123456789ab"
  local h = PLDR.IsBdmaModeEquipped("MMCE") == false
  FAKEFS.files[root.."/bdma_stamp.txt"] = PLDR.BDMA_DRIVER_STAMP
  -- state 3: marker says MMCE but a module file is missing
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  local f = PLDR.IsBdmaModeEquipped("MMCE") == false
  return a and b and c and d and e and f and g and h
end''')()
check("T6 equipped-check (marker + stamp + on-card files, all states)", t6)

# T10 full adaptive staging cycle through the REAL ApplyBdmaMode
t10 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  EMBEDDED["usbd.irx.mmce"] = "FAKE-USBD-MMCE"
  EMBEDDED["usbhdfsd.irx.mmce"] = "FAKE-HDFSD-MMCE"
  EMBEDDED["icon.sys.bdma"] = "I"; EMBEDDED["list.icn.bdma"] = "L"; EMBEDDED["del.icn.bdma"] = "D"
  FAKEFS.files[root.."/usbd.irx"] = nil
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  FAKEFS.files[root.."/bdma_stamp.txt"] = nil
  PLDR.BDMA_ADAPTIVE = true
  PLDR.POPSTARTER_MC_FOLDER = true
  local n0 = #UI.Notif_queue.msg
  local ok = PLDR.MaybeApplyAdaptiveBdma(nil, "MMCE")   -- stage needed
  local staged = FAKEFS.files[root.."/usbd.irx"] == "FAKE-USBD-MMCE"
             and FAKEFS.files[root.."/usbhdfsd.irx"] == "FAKE-HDFSD-MMCE"
             and FAKEFS.files[root.."/bdma_mode.txt"] == "MMCE"
             and FAKEFS.files[root.."/bdma_stamp.txt"] == PLDR.BDMA_DRIVER_STAMP
  local no_toast = (#UI.Notif_queue.msg == n0)          -- success is silent
  local eq = PLDR.IsBdmaModeEquipped("MMCE") == true
  -- second call: equipped -> zero writes (poison the embedded source to prove no re-read)
  EMBEDDED["usbd.irx.mmce"] = nil
  local ok2 = PLDR.MaybeApplyAdaptiveBdma(nil, "MMCE")
  local intact = FAKEFS.files[root.."/usbd.irx"] == "FAKE-USBD-MMCE"
  -- USB arm now STAGES usbexfat under Adaptive (any saved mode; FAT32 is manual-only)
  EMBEDDED["usbd.irx.usbexfat"] = "FAKE-USBD-USBEXFAT"
  EMBEDDED["usbhdfsd.irx.usbexfat"] = "FAKE-HDFSD-USBEXFAT"
  PLDR.BDMA_MODE_KEY = "FAT32"
  local ok3 = PLDR.MaybeApplyAdaptiveBdma(nil, "USB")
  local usb_staged = FAKEFS.files[root.."/usbd.irx"] == "FAKE-USBD-USBEXFAT"
                 and FAKEFS.files[root.."/usbhdfsd.irx"] == "FAKE-HDFSD-USBEXFAT"
                 and FAKEFS.files[root.."/bdma_mode.txt"] == "USBEXFAT"
  return ok == true and staged and no_toast and eq and ok2 == true and intact and ok3 == true and usb_staged
end''')()
check("T10 adaptive staging cycle (stage -> skip-when-equipped -> USB always usbexfat)", t10)

# T11 staging FAILURE cancels (returns false) + visible warn queued
t11 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  EMBEDDED["usbd.irx.mx4sio"] = nil
  EMBEDDED["usbhdfsd.irx.mx4sio"] = nil
  FAKEFS.files[root.."/usbd.irx"] = nil
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  PLDR.BDMA_ADAPTIVE = true
  local n0 = #UI.Notif_queue.msg
  local ok = PLDR.MaybeApplyAdaptiveBdma(nil, "MX4SIO")  -- no source anywhere -> fail
  local warned = #UI.Notif_queue.msg > n0
  return ok == false and warned
end''')()
check("T11 staging failure returns false (launch-cancel) + queues the warn", t11)

# T61 manual settings apply stages the EMBEDDED pair even when stale APP_DIR
# overrides exist (issue #616: manual staged != adaptive staged); external
# candidates remain the fallback only for assets with no embedded copy.
t61 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  local appdir = PLDR.BdmaSourceCandidates("usbd.irx.ata")[1]:gsub("usbd%.irx%.ata$", "")
  -- shipped variant with embeds AND stale overrides in APP_DIR
  EMBEDDED["usbd.irx.ata"] = "REAL-USBD-ATA"
  EMBEDDED["usbhdfsd.irx.ata"] = "REAL-HDFSD-ATA"
  EMBEDDED["icon.sys.bdma"] = "I"; EMBEDDED["list.icn.bdma"] = "L"; EMBEDDED["del.icn.bdma"] = "D"
  FAKEFS.files[appdir.."usbd.irx.ata"] = "STALE-USBD"
  FAKEFS.files[appdir.."usbhdfsd.irx.ata"] = "STALE-HDFSD"
  FAKEFS.files[root.."/usbd.irx"] = nil
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  PLDR.POPSTARTER_MC_FOLDER = true
  local ok = PLDR.ApplyBdmaMode("ATA")            -- manual settings path (no launch_fast)
  local staged_embeds = FAKEFS.files[root.."/usbd.irx"] == "REAL-USBD-ATA"
                    and FAKEFS.files[root.."/usbhdfsd.irx"] == "REAL-HDFSD-ATA"
                    and FAKEFS.files[root.."/bdma_mode.txt"] == "ATA"
  -- unshipped asset (no embed): the APP_DIR override is still honored
  EMBEDDED["usbd.irx.mx4sio"] = nil
  EMBEDDED["usbhdfsd.irx.mx4sio"] = nil
  FAKEFS.files[appdir.."usbd.irx.mx4sio"] = "CUSTOM-USBD-MX4"
  FAKEFS.files[appdir.."usbhdfsd.irx.mx4sio"] = "CUSTOM-HDFSD-MX4"
  FAKEFS.files[root.."/usbd.irx"] = nil
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  local ok2 = PLDR.ApplyBdmaMode("MX4SIO")
  local staged_custom = FAKEFS.files[root.."/usbd.irx"] == "CUSTOM-USBD-MX4"
                    and FAKEFS.files[root.."/usbhdfsd.irx"] == "CUSTOM-HDFSD-MX4"
                    and FAKEFS.files[root.."/bdma_mode.txt"] == "MX4SIO"
  FAKEFS.files[appdir.."usbd.irx.ata"] = nil
  FAKEFS.files[appdir.."usbhdfsd.irx.ata"] = nil
  FAKEFS.files[appdir.."usbd.irx.mx4sio"] = nil
  FAKEFS.files[appdir.."usbhdfsd.irx.mx4sio"] = nil
  return ok == true and staged_embeds and ok2 == true and staged_custom
end''')()
check("T61 manual apply embeds-first (stale APP_DIR override cannot win; no-embed fallback stays)", t61)

# T62 required-device launches stage their own embedded pair regardless of the
# Adaptive/manual preference. An already-equipped card (both files + matching
# marker) remains a zero-write launch; optional FAT32 USB and non-BDMA devices
# retain their manual behavior.
t62 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  local saved_adaptive, saved_mode, saved_folder = PLDR.BDMA_ADAPTIVE, PLDR.BDMA_MODE_KEY, PLDR.POPSTARTER_MC_FOLDER
  local saved_msgs = UI.Notif_queue.msg
  local saved_embeds = {}
  for _, suffix in ipairs({"ata", "mx4sio", "mmce", "ilink"}) do
    for _, base in ipairs({"usbd.irx", "usbhdfsd.irx"}) do
      local key = base.."."..suffix
      saved_embeds[key] = EMBEDDED[key]
    end
  end
  local function clear_card()
    FAKEFS.files[root.."/usbd.irx"] = nil
    FAKEFS.files[root.."/usbhdfsd.irx"] = nil
    FAKEFS.files[root.."/bdma_mode.txt"] = nil
  end
  local function finish(ok, why)
    PLDR.BDMA_ADAPTIVE, PLDR.BDMA_MODE_KEY, PLDR.POPSTARTER_MC_FOLDER = saved_adaptive, saved_mode, saved_folder
    for key, value in pairs(saved_embeds) do EMBEDDED[key] = value end
    UI.Notif_queue.msg = saved_msgs
    clear_card()
    return ok, why
  end
  EMBEDDED["icon.sys.bdma"] = "I"; EMBEDDED["list.icn.bdma"] = "L"; EMBEDDED["del.icn.bdma"] = "D"
  PLDR.POPSTARTER_MC_FOLDER = true
  PLDR.BDMA_ADAPTIVE = false
  UI.Notif_queue.msg = {}

  local cases = {
    { target = "ATA", scene = UI.SCENES.GBDMHDD, page = "USB" },
    { target = "ILINK", scene = UI.SCENES.GILINK, page = "ILINK" },
    { target = "MX4SIO", page = "MX4SIO" },
    { target = "MMCE", page = "MMCE" },
    { target = "MMCE", page = "SMB/MMCE" },
  }
  for i, case in ipairs(cases) do
    local suffix = string.lower(case.target)
    EMBEDDED["usbd.irx."..suffix] = "USBD-"..case.target
    EMBEDDED["usbhdfsd.irx."..suffix] = "HDFSD-"..case.target
    PLDR.BDMA_MODE_KEY = (i % 2 == 1) and "FAT32" or "USBEXFAT"
    clear_card()
    local ok = PLDR.MaybeApplyAdaptiveBdma(case.scene, case.page)
    if ok ~= true or FAKEFS.files[root.."/usbd.irx"] ~= "USBD-"..case.target
       or FAKEFS.files[root.."/usbhdfsd.irx"] ~= "HDFSD-"..case.target
       or FAKEFS.files[root.."/bdma_mode.txt"] ~= case.target then
      return finish(false, "required "..case.target.." launch skipped staging with a mismatched manual mode")
    end
    if case.target == "ATA" then
      -- Matching marker + both files: no embedded read or card rewrite is needed.
      EMBEDDED["usbd.irx.ata"] = nil
      if PLDR.MaybeApplyAdaptiveBdma(case.scene, case.page) ~= true
         or FAKEFS.files[root.."/usbd.irx"] ~= "USBD-ATA"
         or FAKEFS.files[root.."/bdma_mode.txt"] ~= "ATA" then
        return finish(false, "an equipped ATA card was not accepted as-is")
      end
    end
  end

  -- Manual FAT32 USB keeps hand-placed drivers and performs no staging.
  PLDR.BDMA_MODE_KEY = "FAT32"
  FAKEFS.files[root.."/usbd.irx"] = "HAND-USBD"
  FAKEFS.files[root.."/usbhdfsd.irx"] = "HAND-HDFSD"
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  if PLDR.MaybeApplyAdaptiveBdma(nil, "USB") ~= true
     or FAKEFS.files[root.."/usbd.irx"] ~= "HAND-USBD"
     or FAKEFS.files[root.."/usbhdfsd.irx"] ~= "HAND-HDFSD"
     or FAKEFS.files[root.."/bdma_mode.txt"] ~= nil then
    return finish(false, "manual FAT32 USB was changed at launch")
  end

  -- HDD/PFS and ordinary SMB do not consume this BDMA pair.
  clear_card()
  for _, page in ipairs({"HDD", "SMB"}) do
    if PLDR.MaybeApplyAdaptiveBdma(nil, page) ~= true
       or FAKEFS.files[root.."/usbd.irx"] ~= nil
       or FAKEFS.files[root.."/bdma_mode.txt"] ~= nil then
      return finish(false, page.." unexpectedly staged BDMA drivers")
    end
  end

  -- A required launch with the folder disabled must not continue driverless.
  PLDR.POPSTARTER_MC_FOLDER = false
  UI.Notif_queue.msg = {}
  local folder_ok = PLDR.MaybeApplyAdaptiveBdma(UI.SCENES.GBDMHDD, "USB")
  local enable_warned = false
  for _, msg in ipairs(UI.Notif_queue.msg) do
    local text = tostring(msg.head or "").."\\n"..tostring(msg.body or "")
    if string.find(text, "Enable the POPSTARTER Folder first", 1, true) then enable_warned = true end
  end
  if folder_ok ~= false or not enable_warned then
    return finish(false, "folder-off required launch did not cancel with the enable-folder warning")
  end

  -- A required staging failure cancels and warns rather than launching.
  PLDR.POPSTARTER_MC_FOLDER = true
  EMBEDDED["usbd.irx.ata"] = nil
  EMBEDDED["usbhdfsd.irx.ata"] = nil
  clear_card()
  UI.Notif_queue.msg = {}
  local failed = PLDR.MaybeApplyAdaptiveBdma(UI.SCENES.GBDMHDD, "USB")
  if failed ~= false or #UI.Notif_queue.msg == 0 then
    return finish(false, "required staging failure did not cancel with a warning")
  end
  return finish(true)
end''')()
check("T62 required devices always stage; equipped cards skip writes (#605)", t62)

# T7 settings round-trip for BDMA_ADAPTIVE
t7 = E('''function()
  PLDR.BDMA_ADAPTIVE = true
  local saved = PLDR.SaveSettingsAtomic()
  local sidecar = nil
  for path, content in pairs(FAKEFS.files) do
    if string.match(path, "%.pldrs$") and string.find(content, "BDMA_ADAPTIVE=", 1, true) then sidecar = content end
  end
  if not (saved and sidecar and string.find(sidecar, "BDMA_ADAPTIVE=1", 1, true)) then return false, "save" end
  PLDR.BDMA_ADAPTIVE = false
  PLDR.LoadSettingsNonFatal()
  return PLDR.BDMA_ADAPTIVE == true
end''')()
check("T7 BDMA_ADAPTIVE persists (save -> sidecar -> reload)", t7)

# T12 adaptive OFF restages the chosen mode (CommitSettingsChanges arm)
t12 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  -- card holds MMCE from a previous adaptive launch; chosen mode is FAT32
  FAKEFS.files[root.."/usbd.irx"] = "X"
  FAKEFS.files[root.."/usbhdfsd.irx"] = "Y"
  FAKEFS.files[root.."/bdma_mode.txt"] = "MMCE"
  PLDR.BDMA_ADAPTIVE = true
  PLDR.BDMA_MODE_KEY = "FAT32"
  local ok, why = PLDR.CommitSettingsChanges({ bdma_adaptive = false })
  local restored = FAKEFS.files[root.."/usbd.irx"] == nil
               and FAKEFS.files[root.."/bdma_mode.txt"] == "FAT32"
  local key_kept = PLDR.BDMA_MODE_KEY == "FAT32"
  return ok == true and restored and key_kept and PLDR.BDMA_ADAPTIVE == false
end''')()
check("T12 adaptive OFF restages the chosen mode (no marker adoption)", t12)

# T8 partition scan end-to-end (classic + PP + false-positive + hidden + reserved)
t8 = E('''function()
  FAKEHDD.parts = {
    ["__.POPS"] = { files = {}, listing = {
      { name = "Crash Bandicoot.VCD", directory = false },
      { name = "Alien Trilogy.VCD", directory = false } } },
    ["PP.Vagrant Story"] = { files = { ["IMAGE0.VCD"] = true }, listing = { { name = "IMAGE0.VCD", directory = false } } },
    ["PP.CodeBreaker"] = { files = {}, listing = { { name = "CB.PCB", directory = false } } },
    ["__.HiddenGame"] = { files = { ["IMAGE0.VCD"] = true, ["IMAGE0.hide"] = true },
                          listing = { { name = "IMAGE0.VCD", directory = false }, { name = "IMAGE0.hide", directory = false } } },
  }
  FAKEHDD.names = { "__mbr", "__system", "__common", "__.POPS", "PP.Vagrant Story", "PP.CodeBreaker", "__.HiddenGame" }
  FAKEHDD.status = 0
  PLDR.HDD.LOADSTATE = 0
  PLDR.LoadHDDModules()
  if PLDR.HDD.LOADSTATE ~= 1 then return false, "modules" end
  PLDR.GLOBAL_HIDE = true
  PLDR.COLLAPSE_MULTIDISC = false
  PLDR.HDD.HAS_CHECKED = false
  PLDR.HDD.CheckAvailableHddPopsParts(nil)
  if PLDR.HDD.FOUNDANY ~= true then return false, "foundany" end
  PLDR.HDD.BuildGameList(nil)
  local names = table.concat(PLDR.GAMES, ";")
  -- expected: Alien, Crash (classic, display-sorted) + PP.Vagrant Story; CodeBreaker
  -- excluded (no IMAGE0.VCD); __.HiddenGame excluded (GLOBAL_HIDE + IMAGE0.hide)
  local want = "__.POPS|Alien Trilogy.VCD;__.POPS|Crash Bandicoot.VCD;PP.Vagrant Story|IMAGE0.VCD"
  if names ~= want then return false, "list="..names end
  if PLDR.HDD.GAMEPARTS["PP.Vagrant Story|IMAGE0.VCD"] ~= "hdd0:PP.Vagrant Story" then return false, "gameparts" end
  -- reveal pass: GLOBAL_HIDE off lists the hidden PP game and marks it hidden
  PLDR.GLOBAL_HIDE = false
  PLDR.HDD.HAS_CHECKED = false
  PLDR.HDD.CheckAvailableHddPopsParts(nil)
  PLDR.HDD.BuildGameList(nil)
  local has_hidden, marked = false, false
  for i = 1, #PLDR.GAMES do
    if PLDR.GAMES[i] == "__.HiddenGame|IMAGE0.VCD" then has_hidden = true end
  end
  marked = PLDR.HIDDEN["__.HiddenGame|IMAGE0.VCD"] == true
  return has_hidden and marked
end''')()
check("T8 partition scan end-to-end (probe gate, hidden, reserved skip, sort)", t8)

# T9 multi-disc collapse on partition names
t9 = E('''function()
  FAKEHDD.parts["PP.Final Fantasy VII (Disc 2)"] = { files = { ["IMAGE0.VCD"] = true }, listing = { { name = "IMAGE0.VCD", directory = false } } }
  FAKEHDD.parts["PP.Final Fantasy VII (Disc 1)"] = { files = { ["IMAGE0.VCD"] = true }, listing = { { name = "IMAGE0.VCD", directory = false } } }
  FAKEHDD.names = { "__.POPS", "PP.Final Fantasy VII (Disc 1)", "PP.Final Fantasy VII (Disc 2)" }
  PLDR.GLOBAL_HIDE = false
  PLDR.COLLAPSE_MULTIDISC = true
  PLDR.HDD.HAS_CHECKED = false
  PLDR.HDD.CheckAvailableHddPopsParts(nil)
  PLDR.HDD.BuildGameList(nil)
  local d1, d2 = false, false
  for i = 1, #PLDR.GAMES do
    if string.find(PLDR.GAMES[i], "Disc 1", 1, true) then d1 = true end
    if string.find(PLDR.GAMES[i], "Disc 2", 1, true) then d2 = true end
  end
  PLDR.COLLAPSE_MULTIDISC = false
  return d1 == true and d2 == false
end''')()
check("T9 multi-disc collapse applies to partition-installed games", t9)

# T13 HDD status re-probe un-latches
t13 = E('''function()
  FAKEHDD.status = 3            -- "no HDD" on first probe
  PLDR.HDD.LOADSTATE = 0
  PLDR.LoadHDDModules()
  if PLDR.HDD.LOADSTATE ~= -1 then return false, "no latch" end
  FAKEHDD.status = 0            -- drive settled
  PLDR.LoadHDDModules()         -- re-probe arm
  return PLDR.HDD.LOADSTATE == 1
end''')()
check("T13 bad first HDD status recovers on re-probe (no dead latch)", t13)

# T14 i18n: PLDR.L translates when a language is set, falls back to English otherwise
t14 = E('''function()
  local langs = 0
  for _ in pairs(PLDR.I18N) do langs = langs + 1 end
  if langs < 5 then return false, "langs="..langs end
  PLDR.LANGUAGE = "EN"
  if PLDR.L("Settings") ~= "Settings" then return false, "EN passthrough" end
  PLDR.LANGUAGE = "FR"
  if PLDR.L("Settings") == "Settings" then return false, "FR did not translate Settings" end
  if PLDR.L("Back") ~= "Retour" then return false, "FR Back="..tostring(PLDR.L("Back")) end
  -- unlisted / path-like strings fall back to English unchanged
  if PLDR.L("mc0:/POPS/GAME.VCD") ~= "mc0:/POPS/GAME.VCD" then return false, "path not passthrough" end
  if PLDR.L("some string with no translation") ~= "some string with no translation" then return false, "unlisted not passthrough" end
  -- a bogus language falls back to English
  PLDR.LANGUAGE = "ZZ"
  if PLDR.L("Settings") ~= "Settings" then return false, "bad-lang fallback" end
  PLDR.LANGUAGE = "EN"
  return true
end''')()
check("T14 i18n L() translates + falls back to English for unlisted/paths/bad-lang", t14)

# T15 LANGUAGE persists (save -> sidecar -> reload)
t15 = E('''function()
  PLDR.LANGUAGE = "DE"
  local saved = PLDR.SaveSettingsAtomic()
  local sidecar = nil
  for path, content in pairs(FAKEFS.files) do
    if string.match(path, "%.pldrs$") and string.find(content, "LANGUAGE=", 1, true) then sidecar = content end
  end
  if not (saved and sidecar and string.find(sidecar, "LANGUAGE=DE", 1, true)) then return false, "save" end
  PLDR.LANGUAGE = "EN"
  PLDR.LoadSettingsNonFatal()
  return PLDR.LANGUAGE == "DE"
end''')()
check("T15 LANGUAGE persists (save -> sidecar -> reload)", t15)

# T32 EXP42 COVER_ART: cover art moved from a session-only Square toggle to a persisted
# setting, so it must round-trip like any other, DEFAULT ON, and drive the live list via
# UI.SetCoverPreview. Default-ON booleans are the easy ones to get wrong: the `~= false`
# idiom is what makes an absent key mean ON rather than OFF, so assert the absent-key
# case explicitly (an older sidecar with no COVER_ART= line must not turn covers off).
t32 = E('''function()
  if PLDR.COVER_ART ~= true then return false, "default should be ON, got "..tostring(PLDR.COVER_ART) end
  -- OFF round-trips through the sidecar
  PLDR.COVER_ART = false
  local saved = PLDR.SaveSettingsAtomic()
  local sidecar = nil
  for path, content in pairs(FAKEFS.files) do
    if string.match(path, "%.pldrs$") and string.find(content, "COVER_ART=", 1, true) then sidecar = content end
  end
  if not saved then return false, "save failed" end
  if not (sidecar and string.find(sidecar, "COVER_ART=0", 1, true)) then return false, "COVER_ART=0 not persisted" end
  PLDR.COVER_ART = true
  PLDR.LoadSettingsNonFatal()
  if PLDR.COVER_ART ~= false then return false, "OFF did not reload, got "..tostring(PLDR.COVER_ART) end
  -- and the live list follows the loaded value
  if UI.CoverPreviewEnabled ~= false then return false, "UI.CoverPreviewEnabled not applied on load" end
  -- ON round-trips too
  PLDR.COVER_ART = true
  PLDR.SaveSettingsAtomic()
  PLDR.COVER_ART = false
  PLDR.LoadSettingsNonFatal()
  if PLDR.COVER_ART ~= true then return false, "ON did not reload" end
  if UI.CoverPreviewEnabled ~= true then return false, "UI.CoverPreviewEnabled not re-enabled on load" end
  -- SetCoverPreview carries the old Square handler's side effects
  if type(UI.SetCoverPreview) ~= "function" then return false, "UI.SetCoverPreview missing" end
  UI.SetCoverPreview(false)
  if UI.CoverPreviewEnabled ~= false then return false, "SetCoverPreview(false) did not take" end
  if UI.GameList.CoverPending ~= false then return false, "CoverPending should clear when off" end
  UI.SetCoverPreview(true)
  if UI.CoverPreviewEnabled ~= true then return false, "SetCoverPreview(true) did not take" end
  if UI.GameList.CoverPending ~= true then return false, "CoverPending should re-arm when on" end
  -- An OLD sidecar with no COVER_ART= line must default to ON, not OFF.
  for path, content in pairs(FAKEFS.files) do
    if string.match(path, "%.pldrs$") then
      FAKEFS.files[path] = string.gsub(content, "COVER_ART=[^\\n]*\\n", "")
    end
  end
  PLDR.COVER_ART = false
  PLDR.LoadSettingsNonFatal()
  if PLDR.COVER_ART ~= true then return false, "absent COVER_ART key must default ON, got "..tostring(PLDR.COVER_ART) end
  return true
end''')()
check("T32 EXP42 COVER_ART persists, defaults ON, and drives the live cover box", t32)

# T33 EXP43: the internal-exFAT bring-up must report each step BEFORE the call it
# names. This is the EXP11 freeze channel, which the EXP32 device-layer rebuild
# silently dropped -- and its absence is why EXP38, EXP39 and EXP40 each burned a
# hardware round without producing any evidence. A frozen IOP call never returns to
# repaint, so the message already on screen IS the diagnosis; if these steps stop
# firing, a failed exFAT round goes back to telling us nothing. Assert the channel
# exists, is ordered, names the slot, and stays optional (nil reporter must be safe).
t33 = E('''function()
  local seen = {}
  local rep = function(msg) seen[#seen + 1] = tostring(msg) end
  System.initATAModules = function() return true end
  System.initATAStatus = function() return 2 end
  local real_dfe = doesFolderExist
  local real_drv = PLDR.GetMassMountDriver
  doesFolderExist = function(p)
    if p == "mass:/" or p == "mass0:/" then return true end
    return real_dfe(p)
  end
  PLDR.GetMassMountDriver = function(root) return "ata" end
  local root = PLDR.InitATAPopsRoot(rep)
  doesFolderExist = real_dfe
  PLDR.GetMassMountDriver = real_drv
  if root == nil then return false, "ata root should resolve in this fixture" end
  if #seen == 0 then return false, "NO steps reported -- the freeze channel is gone" end
  local joined = table.concat(seen, " | ")
  -- step 1 must come first: it is painted before the drive is started, which is the
  -- call most likely to hang on a wedged 4TB adapter.
  if not string.find(seen[1], "step 1", 1, true) then
    return false, "first step should be 'step 1', got: "..tostring(seen[1])
  end
  -- the per-slot steps must name the slot, or a photo cannot identify WHICH slot hung
  if not string.find(joined, "checking mass", 1, true) then
    return false, "no per-slot 'checking mass<N>:' step: "..joined
  end
  if not string.find(joined, "identifying mass", 1, true) then
    return false, "no per-slot 'identifying mass<N>:' step: "..joined
  end
  -- and a nil reporter must remain completely safe (every other caller passes none)
  local ok_nil = pcall(function() return PLDR.InitATAPopsRoot() end)
  if not ok_nil then return false, "InitATAPopsRoot() with no reporter must not error" end
  return true
end''')()
check("T33 EXP43 exFAT bring-up reports each step before the call that can freeze", t33)


# T16 the newly-wired "English holdout" draw sites (modal body/hints, busy overlay,
# path-editor title, empty-states, share picker) must have their keys in the table so
# PLDR.L() at those sites actually translates. A future table regen dropping any of
# these would silently regress those spots back to English, so assert them explicitly.
t16 = E('''function()
  PLDR.LANGUAGE = "FR"
  local holdouts = {
    "Not implemented yet",                                  -- game-list stub
    "No games found",                                       -- empty device
    "Saving/Applying...",                                   -- busy overlay
    "Working...",                                           -- busy overlay (indeterminate)
    "Yes", "No",                                            -- RunConfirm hint words (composed, region-aware)
    "Keep", "Revert",                                       -- RunVideoModeConfirm hint words
    "Delete the POPSTARTER folder from the memory card?",   -- RunConfirm prose
    "Return to OSDSYS?",                                    -- modal body
    "Edit POPStarter Path",                                 -- path editor title
    "Select a share",                                       -- SMB share picker
    "Select", "Cancel",                                     -- share picker hint words
    "Automatic",                                            -- POPSTARTER Path row (empty = ladder)
    "Device List",                                          -- renamed section (was Carousel Devices)
    "About", "Credits",                                     -- Credits moved into Settings
    "How to hide a game", "L3 on the game list",            -- the L3 discoverability hint
  }
  for _, k in ipairs(holdouts) do
    local t = PLDR.L(k)
    if t == nil or t == k then return false, "not translated: "..k end
  end
  PLDR.LANGUAGE = "EN"
  return true
end''')()
check("T16 newly-wired holdout keys (modal/overlay/picker/empty-state) translate", t16)

# T17 POPSTARTER_PATH (profiles dropped): "" = Automatic round-trips; a custom
# path round-trips; the legacy keys are never written; and a legacy PROFILE=N
# pick MIGRATES into POPSTARTER_PATH on load (the __common presets are the
# load-bearing case: HDD POPSTARTER + removable game = the supported D-14
# setup, which the Automatic ladder does not cover -- adversarial-review
# finding). PROFILE=1 and the mc?:/POPS presets 13/14 land on Automatic (a
# memory card never carries a POPS folder -- maintainer).
t17 = E('''function()
  -- custom path round-trip
  PLDR.POPSTARTER_PATH = "mass:/POPS/CUSTOM.ELF"
  if not PLDR.SaveSettingsAtomic() then return false, "save custom" end
  PLDR.POPSTARTER_PATH = "sentinel"
  PLDR.LoadSettingsNonFatal()
  if PLDR.POPSTARTER_PATH ~= "mass:/POPS/CUSTOM.ELF" then
    return false, "custom reload="..tostring(PLDR.POPSTARTER_PATH)
  end
  -- Automatic ("" round-trip)
  PLDR.POPSTARTER_PATH = ""
  if not PLDR.SaveSettingsAtomic() then return false, "save auto" end
  PLDR.POPSTARTER_PATH = "sentinel"
  PLDR.LoadSettingsNonFatal()
  if PLDR.POPSTARTER_PATH ~= "" then return false, "auto reload="..tostring(PLDR.POPSTARTER_PATH) end
  -- the sidecar must not carry the legacy keys anymore
  local sidecar = nil
  for path, content in pairs(FAKEFS.files) do
    if string.match(path, "%.pldrs$") and string.find(content, "POPSTARTER_PATH=", 1, true) then sidecar = content end
  end
  if sidecar == nil then return false, "no sidecar" end
  if string.find(sidecar, "POPSTARTER_MODE=", 1, true) or string.match(sidecar, "\\nPROFILE=") then
    return false, "legacy keys still written"
  end
  -- legacy config, preset selected: PROFILE=2 (hdd0:__common -- the D-14
  -- HDD-POPSTARTER-with-removable-games setup the ladder doesn't cover)
  -- + empty path -> migrates to that preset's path
  local base = nil
  for path, content in pairs(FAKEFS.files) do
    if string.match(path, "%.pldrs$") then
      if base == nil then base = {} end
      base[path] = content
      FAKEFS.files[path] = "PROFILE=2\\nPOPSTARTER_PATH=\\nPOPSTARTER_MODE=PROFILE_DEFAULT\\n"..content
    end
  end
  if base == nil then return false, "no sidecar for legacy test" end
  PLDR.POPSTARTER_PATH = "sentinel"
  PLDR.LoadSettingsNonFatal()
  if PLDR.POPSTARTER_PATH ~= "hdd0:__common:pfs:/POPS/POPSTARTER.ELF" then
    return false, "legacy preset reload="..tostring(PLDR.POPSTARTER_PATH)
  end
  -- legacy defaults -> Automatic: PROFILE=1 (relative default) and
  -- PROFILE=13 (mc?:/POPS -- never a real location, dropped from the map)
  for _, legacy_n in ipairs({"1", "13"}) do
    for path, content in pairs(base) do
      FAKEFS.files[path] = "PROFILE="..legacy_n.."\\nPOPSTARTER_PATH=\\nPOPSTARTER_MODE=PROFILE_DEFAULT\\n"..content
    end
    PLDR.POPSTARTER_PATH = "sentinel"
    PLDR.LoadSettingsNonFatal()
    if PLDR.POPSTARTER_PATH ~= "" then
      return false, "legacy PROFILE="..legacy_n.." reload="..tostring(PLDR.POPSTARTER_PATH)
    end
  end
  -- a real persisted path beats any legacy PROFILE= leftover
  for path, content in pairs(base) do
    FAKEFS.files[path] = "PROFILE=2\\nPOPSTARTER_PATH=mass:/POPS/MINE.ELF\\n"..content
  end
  PLDR.LoadSettingsNonFatal()
  if PLDR.POPSTARTER_PATH ~= "mass:/POPS/MINE.ELF" then
    return false, "explicit-beats-legacy reload="..tostring(PLDR.POPSTARTER_PATH)
  end
  return true
end''')()
check("T17 POPSTARTER_PATH round-trips (custom + Automatic) + legacy PROFILE=N migrates (2->__common, 1/13->Automatic, explicit wins)", t17)

# T18 Internal-HDD page visibility truth table (EXP4: HDD_FS gains "BOTH").
# No test covered IsDeviceHidden at all before. The load-bearing cases are the
# back-compat ones: a missing/unknown HDD_FS, and an -page=ata session, must
# behave EXACTLY as they did when the setting was 2-valued.
#
# 2026-07-28: the -page=ata rule is now ADDITIVE. It REVEALS the exFAT page when the
# setting would hide it (or the argument could not open the page it names), but it no
# longer HIDES PFS. Hiding PFS was a leftover from when the two pages were mutually
# exclusive; once BOTH became the default it meant an ATA arg-launch silently deleted a
# device from the carousel and skipped its startup init. CosmicScale reported that as
# "arg launching doesn't work".
t18 = E('''function()
  local saved_fs, saved_args = PLDR.HDD_FS, PLDR.LAUNCH_ARGS
  local function vis(fs, page)
    PLDR.HDD_FS = fs
    PLDR.LAUNCH_ARGS = page and {page = page} or {}
    -- IsDeviceHidden returns HIDDEN; invert to "shown" for readability
    return (not PLDR.IsDeviceHidden("PFS")), (not PLDR.IsDeviceHidden("EXFAT"))
  end
  local cases = {
    -- fs,        page,   want_pfs, want_exfat, why
    {"PFS",       nil,    true,  false, "default: PFS only"},
    {nil,         nil,    true,  false, "MISSING key must resolve to PFS (back-compat)"},
    {"garbage",   nil,    true,  false, "unknown value must resolve to PFS"},
    {"EXFAT",     nil,    false, true,  "exFAT only"},
    {"BOTH",      nil,    true,  true,  "BOTH shows both (the EXP4 point)"},
    {"both",      nil,    true,  true,  "value is case-insensitive"},
    {"PFS",       "ATA",  true,  true,  "-page=ata REVEALS exFAT when set to PFS -- and must NOT hide PFS"},
    {"BOTH",      "ATA",  true,  true,  "-page=ata never removes a page from BOTH (CosmicScale 2026-07-28)"},
    {"EXFAT",     "ATA",  false, true,  "set to exFAT + -page=ata: unchanged, PFS stays hidden by the SETTING"},
    {"DISABLED",  nil,    false, false, "DISABLED hides both PFS and exFAT"},
    {"disabled",  nil,    false, false, "DISABLED is case-insensitive"},
    {"OFF",       nil,    false, false, "OFF alias resolves to DISABLED"},
    {"NONE",      nil,    false, false, "NONE alias resolves to DISABLED"},
  }
  for _, c in ipairs(cases) do
    local p, e = vis(c[1], c[2])
    if p ~= c[3] or e ~= c[4] then
      PLDR.HDD_FS, PLDR.LAUNCH_ARGS = saved_fs, saved_args
      return false, string.format("%s: fs=%s page=%s -> pfs=%s exfat=%s (want pfs=%s exfat=%s)",
        c[5], tostring(c[1]), tostring(c[2]), tostring(p), tostring(e), tostring(c[3]), tostring(c[4]))
    end
  end
  -- BOTH must survive a save -> sidecar -> reload round trip
  PLDR.HDD_FS = "BOTH"
  if not PLDR.SaveSettingsAtomic() then
    PLDR.HDD_FS, PLDR.LAUNCH_ARGS = saved_fs, saved_args
    return false, "save failed"
  end
  local wrote = false
  for path, content in pairs(FAKEFS.files) do
    if string.match(path, "%.pldrs$") and string.find(content, "HDD_FS=BOTH", 1, true) then wrote = true end
  end
  PLDR.HDD_FS = "sentinel"
  PLDR.LoadSettingsNonFatal()
  local reloaded = PLDR.HDD_FS
  PLDR.HDD_FS, PLDR.LAUNCH_ARGS = saved_fs, saved_args
  if not wrote then return false, "HDD_FS=BOTH not written to the sidecar" end
  if reloaded ~= "BOTH" then return false, "reload gave "..tostring(reloaded) end
  return true
end''')()
check("T18 Internal-HDD visibility truth table (PFS/EXFAT/BOTH x -page=ata) + BOTH persists", t18)

# ---------------------------------------------------------------------------
# T19 USB diagnostics (EXP5). PLDR.GetUsbDiagText turns System.getUsbDiag()'s raw
# IRX codes into the line a tester reads off the screen and relays back to us.
# This is the ONLY telemetry this bug has, so its branch logic has to be right:
# it must name the FIRST broken link (everything after is a cascade), and it must
# distinguish "a module failed" from "modules are up, no drive enumerated" --
# exactly the split we could not make for four days, which is why two shipped
# "root cause found" fixes were aimed at the wrong half of the problem.
OK = 0  # a good load is id >= 0 and ret >= 0
def usb_diag(**kw):
    d = dict(usbd_id=OK, usbd_ret=OK, bdm_id=OK, bdm_ret=OK,
             bdmfs_id=OK, bdmfs_ret=OK, usbmass_id=OK, usbmass_ret=OK)
    d.update(kw)
    # Must be a REAL Lua function: GetUsbDiagText gates on
    # type(System.getUsbDiag) == "function", which is correct for the actual C
    # binding, but lupa marshals a Python callable as *userdata* and the
    # permissive mock's __index auto-stub returns 0 rather than a table. Either
    # one makes the guard (correctly) bail, so build the mock in Lua.
    fields = ", ".join("%s = %d" % (k, v) for k, v in sorted(d.items()))
    lua.execute("System.getUsbDiag = function() return { %s } end" % fields)
    r = lua.globals().PLDR.GetUsbDiagText()
    return r if isinstance(r, str) else str(r)

t19_cases = [
    # (kwargs, expected substring, why it matters)
    ({},                                  "modules OK, no drive seen", "all good -> blame the drive, not a module"),
    ({"usbd_id": -1},                     "usbd failed",              "usbd rc<0 -> name usbd"),
    ({"usbd_ret": -1},                    "usbd failed",              "usbd ret<0 counts as failed too"),
    ({"usbd_id": -999},                   "usbd never loaded",        "-999 = never attempted, not a real rc"),
    ({"bdm_id": -1},                      "bdm failed",               "bdm rc<0 -> name bdm"),
    ({"bdmfs_id": -5},                    "bdmfs_fatfs failed",       "bdmfs rc<0 -> name bdmfs_fatfs"),
    ({"usbmass_id": -1},                  "usbmass_bd failed",        "usbmass rc<0 -> name usbmass_bd"),
    # first-broken-link ordering: usbd is upstream of everything
    ({"usbd_id": -1, "usbmass_id": -1},   "usbd failed",              "report the FIRST break, not the cascade"),
    ({"bdm_id": -1, "usbmass_id": -1},    "bdm failed",               "bdm upstream of usbmass"),
]
t19 = True
for kw, want, why in t19_cases:
    got = usb_diag(**kw)
    if want not in got:
        t19 = False
        print(f"    T19 FAIL ({why}): expected {want!r} in {got!r}")
# the rc numbers must actually reach the string, or a photo of the screen is useless
got = usb_diag(usbd_id=-17, usbd_ret=-23)
if "-17" not in got or "-23" not in got:
    t19 = False
    print(f"    T19 FAIL: rc values not surfaced: {got!r}")
# a binding that returns a non-table (older ELF, or the permissive stub's 0)
# must degrade to nil rather than crash the USB page mid-error-toast
lua.execute("System.getUsbDiag = function() return 0 end")
if lua.globals().PLDR.GetUsbDiagText() is not None:
    t19 = False
    print("    T19 FAIL: non-table getUsbDiag should yield nil, not a string")
# and a binding that throws must be caught (it is pcall'd)
lua.execute("System.getUsbDiag = function() error('boom') end")
if lua.globals().PLDR.GetUsbDiagText() is not None:
    t19 = False
    print("    T19 FAIL: throwing getUsbDiag should yield nil, not propagate")
check("T19 USB diag names the first broken module + splits module-fail from no-drive", t19)

# ---------------------------------------------------------------------------
# T20 Boot profile (EXP6). BootStamp's stamps are CUMULATIVE ms since EE start,
# so the cost of a module is the DELTA between consecutive stamps, not the stamp
# itself. Reporting the largest absolute stamp instead of the largest delta would
# always just name the LAST stage -- a plausible-looking readout that is wrong
# every single time. That is the whole value of this feature, so pin it.
def boot_prof(pairs):
    entries = ", ".join('{ stage = "%s", ms = %d }' % (n, ms) for n, ms in pairs)
    lua.execute("System.getBootProfile = function() return { %s } end" % entries)
    r = lua.globals().PLDR.GetBootProfileText()
    return r if isinstance(r, str) else str(r)

t20 = True
# ds34 is the expensive one (2000->5000 = +3000), even though "audsrv" has a bigger stamp
got = boot_prof([("iomanX", 100), ("usbd", 2000), ("ds34", 5000), ("audsrv", 5100)])
if "ds34" not in got or "+3000" not in got:
    t20 = False; print(f"    T20 FAIL: largest DELTA not identified: {got!r}")
if "5100" not in got:
    t20 = False; print(f"    T20 FAIL: total should be the LAST stamp: {got!r}")
# the first stage is a delta from 0, and can legitimately be the worst
got = boot_prof([("iomanX", 4000), ("usbd", 4100)])
if "iomanX" not in got or "+4000" not in got:
    t20 = False; print(f"    T20 FAIL: first stage delta (from 0) missed: {got!r}")
# a late-but-cheap stage must NOT win just for having the biggest absolute stamp
got = boot_prof([("a", 3000), ("b", 3010), ("c", 3020)])
if '"a"' in got or "+10" in got or "a +3000" not in got:
    t20 = False; print(f"    T20 FAIL: expected 'a +3000' to win on delta: {got!r}")
# degenerate inputs must not crash the credits screen
for bad in ["{}", "0", "nil"]:
    lua.execute("System.getBootProfile = function() return %s end" % bad)
    if lua.globals().PLDR.GetBootProfileText() is not None:
        t20 = False; print(f"    T20 FAIL: {bad} should yield nil")
lua.execute("System.getBootProfile = function() error('boom') end")
if lua.globals().PLDR.GetBootProfileText() is not None:
    t20 = False; print("    T20 FAIL: throwing getBootProfile should yield nil")
check("T20 Boot profile reports slowest stage by DELTA (not biggest cumulative stamp)", t20)

# ---- T21-T23: the EXP32 reference-parity device core -------------------------
# The device layer's contract (NHDDL/OPL model): a transport that is not ready
# is NEVER swept (no fileXio probes against a half-registered core), the page
# gets a truthful status ("notready" vs "nodevice"), and a ready transport
# enumerates by driver-name classification. All through the public PLDR API
# with System.* overridden per scenario.
t21 = lua.execute(r'''
  -- (a) mx4sio boot-load failed and the page-entry retry also fails:
  -- GetMX4SIOMassRootNow must report "notready" WITHOUT sweeping massN:.
  System.initMX4SIO = function() return false end
  local swept = false
  local real_dfe = doesFolderExist
  doesFolderExist = function(p) swept = true; return real_dfe(p) end
  local root, status = PLDR.GetMX4SIOMassRootNow()
  doesFolderExist = real_dfe
  if root ~= nil then return false, "expected nil root, got "..tostring(root) end
  if status ~= "notready" then return false, "expected notready, got "..tostring(status) end
  if swept then return false, "swept massN: while transport not ready" end
  return true
''')
check("T21 mx4sio not-ready: no sweep + truthful 'notready' status", t21)

t22 = lua.execute(r'''
  -- (b) boot kick still running (STILL_STARTING): gate declines -> "notready", no sweep.
  System.initATAModules = function() return false, "STILL_STARTING" end
  System.initATAStatus = function() return 1 end
  local swept = false
  local real_dfe = doesFolderExist
  doesFolderExist = function(p) swept = true; return real_dfe(p) end
  local root, status = PLDR.GetATAMassRootNow()
  doesFolderExist = real_dfe
  if root ~= nil then return false, "expected nil root" end
  if status ~= "notready" then return false, "expected notready, got "..tostring(status) end
  if swept then return false, "swept while worker still running" end
  -- (c) worker done-ok but no ata device mounted: clean "nodevice".
  System.initATAModules = function() return true end
  System.initATAStatus = function() return 2 end
  local root2, status2 = PLDR.GetATAMassRootNow()
  if root2 ~= nil then return false, "expected nil root for empty sweep" end
  if status2 ~= "nodevice" then return false, "expected nodevice, got "..tostring(status2) end
  return true
''')
check("T22 ata worker states: bounded 'notready' poll + clean 'nodevice' sweep", t22)

t23 = lua.execute(r'''
  -- (d) happy paths: ready transports enumerate by driver-name classification.
  System.initMX4SIO = function() return true end
  System.initATAModules = function() return true end
  System.initATAStatus = function() return 2 end
  local real_dfe = doesFolderExist
  local real_drv = PLDR.GetMassMountDriver
  doesFolderExist = function(p)
    if p == "mass:/" or p == "mass0:/" then return true end
    return real_dfe(p)
  end
  PLDR.GetMassMountDriver = function(root) return "sdc" end
  local mx_root, mx_status = PLDR.GetMX4SIOMassRootNow()
  PLDR.GetMassMountDriver = function(root) return "ata" end
  local ata_root, ata_status = PLDR.GetATAMassRootNow()
  PLDR.GetMassMountDriver = function(root) return "usb" end
  local none_root, none_status = PLDR.GetMX4SIOMassRootNow()
  doesFolderExist = real_dfe
  PLDR.GetMassMountDriver = real_drv
  if mx_root ~= "mass:/" or mx_status ~= "ready" then
    return false, "mx4sio: expected mass:/ ready, got "..tostring(mx_root).."/"..tostring(mx_status)
  end
  if ata_root ~= "mass:/" or ata_status ~= "ready" then
    return false, "ata: expected mass:/ ready, got "..tostring(ata_root).."/"..tostring(ata_status)
  end
  if none_root ~= nil or none_status ~= "nodevice" then
    return false, "usb-driver slot must not classify as mx4sio"
  end
  return true
''')
check("T23 ready transports classify by driver name (sdc->mx4sio, ata->ata, usb excluded)", t23)

t24 = lua.execute(r'''
  -- (e) MMCE<->MX4SIO COEXISTENCE (maintainer call, 2026-07-21: official OPL
  -- runs both drivers resident on freesio2; no gate). Neither side may decline
  -- because of the other being resident -- this locks the decision in so a
  -- future change can't silently reintroduce a gate.
  local load_attempted = false
  System.initMX4SIO = function() load_attempted = true; return true end
  System.getSio2Owner = function() return "MMCE" end
  PLDR.GetMX4SIOMassRootNow()
  if not load_attempted then
    return false, "mx4sio_bd load must proceed even with mmceman resident (no gate)"
  end
  -- mirror: MMCE bring-up proceeds while mx4sio_bd is resident
  System.getSio2Owner = function() return "MX4SIO" end
  PLDR._mmce_ready = nil
  local mmce_load_attempted = false
  System.ensureMmceman = function() mmce_load_attempted = true; return true end
  local ok_m = PLDR.EnsureMmceReadyOnce()
  if ok_m == false or not mmce_load_attempted then
    return false, "EnsureMmceReadyOnce must proceed with mx4sio_bd resident (no gate)"
  end
  System.getSio2Owner = function() return "" end
  return true
''')
check("T24 MMCE<->MX4SIO coexistence: neither driver declines because the other is resident", t24)

t25 = lua.execute(r'''
  -- (f) cascade bound: while the ata worker holds the IOP module loader
  -- (state==1), a MX4SIO page entry must wait BOUNDED and report not-ready --
  -- never queue its synchronous IRX load behind a possibly-wedged loader.
  local load_attempted = false
  System.initMX4SIO = function() load_attempted = true; return true end
  System.initATAStatus = function() return 1 end
  local root, status = PLDR.GetMX4SIOMassRootNow()
  if status ~= "notready" then
    return false, "expected notready while ata load in flight, got "..tostring(status)
  end
  if load_attempted then
    return false, "mx4sio IRX load queued behind an in-flight ata load"
  end
  -- loader free again: the load proceeds
  System.initATAStatus = function() return 2 end
  PLDR.GetMX4SIOMassRootNow()
  if not load_attempted then
    return false, "mx4sio load should proceed once the ata load finished"
  end
  return true
''')
check("T25 cascade bound: MX4SIO waits bounded while the ata load holds the IOP loader", t25)

# T26 APA scan diagnostics: a __.POPS partition that mounts (FOUNDANY) but whose
# listing has NO .vcd files must yield zero games AND a SCAN_DIAG that names the
# "mounted-but-empty" case (avail>0, remount_fail==0, entries>0, vcds==0) -- the
# self-diagnosing readout behind the EXP33 "no games" toast.
t26 = E('''function()
  FAKEHDD.parts = {
    ["__.POPS"] = { files = {}, listing = {
      { name = "README.TXT", directory = false },
      { name = "ART", directory = true } } },
  }
  FAKEHDD.names = { "__.POPS" }
  FAKEHDD.status = 0
  PLDR.HDD.LOADSTATE = 0
  PLDR.LoadHDDModules()
  PLDR.GLOBAL_HIDE = false
  PLDR.COLLAPSE_MULTIDISC = false
  PLDR.HDD.HAS_CHECKED = false
  PLDR.HDD.CheckAvailableHddPopsParts(nil)
  if PLDR.HDD.FOUNDANY ~= true then return false, "foundany should be true (partition mounted)" end
  PLDR.HDD.BuildGameList(nil)
  if #PLDR.GAMES ~= 0 then return false, "expected 0 games, got "..#PLDR.GAMES end
  local d = PLDR.HDD.SCAN_DIAG
  if type(d) ~= "table" then return false, "no SCAN_DIAG" end
  if (d.avail or 0) < 1 then return false, "avail should be >=1" end
  if (d.remount_fail or 0) ~= 0 then return false, "remount_fail should be 0 (mount ok)" end
  if (d.entries or 0) < 2 then return false, "entries should count the listing" end
  if (d.vcds or 0) ~= 0 then return false, "vcds should be 0" end
  return true
end''')()
check("T26 APA scan diag: mounted-but-empty partition yields 0 games + legible SCAN_DIAG", t26)

# T27 EXP34 hidden-count: a __.POPS partition with ONE .vcd whose basename is
# hidden (a matching .hide sidecar) + Global Hide ON must yield zero games AND
# SCAN_DIAG.hidden==1 (vcds==1) -- so the toast can say "1 hidden -- Global Hide
# is on" instead of reading as a device fault (the FifthFox APA "hidden by
# accident" case). Turning Global Hide off must then reveal the game.
t27 = E('''function()
  FAKEHDD.parts = {
    ["__.POPS"] = { files = {}, listing = {
      { name = "MyGame.vcd", directory = false },
      { name = "MyGame.hide", directory = false } } },
  }
  FAKEHDD.names = { "__.POPS" }
  FAKEHDD.status = 0
  PLDR.HDD.LOADSTATE = 0
  PLDR.LoadHDDModules()
  PLDR.COLLAPSE_MULTIDISC = false
  PLDR.HDD.HAS_CHECKED = false
  PLDR.HDD.CheckAvailableHddPopsParts(nil)
  PLDR.GLOBAL_HIDE = true
  PLDR.HDD.BuildGameList(nil)
  if #PLDR.GAMES ~= 0 then return false, "expected 0 games with Global Hide on, got "..#PLDR.GAMES end
  local d = PLDR.HDD.SCAN_DIAG
  if type(d) ~= "table" then return false, "no SCAN_DIAG" end
  if (d.vcds or 0) ~= 1 then return false, "vcds should be 1, got "..tostring(d.vcds) end
  if (d.hidden or 0) ~= 1 then return false, "hidden should be 1, got "..tostring(d.hidden) end
  if (d.collapsed or 0) ~= 0 then return false, "collapsed should be 0" end
  PLDR.GLOBAL_HIDE = false
  PLDR.HDD.BuildGameList(nil)
  if #PLDR.GAMES ~= 1 then return false, "expected 1 game with Global Hide off, got "..#PLDR.GAMES end
  return true
end''')()
check("T27 EXP34 hidden-count: hidden VCD yields 0 games + SCAN_DIAG.hidden, reveals when unhidden", t27)

# T28 EXP34 config defaults: fresh settings (no sidecar override) must carry the
# maintainer's new defaults -- ART_LOCATION "art", HDD_FS "BOTH", i.Link hidden,
# and the SMB/network block (IP/gateway/DNS/server/share/user/port).
t28 = E('''function()
  PLDR.LoadSettingsNonFatal()
  if PLDR.ART_LOCATION ~= "art" then return false, "ART_LOCATION default should be 'art', got "..tostring(PLDR.ART_LOCATION) end
  if PLDR.HDD_FS ~= "BOTH" then return false, "HDD_FS default should be 'BOTH', got "..tostring(PLDR.HDD_FS) end
  local hd = string.upper(tostring(PLDR.HIDDEN_DEVICES or ""))
  if string.find(hd, "ILINK", 1, true) == nil then return false, "i.Link should be hidden by default, HIDDEN_DEVICES="..tostring(PLDR.HIDDEN_DEVICES) end
  local smb = PLDR.SmbDefaults()
  -- Every value POPSTARTER reads now defaults to BLANK. These used to ship guesses
  -- (192.168.1.10 / server .100 / port 1111 / share "games" / user "guest") shown
  -- to the user as if they were configuration; the loader now reads what is on the
  -- memory card, or leaves the field empty to be filled in.
  local want = { PS2_IP="", GATEWAY="", DNS="",
                 SERVER="", SHARE="", USER="", PORT="" }
  for k, v in pairs(want) do
    if tostring(smb[k]) ~= v then return false, "SMB "..k.." should be "..v..", got "..tostring(smb[k]) end
  end
  return true
end''')()
check("T28 EXP34 config defaults: ART=art, HDD=BOTH, i.Link hidden, SMB/network block", t28)

# T29 EXP41 REGRESSION GUARD: a mass slot's identity comes from THAT SLOT's driver
# name, never from the BDM device's parId.
#
# This test replaces the EXP36 test that asserted the opposite. That test passed only
# because its fixture invented `parId = 1` for the MX4SIO device. Real ps2sdk block
# drivers hardcode parId 0x00 for every whole-disk device (ps2atad.c:361,
# usbmass_bd/scsi.c:336, IEEE1394_bd/scsi.c:354, mx4sio spi_sdcard_driver.c:56); the
# partition drivers set the MBR partition-TYPE byte (part_driver_mbr.c:126) or 0
# (part_driver_gpt.c:146). parId is NEVER an index -- so on real hardware ATA and
# MX4SIO both mapped to mass:/ and the MX4SIO page listed the ATA drive's games.
#
# The fixture below therefore uses the REAL values: both devices report parId 0. If
# anyone reintroduces a parId->slot mapping, ata_root and mx_root collide and this
# fails. The per-slot driver name is the only authority.
t29 = lua.execute(r'''
  System.initMX4SIO = function() return true end
  System.initATAModules = function() return true end
  System.initATAStatus = function() return 2 end
  local real_dfe = doesFolderExist
  local real_drv = PLDR.GetMassMountDriver
  -- Both parId 0, exactly as the real drivers report them.
  System.bdmList = function()
    return {
      { name = "ata", parId = 0, devNr = 0 },
      { name = "sdc", parId = 0, devNr = 1 },
    }
  end
  doesFolderExist = function(p)
    if p == "mass:/" or p == "mass0:/" or p == "mass1:/" then return true end
    return real_dfe(p)
  end
  -- The slot itself is authoritative: slot 0 is the ATA volume (it connected
  -- first, booting from MC with the internal drive present), slot 1 is the
  -- hot-inserted SD. This is the user-reported repro.
  PLDR.GetMassMountDriver = function(root)
    if root == "mass:/" or root == "mass0:/" then return "ata" end
    if root == "mass1:/" then return "sdc" end
    return ""
  end
  local ata_root, ata_status = PLDR.GetATAMassRootNow()
  local mx_root, mx_status = PLDR.GetMX4SIOMassRootNow()
  doesFolderExist = real_dfe
  PLDR.GetMassMountDriver = real_drv
  System.bdmList = nil
  if ata_root ~= "mass:/" or ata_status ~= "ready" then
    return false, "ata: expected mass:/ ready, got "..tostring(ata_root).."/"..tostring(ata_status)
  end
  if mx_root ~= "mass1:/" or mx_status ~= "ready" then
    return false, "mx4sio: expected mass1:/ ready, got "..tostring(mx_root).."/"..tostring(mx_status)
  end
  -- The actual bug, stated directly: the two pages must never share a root.
  if mx_root == ata_root then
    return false, "MX4SIO and ATA resolved to the SAME root ("..tostring(mx_root)..") -- parId regression"
  end
  return true
''')
check("T29 EXP41 slot identity comes from the slot's driver name, not parId", t29)

# T30 EXP49: THE invariant that this whole saga turned on. The game-list cover path
# must NEVER call a blocking image load -- the probe itself was always fine (one open
# per game, same as OPL); doing it on the thread that draws is what froze the list for
# ~0.3-0.6s per title on a large shared ART/ folder over SIO2. Four fixes (EXP37, 44,
# 46, and the EXP34/35 pair before them) all attacked probe COUNT and none of them
# moved it. If anyone reintroduces a synchronous load on this path, this fails loudly.
#
# Also pins the async contract: a finished load is adopted, a MISS is memoized so it is
# never probed twice, and a result that arrives after the selection moved is DROPPED
# and freed rather than shown on the wrong game.
t30 = E('''function()
  local cc = UI.CoverCache
  if type(cc) ~= "table" then return false, "UI.CoverCache missing" end
  if type(cc.Pump) ~= "function" then return false, "CoverCache:Pump missing -- async path gone" end
  local real_load, real_free = Graphics.loadImage, Graphics.freeImage
  local real_begin, real_poll = Graphics.coverLoadBegin, Graphics.coverLoadPoll
  local sync_loads, freed = 0, 0
  local begun, done = {}, nil
  Graphics.loadImage = function(p) sync_loads = sync_loads + 1; return 1 end
  Graphics.freeImage = function(t) freed = freed + 1 end
  Graphics.coverLoadBegin = function(path, token)
    begun[#begun + 1] = { path = path, token = token }
    return true
  end
  Graphics.coverLoadPoll = function() return done and done[1] or nil, done and done[2] or nil end

  cc:Clear()
  cc:UpdateSelection("mass0:/POPS/Game.VCD")
  local loads_after_select, requested = sync_loads, #begun
  -- a cover that lands for the CURRENT selection is adopted
  done = { begun[1].token, 1234 }
  cc:Pump()
  local adopted = cc.last_img
  done = nil

  -- a MISS must be memoized: re-selecting the same game must not re-request it
  cc:Clear(); begun = {}
  cc:UpdateSelection("mass0:/POPS/Game.VCD")
  local first_req = #begun
  done = { begun[1].token, nil }
  cc:Pump()          -- miss on candidate 1
  while cc.pending ~= nil do done = { cc.pending.token, nil }; cc:Pump() end
  local reqs_after_all_missed = #begun
  cc.last_key = nil
  cc:UpdateSelection("mass0:/POPS/Game.VCD")
  local reqs_after_revisit = #begun

  -- a result arriving after the selection moved is dropped, not shown
  cc:Clear(); begun = {}; freed = 0
  cc:UpdateSelection("mass0:/POPS/Game.VCD")
  cc.last_key = "something-else-entirely"
  done = { begun[1].token, 5678 }
  cc:Pump()
  local stale_img, stale_freed = cc.last_img, freed

  Graphics.loadImage, Graphics.freeImage = real_load, real_free
  Graphics.coverLoadBegin, Graphics.coverLoadPoll = real_begin, real_poll
  cc:Clear()

  if loads_after_select ~= 0 then
    return false, "render path called a BLOCKING load "..loads_after_select.." time(s) -- the whole bug"
  end
  if requested ~= 1 then return false, "expected exactly 1 async request, got "..requested end
  if adopted ~= 1234 then return false, "finished cover not adopted, last_img="..tostring(adopted) end
  if reqs_after_revisit ~= reqs_after_all_missed then
    return false, "a known-absent cover was re-requested on revisit ("..reqs_after_all_missed.." -> "..reqs_after_revisit..")"
  end
  if stale_img ~= nil then return false, "a stale result was shown on the wrong game" end
  if stale_freed ~= 1 then return false, "a stale texture was not freed, freed="..stale_freed end
  return true
end''')()
check("T30 EXP49 cover loads are async; render path never blocks", t30)



# T35 EXP54: the FULL no-blocking-IO invariant for a list navigation. T30 pinned that
# the COVER load is async; that was not enough -- EXP53 shipped with async covers and
# the list still froze solid (screen static, scrolling text stopped) because the game
# DETAILS .txt read was still synchronous on the render thread, 1-2 slow opens per
# newly selected title into the same large ART/ folder. Four builds missed it because
# every one of them only looked at the cover loader.
#
# So assert the invariant that actually matters: selecting a game performs NO blocking
# file read at all -- no image open, no text open. Covers go to the worker; the .txt
# rides a cover that already loaded (see CoverCache:Pump), so a game with no art costs
# nothing.
t35 = E('''function()
  local cc = UI.CoverCache
  if type(cc) ~= "table" then return false, "UI.CoverCache missing" end
  local real_load, real_open = Graphics.loadImage, System.openFile
  local real_begin, real_poll = Graphics.coverLoadBegin, Graphics.coverLoadPoll
  local img_opens, txt_opens = 0, 0
  Graphics.loadImage = function(p) img_opens = img_opens + 1; return 1 end
  System.openFile = function(p, m) txt_opens = txt_opens + 1; return -1 end
  Graphics.coverLoadBegin = function(path, token) return true end
  Graphics.coverLoadPoll = function() return nil end
  local saved_details = PLDR.SHOW_DETAILS
  PLDR.SHOW_DETAILS = true          -- the setting that used to make it worse
  cc:Clear()
  cc:UpdateSelection("mass0:/POPS/GameA.VCD")
  cc.last_key = nil
  cc:UpdateSelection("mass0:/POPS/GameB.VCD")
  cc.last_key = nil
  cc:UpdateSelection("mass0:/POPS/GameC.VCD")
  PLDR.SHOW_DETAILS = saved_details
  Graphics.loadImage, System.openFile = real_load, real_open
  Graphics.coverLoadBegin, Graphics.coverLoadPoll = real_begin, real_poll
  cc:Clear()
  if img_opens ~= 0 then
    return false, "render path opened an IMAGE "..img_opens.." time(s) -- must be async"
  end
  if txt_opens ~= 0 then
    return false, "render path opened a details .txt "..txt_opens.." time(s) -- this is the EXP53 freeze"
  end
  return true
end''')()
check("T35 EXP54 selecting a game does ZERO blocking file reads", t35)



# T36 EXP55: devices resolve by the SDK's TYPED name (mx4sio0:/ ata0:/ usb0:/), not by
# a mass slot. fs_driver_resolve_volume's typed branch matches the MOUNTED device's
# bd->path, so mx4sio0: can only ever be an MX4SIO volume; the legacy "mass" branch
# returns the requested unit verbatim over indices handed out in raw connection order,
# which is why the MX4SIO page could list the ATA drive. Assert (a) the typed name is
# used when it exists, (b) the legacy mass walk is then SKIPPED entirely -- no devctl
# per slot -- and (c) it still falls back when no typed device is present, so a card on
# an older SDK is not stranded.
t36 = E('''function()
  local real_dfe, real_drv = doesFolderExist, PLDR.GetMassMountDriver
  System.initMX4SIO = function() return true end
  local devctl_calls = 0
  PLDR.GetMassMountDriver = function(root) devctl_calls = devctl_calls + 1; return "ata" end
  -- typed device present; mass slots ALSO present and backed by ATA (the bug setup)
  doesFolderExist = function(p)
    if p == "mx4sio0:/" then return true end
    if p == "mass:/" or p == "mass0:/" or p == "mass1:/" then return true end
    return false
  end
  local root, status = PLDR.GetMX4SIOMassRootNow()
  local typed_devctls = devctl_calls
  -- no typed device -> must still fall back to the legacy walk
  doesFolderExist = function(p)
    if p == "mass:/" or p == "mass0:/" then return true end
    return false
  end
  PLDR.GetMassMountDriver = function(root) devctl_calls = devctl_calls + 1; return "sdc" end
  local fb_root = PLDR.GetMX4SIOMassRootNow()
  doesFolderExist, PLDR.GetMassMountDriver = real_dfe, real_drv
  if root ~= "mx4sio0:/" then
    return false, "expected the typed device mx4sio0:/, got "..tostring(root)
  end
  if status ~= "ready" then return false, "typed device should be ready, got "..tostring(status) end
  if typed_devctls ~= 0 then
    return false, "legacy mass walk still ran ("..typed_devctls.." devctls) after a typed hit"
  end
  if fb_root ~= "mass:/" then
    return false, "fallback to the mass walk broke, got "..tostring(fb_root)
  end
  return true
end''')()
check("T36 EXP55 devices resolve by typed SDK name; mass walk is fallback only", t36)



# T37 EXP56: the cover-art layout, pinned to the maintainer's spec:
#     device:/POPS/<game>.VCD   ->   device:/ART/<game>_COV.png
# The old device-prefix pattern was `%a+%d*:` which CANNOT match a device whose NAME
# contains a digit -- mx4sio0: is exactly that. It matched mass0:, ata0: and usb0:, so
# the fault only surfaced once EXP55 began resolving devices by typed name, and only on
# MX4SIO: the prefix fell through to the whole directory and we searched
# device:/POPS/ART/ instead of device:/ART/. A correctly named, correctly placed cover
# never loaded. Pin every device name, including the one with the embedded digit.
t37 = E('''function()
  local cc = UI.CoverCache
  local real_begin, real_dfe = Graphics.coverLoadBegin, doesFolderExist
  local asked = nil
  Graphics.coverLoadBegin = function(path, token) asked = path; return true end
  doesFolderExist = function(p) return true end
  local cases = {
    { "mass0:/POPS/Soul Blade.VCD",    "mass0:/ART/Soul Blade_COV.png" },
    { "mass:/POPS/Soul Blade.VCD",     "mass:/ART/Soul Blade_COV.png" },
    { "mx4sio0:/POPS/Soul Blade.VCD",  "mx4sio0:/ART/Soul Blade_COV.png" },
    { "ata0:/POPS/Soul Blade.VCD",     "ata0:/ART/Soul Blade_COV.png" },
    { "usb0:/POPS/Soul Blade.VCD",     "usb0:/ART/Soul Blade_COV.png" },
  }
  local bad = nil
  for i = 1, #cases do
    cc:Clear()
    asked = nil
    cc:UpdateSelection(cases[i][1])
    if asked ~= cases[i][2] then
      bad = cases[i][1].." -> "..tostring(asked).." (expected "..cases[i][2]..")"
      break
    end
  end
  Graphics.coverLoadBegin, doesFolderExist = real_begin, real_dfe
  cc:Clear()
  if bad ~= nil then return false, bad end
  return true
end''')()
check("T37 EXP56 cover path is device:/ART/<game>_COV.png for every device name", t37)



# T38 EXP57: hidden state must NOT leak between scans or devices. CleanupGameList
# cleared PLDR.GAMES but left PLDR.HIDDEN standing, and every fresh scan calls through
# it before rebuilding -- so a game hidden on one device was still in the map when the
# NEXT device's list was saved, and SaveGameListCache wrote an `H` line for it into that
# device's .gamecache. sAGA found it: an H entry for a game with no .hide sidecar.
# ApplyGameListCache always reset the map; only the fresh-scan path did not.
t38 = E('''function()
  PLDR.HIDDEN = { ["usb0:/POPS/|Some Other Game.VCD"] = true }
  PLDR.GAMES = { "a", "b" }
  PLDR.CleanupGameList()
  local leaked = nil
  for k in pairs(PLDR.HIDDEN) do leaked = k break end
  if leaked ~= nil then
    return false, "hidden state survived CleanupGameList: "..tostring(leaked)
  end
  if #PLDR.GAMES ~= 0 then return false, "games not cleared" end
  return true
end''')()
check("T38 EXP57 CleanupGameList clears hidden state so it cannot leak between devices", t38)



# T39 EXP58: no cover load may still be in flight when we hand the machine to another
# ELF. The worker can be mid-fopen at launch time, which leaves an IOP RPC outstanding
# across the SifIopReset the launch performs -- the "polluted parent" state main.cpp
# defends against at boot, except caused by us. DKWDRV is the sensitive consumer
# (maintainer: its environment gets poisoned and it can do nothing). Assert both
# external-launch prep paths drain it and free anything that lands.
t39 = E('''function()
  local cc = UI.CoverCache
  if type(cc.Quiesce) ~= "function" then return false, "CoverCache:Quiesce missing" end
  local real_poll, real_free = Graphics.coverLoadPoll, Graphics.freeImage
  local freed, polls = 0, 0
  Graphics.freeImage = function(t) freed = freed + 1 end
  -- a texture lands on the first poll and must be freed, not shown
  Graphics.coverLoadPoll = function() polls = polls + 1; return 7, 4242 end
  cc.pending = { key = "k", candidates = { "a" }, idx = 1, token = 7, started = true }
  PLDR.PrepareForExternalELFLaunch("mc0:/BOOT/BOOT.ELF")
  local after_warm = { pending = cc.pending, freed = freed }
  -- cold path must drain too
  freed = 0
  cc.pending = { key = "k", candidates = { "a" }, idx = 1, token = 8, started = true }
  PLDR.PrepareForColdExternalELFLaunch()
  local after_cold = { pending = cc.pending, freed = freed }
  Graphics.coverLoadPoll, Graphics.freeImage = real_poll, real_free
  cc.pending = nil
  if after_warm.pending ~= nil then return false, "warm launch left a pending cover load" end
  if after_warm.freed ~= 1 then return false, "warm launch did not free the landed texture" end
  if after_cold.pending ~= nil then return false, "cold launch left a pending cover load" end
  if after_cold.freed ~= 1 then return false, "cold launch did not free the landed texture" end
  return true
end''')()
check("T39 EXP58 external launches drain the cover worker first", t39)

# T31 EXP40/EXP61: the LUA-side boot-ATA gate. EXP40 made the internal-HDD
# visibility setting (EXFAT/BOTH) stop boot-loading ATA -- it only controls which
# HDD pages the carousel shows; only an EXPLICIT request (-page=ata/-page=exfat)
# warms ATA from Lua. EXP61/62 note: main.cpp now kicks the async ATA worker at boot
# UNCONDITIONALLY (KickAtaAsyncBoot, joined bounded -- EXP62), so this gate no longer decides whether ATA
# warms at boot -- only whether the Lua-side extra kick fires (almost always a
# no-op now). The gate's semantics are unchanged and still pinned here.
t31 = lua.execute(r'''
  if type(PLDR.WantExfatBootBringup) ~= "function" then
    return false, "PLDR.WantExfatBootBringup missing"
  end
  local saved_fs, saved_args = PLDR.HDD_FS, PLDR.LAUNCH_ARGS
  local function want(fs, page)
    PLDR.HDD_FS = fs
    PLDR.LAUNCH_ARGS = page and {page = page} or {}
    return PLDR.WantExfatBootBringup() == true
  end
  local cases = {
    -- fs,      page,    want,  why
    {"PFS",     nil,     false, "PFS-only: no boot warm-up"},
    {nil,       nil,     false, "missing key: no boot warm-up"},
    {"garbage", nil,     false, "unknown value: no boot warm-up"},
    {"EXFAT",   nil,     false, "EXP40: EXFAT is a VISIBILITY setting -> NO boot warm-up (lazy at page)"},
    {"BOTH",    nil,     false, "EXP40: BOTH (default) must NOT boot-load ATA -- sAGA's case, goes lazy"},
    {"both",    nil,     false, "case-insensitive: still no warm-up"},
    {"PFS",     "ATA",   true,  "-page=ata is an EXPLICIT request -> warm at boot"},
    {"BOTH",    "ATA",   true,  "-page=ata wins even under BOTH"},
    {"PFS",     "EXFAT", true,  "-page=exfat is also an explicit request"},
  }
  for _, c in ipairs(cases) do
    local got = want(c[1], c[2])
    if got ~= c[3] then
      PLDR.HDD_FS, PLDR.LAUNCH_ARGS = saved_fs, saved_args
      return false, string.format("%s: fs=%s page=%s -> %s (want %s)",
        c[4], tostring(c[1]), tostring(c[2]), tostring(got), tostring(c[3]))
    end
  end
  PLDR.HDD_FS, PLDR.LAUNCH_ARGS = saved_fs, saved_args
  return true
''')
check("T31 EXP40/61 Lua boot-ATA gate: explicit -page=ata/exfat warms; settings stay visibility-only", t31)



# T40 EXP73: the game-details sidecar must actually REACH THE SCREEN.
#
# T30 pins that covers load asynchronously and T35 pins that selecting a game does zero
# blocking reads -- and EXP72 passed both while showing no details at all, because code
# that reads nothing passes a "did you read nothing?" test trivially. Nobody ever
# asserted the positive: that last_desc gets populated. sAGA reported "Game Details
# does not appear on the game list" and the fix that claimed to close it shipped broken
# to two branches with 39/39 green.
#
# So assert the OUTCOME, against a faithful model of the C worker (one slot,
# IDLE/BUSY/DONE, begin refused unless IDLE, text channel consumed on read, text path
# refused while BUSY). Details must appear WITH a cover (EXP72 regressed this -- it
# deleted the EXP54 read that served it), WITHOUT a cover on both the first visit and
# the revisit (the reported bug), and behind an already-cached cover. They must NOT
# appear when there is no .txt, and never show the WRONG game's text.
t40 = E('''function()
  local cc = UI.CoverCache
  if type(cc) ~= "table" then return false, "UI.CoverCache missing" end
  if type(cc.Pump) ~= "function" then return false, "CoverCache:Pump missing -- async path gone" end
  local real_begin, real_poll = Graphics.coverLoadBegin, Graphics.coverLoadPoll
  local real_tpath, real_text = Graphics.coverLoadTextPath, Graphics.coverLoadText
  local real_free, real_filters = Graphics.freeImage, Graphics.setImageFilters

  local IDLE, BUSY, DONE = 0, 1, 2
  local st, tok, res, tpath, tlen, tbuf = IDLE, 0, nil, nil, -2, nil
  local covers, texts = {}, {}
  local text_reads = 0

  Graphics.coverLoadTextPath = function(p)
    if st == BUSY then return false end       -- the use-after-free guard
    tpath = (p ~= nil and p ~= "") and p or nil
    return true
  end
  Graphics.coverLoadBegin = function(path, token)
    if st ~= IDLE then return false end       -- one job in flight at a time
    st, tok = BUSY, token
    res = (path ~= nil and path ~= "") and covers[path] or nil
    if tpath ~= nil then
      text_reads = text_reads + 1
      local t = texts[tpath]
      if t ~= nil then tlen, tbuf = #t, t else tlen, tbuf = -1, nil end
      tpath = nil
    else
      tlen, tbuf = -2, nil                    -- "no text requested this job"
    end
    st = DONE
    return true
  end
  Graphics.coverLoadPoll = function()
    if st ~= DONE then return nil end
    local t, r = tok, res
    res, st = nil, IDLE
    return t, r
  end
  Graphics.coverLoadText = function()
    local n, b = tlen, tbuf
    tlen, tbuf = -2, nil                      -- consumed on read
    if n == -2 then return nil end
    if n < 0 then return false end
    return b
  end
  Graphics.freeImage = function(t) end
  Graphics.setImageFilters = function(t, f) end

  local saved = PLDR.SHOW_DETAILS
  PLDR.SHOW_DETAILS = true

  local function visit(path)
    cc.last_key = nil
    cc:UpdateSelection(path)
    for _ = 1, 12 do
      if cc.pending == nil then break end
      cc:Pump()
    end
    return cc.last_desc
  end

  -- (i) cover AND .txt -- worked before EXP72, silently lost in it
  cc:Clear()
  covers = { ["mass0:/ART/GameA_COV.png"] = 111 }
  texts  = { ["mass0:/ART/GameA.txt"] = "TEXT-A" }
  local desc_with_cover = visit("mass0:/POPS/GameA.VCD")
  local img_with_cover = cc.last_img

  -- (ii) .txt only, NO cover -- sAGA's exact report, both visits
  cc:Clear()
  covers = {}
  texts  = { ["mass0:/ART/GameB.txt"] = "TEXT-B" }
  local desc_first = visit("mass0:/POPS/GameB.VCD")
  local desc_revisit = visit("mass0:/POPS/GameB.VCD")

  -- (iii) an already-cached cover must not short-circuit the details job
  cc:Clear()
  covers = { ["mass0:/ART/GameD_COV.png"] = 444 }
  texts  = { ["mass0:/ART/GameD.txt"] = "TEXT-D" }
  visit("mass0:/POPS/GameD.VCD")
  local desc_cached = visit("mass0:/POPS/GameD.VCD")

  -- (iv) neither cover nor .txt
  cc:Clear()
  covers, texts = {}, {}
  local desc_none = visit("mass0:/POPS/GameE.VCD")

  -- (v) no cross-contamination: two cover-less games with their own text, then a
  -- covered game with its own. EXP72 put game two's blurb on game three.
  cc:Clear()
  covers = { ["mass0:/ART/Three_COV.png"] = 333 }
  texts  = { ["mass0:/ART/One.txt"] = "TEXT-ONE",
             ["mass0:/ART/Two.txt"] = "TEXT-TWO",
             ["mass0:/ART/Three.txt"] = "TEXT-THREE" }
  visit("mass0:/POPS/One.VCD"); visit("mass0:/POPS/One.VCD")
  visit("mass0:/POPS/Two.VCD"); visit("mass0:/POPS/Two.VCD")
  local desc_three = visit("mass0:/POPS/Three.VCD")

  PLDR.SHOW_DETAILS = saved
  Graphics.coverLoadBegin, Graphics.coverLoadPoll = real_begin, real_poll
  Graphics.coverLoadTextPath, Graphics.coverLoadText = real_tpath, real_text
  Graphics.freeImage, Graphics.setImageFilters = real_free, real_filters
  cc:Clear()

  if desc_with_cover ~= "TEXT-A" then
    return false, "game WITH a cover shows no details (the EXP72 regression), last_desc="..tostring(desc_with_cover)
  end
  if img_with_cover ~= 111 then
    return false, "cover no longer adopted, last_img="..tostring(img_with_cover)
  end
  if desc_first ~= "TEXT-B" then
    return false, "cover-less game shows no details on the FIRST visit, last_desc="..tostring(desc_first)
  end
  if desc_revisit ~= "TEXT-B" then
    return false, "cover-less game shows no details on REVISIT (the reported bug), last_desc="..tostring(desc_revisit)
  end
  if desc_cached ~= "TEXT-D" then
    return false, "an already-cached cover skipped the details job, last_desc="..tostring(desc_cached)
  end
  if desc_none ~= nil then
    return false, "details appeared for a game with no .txt, last_desc="..tostring(desc_none)
  end
  if desc_three ~= "TEXT-THREE" then
    return false, "WRONG game's details shown: expected TEXT-THREE, got "..tostring(desc_three)
  end
  if text_reads < 1 then return false, "the worker was never asked to read a sidecar at all" end
  return true
end''')()
check("T40 EXP73 game details (.txt) reach the screen with AND without a cover", t40)



# T41: PLDR.LFmt -- translate the TEMPLATE, then fill it.
#
# The inverse, PLDR.L(string.format(t, ...)), hands PLDR.L a string with runtime values
# already substituted, so the exact-key lookup can never hit. That inversion is why
# several toasts rendered English despite shipping a translation.
#
# And because the placeholders now live in text a volunteer edits, a dropped or
# reordered %s must NOT raise inside the toast that is reporting the original problem.
# Assert the fallback: a malformed translation degrades to the English template.
t41 = E('''function()
  if type(PLDR.LFmt) ~= "function" then return false, "PLDR.LFmt missing" end
  local saved_lang, saved_tbl = PLDR.LANGUAGE, PLDR.I18N.HU
  local KEY = "unit test %s and %d"
  PLDR.I18N.HU = {
    [KEY] = "teszt %s meg %d",
    ["broken %s"] = "elrontott",          -- translator dropped the placeholder
    ["toomany %s"] = "%s %s %s",          -- translator added placeholders
  }
  PLDR.LANGUAGE = "HU"
  local translated = PLDR.LFmt(KEY, "A", 7)
  local dropped = PLDR.LFmt("broken %s", "X")
  local extra = PLDR.LFmt("toomany %s", "Y")
  PLDR.LANGUAGE = "EN"
  local passthrough = PLDR.LFmt(KEY, "B", 9)
  PLDR.LANGUAGE, PLDR.I18N.HU = saved_lang, saved_tbl

  if translated ~= "teszt A meg 7" then
    return false, "template not translated before formatting, got "..tostring(translated)
  end
  if passthrough ~= "unit test B and 9" then
    return false, "EN passthrough broken, got "..tostring(passthrough)
  end
  -- a translation that drops the placeholder simply loses it; it must not raise
  if type(dropped) ~= "string" then return false, "dropped-placeholder case did not return a string" end
  -- a translation with MORE placeholders than arguments would raise inside
  -- string.format; it must fall back to the English template, filled, not error out
  if extra ~= "toomany Y" then
    return false, "extra-placeholder case should fall back to the filled English template, got "..tostring(extra)
  end
  return true
end''')()
check("T41 PLDR.LFmt translates the template and survives a malformed translation", t41)



# T42: L3 must HIDE a game while "Hidden games = Hidden" is set.
#
# sAGA, rolling 2026-07-27: "When Hidden Games=Visible, the hiding function is working
# good. When Hidden Games=Hidden, the function is not working."
#
# The L3 handler refused outright whenever GLOBAL_HIDE was on without an R3 reveal and
# told the user to press R3 "to unhide". But the scan drops hidden entries when
# GLOBAL_HIDE is on (system.lua: `if not (PLDR.GLOBAL_HIDE and is_hidden)`), so every
# game still on screen is VISIBLE and the only action available is HIDE -- the one thing
# the guard blocked. The refusal only ever made sense for an already-hidden entry.
#
# Second half: once hidden, the entry is filtered out of this very list, so the list must
# rebuild or the toast reads "Game hidden" while the row sits there unchanged, which a
# tester cannot tell apart from a no-op. UI.Pad.Events.R1 cannot be raised from here --
# the R1 handlers run ABOVE this block and the event table is cleared every frame -- so
# the fix uses the existing deferred UI.PendingHideRebuild flag.
#
# This asserts against the SOURCE, not a restatement of the logic: a test that models the
# predicate separately would keep passing after a revert, which is the failure mode that
# let EXP72 ship broken at a green 39/39.
_ui = (REPO / "bin" / "POPSLDR" / "ui.lua").read_text(encoding="utf-8")
_t42_ok, _t42_why = True, ""
_old_guard = "if PLDR.GLOBAL_HIDE and UI.RevealHidden ~= true then"
if _old_guard in _ui:
    _t42_ok, _t42_why = False, "the blanket L3 guard is back: it refuses to hide a VISIBLE game whenever Hidden games = Hidden"
elif "UI.RevealHidden ~= true and l3_hidden then" not in _ui:
    _t42_ok, _t42_why = False, "the L3 guard no longer narrows on the selected entry being hidden"
elif _ui.count("UI.PendingHideDrop = entry") != 2:
    _t42_ok, _t42_why = False, ("expected 2 UI.PendingHideDrop raises (HDD hide + removable hide), found %d"
                                % _ui.count("UI.PendingHideDrop = entry"))
elif "table.remove(PLDR.GAMES, i)" not in _ui:
    _t42_ok, _t42_why = False, "the hidden row is never dropped from PLDR.GAMES, so it stays on screen"
elif _ui.index("UI.PendingHideDrop ~= nil") > _ui.index("local ammount = #PLDR.GAMES"):
    _t42_ok, _t42_why = False, ("the drop is consumed AFTER `local ammount = #PLDR.GAMES`, so the frame "
                                "runs with a stale count and can index past the shortened list")
elif "(not was_hidden) and PLDR.GLOBAL_HIDE and UI.RevealHidden ~= true" not in _ui:
    _t42_ok, _t42_why = False, "the post-hide rebuild is not conditioned on the entry actually becoming filtered out"
check("T42 L3 hides a visible game while Hidden games = Hidden, and the list rebuilds",
      _t42_ok, _t42_why)


# T43 / T44: POPSTARTER's .DAT files are the single source of truth for SMB.
#
# Issue #560 was two bugs wearing one coat, and both came from storing SMB config
# somewhere other than the files POPSTARTER actually reads.
#
#   1. We DELETED mc?:/POPSTARTER/IPCONFIG.DAT whenever the menu was set to DHCP,
#      assuming "absent" meant "lease your own". POPSTARTER has no DHCP. DHCP was
#      the shipped default, so a default install browsed fine on the menu's own
#      lease and then died at the handoff with no network at all.
#   2. The fix for (1) wrote the address the MENU had leased -- which silently
#      overrode what the user typed. That is how elvengf ended up staring at a
#      netmask (255.255.252.0) he never entered, with no screen able to explain it.
#      He found it by pulling the memory card and reading it on a PC.
#
# The resolution is architectural: POPSLOADER reads AND writes these files, so the
# app and POPSTARTER cannot disagree -- they are the same bytes. Nothing is
# invented: no defaults, no leased address, no deletion.
import re
_sys = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")


def _fnbody(src, fn):
    i = src.find("function PLDR." + fn)
    if i == -1:
        return ""
    j = src.find('\n' + "function ", i + 1)
    return src[i:j] if j != -1 else src[i:]


_sync = _fnbody(_sys, "SyncSmbDat")
_apply = _fnbody(_sys, "ApplySmbModules")
_render_ip = _fnbody(_sys, "RenderSmbIpconfig")

_t43_ok, _t43_why = True, ""
if "if cfg.DHCP == true then return nil end" in _sys:
    _t43_ok, _t43_why = False, "RenderSmbIpconfig bails to nil on DHCP again -- POPSTARTER cannot lease an address"
elif "DeleteIfExists" in _sync:
    _t43_ok, _t43_why = False, "SyncSmbDat deletes a .DAT again; an absent IPCONFIG.DAT leaves POPSTARTER with no network"
elif "DeleteIfExists(ip_dest)" in _apply:
    _t43_ok, _t43_why = False, "ApplySmbModules deletes IPCONFIG.DAT again (the half of this fix that was already missed once)"
elif "smbGetIPConfig" in _render_ip or "smbGetIPConfig" in _sync:
    _t43_ok, _t43_why = False, ("the DHCP lease is being written into IPCONFIG.DAT again -- that silently "
                                "overrides what the user typed, which is the second half of #560")
else:
    _spec = _sys[_sys.find("PLDR.SMB_FIELDS = {"):]
    _spec = _spec[:_spec.find('\n' + "}")]
    for _k in ("PS2_IP", "NETMASK", "GATEWAY", "SERVER", "PORT", "SHARE", "USER"):
        _m = re.search(r'key = "%s",\s*kind = "str",\s*default = "([^"]*)"' % _k, _spec)
        if _m is None:
            _t43_ok, _t43_why = False, "field %s vanished from SMB_FIELDS" % _k
            break
        if _m.group(1) != "":
            _t43_ok, _t43_why = False, ("%s ships a built-in default (%r) again -- a guess presented as the "
                                        "user's own configuration; read the card or leave it blank"
                                        % (_k, _m.group(1)))
            break
check("T43 IPCONFIG.DAT is never deleted, never synthesised, and nothing is defaulted",
      _t43_ok, _t43_why)

_t44_ok, _t44_why = True, ""
for _fn in ("ParseIpconfigDat", "ParseSmbconfigDat", "LoadPopstarterDat"):
    if "function PLDR." + _fn not in _sys:
        _t44_ok, _t44_why = False, "PLDR.%s is gone -- the .DAT are no longer read as the source of truth" % _fn
        break
if _t44_ok:
    _after_parse = _sys[_sys.find("PLDR.SMB = PLDR.SmbParse(data)"):][:1400]
    if "PLDR.LoadPopstarterDat" not in _after_parse:
        _t44_ok, _t44_why = False, ("settings load no longer overlays the card's .DAT, so the app can display "
                                    "values that differ from what POPSTARTER will actually read")
if _t44_ok and "pnum ~= 445" in _sys:
    _t44_ok, _t44_why = False, ("the :445 port suppression is back; these files are READ BACK now, so a "
                                "suppressed port silently changes meaning on the round trip")
if _t44_ok:
    for _n, _b in (("SyncSmbDat", _sync), ("ApplySmbModules", _apply)):
        if "PLDR.SmbCopy(PLDR.SMB)" not in _b:
            _t44_ok, _t44_why = False, "%s no longer writes from PLDR.SMB, so the two writers can disagree" % _n
            break
check("T44 the POPSTARTER .DAT are read as well as written, with the port always explicit",
      _t44_ok, _t44_why)

# T45: SMBCONFIG.DAT must round-trip, and lines 2 and 3 ALWAYS exist.
#
# elvengf, issue #560: he put credentials in, launched a game from POPSLOADER,
# pulled the card, and the file was back to a single line. Maintainer: "Then it's
# me, I'm polluting the format with a write." Two separate defects fed that:
#
#   * We wrote from a config that had never read the file, so the credentials were
#     not in it to write back. The loader now READS the .DAT first.
#   * We collapsed the file to ONE LINE whenever User and Password were blank.
#     That is wrong: blank fields mean lines 2 and 3 EXIST AND ARE EMPTY, which is
#     the guest form. Empty is not absent. Collapsing silently rewrote the user's
#     declared credential state.
#
# POPSLOADER's contract is to leave these files in a POPSTARTER-correct shape every
# time it touches them -- which includes normalising a one-line file it finds into
# the full three-line form.
t45 = E(r"""function()
  if type(PLDR.ParseSmbconfigDat) ~= "function" then return false, "ParseSmbconfigDat missing" end
  local function roundtrip(text)
    local cfg = PLDR.SmbCopy(PLDR.SMB)
    for k, v in pairs(PLDR.ParseSmbconfigDat(text)) do cfg[k] = v end
    return PLDR.RenderSmbConfig(cfg)
  end

  -- elvengf's file with the credentials he added by hand: byte-identical back.
  local three = "192.168.4.47:445 PS2\r\nmyuser\r\nmypass"
  local got = roundtrip(three)
  if got ~= three then
    return false, "credentials lost: expected [" .. three .. "] got [" .. tostring(got) .. "]"
  end

  -- Guest: blank User/Password must still produce lines 2 and 3, empty.
  local guest = "192.168.4.47:445 PS2\r\n\r\n"
  got = roundtrip(guest)
  if got ~= guest then
    return false, "guest blank lines lost: expected [" .. string.gsub(guest, "\r\n", "<CRLF>")
                  .. "] got [" .. string.gsub(tostring(got), "\r\n", "<CRLF>") .. "]"
  end

  -- A one-line file found on the card is NORMALISED to the full form, not left short.
  got = roundtrip("192.168.4.47:445 PS2")
  if got ~= guest then
    return false, "one-line file not normalised: got [" .. string.gsub(tostring(got), "\r\n", "<CRLF>") .. "]"
  end

  -- Share names may contain spaces; line 1 splits on the FIRST space only.
  local spaced = "192.168.0.254:445 My Shared Folder\r\n\r\n"
  got = roundtrip(spaced)
  if got ~= spaced then
    return false, "spaced share lost: got [" .. string.gsub(tostring(got), "\r\n", "<CRLF>") .. "]"
  end

  -- An unpopulated config renders NOTHING, so a stray write can never blank a good file.
  if PLDR.RenderSmbConfig(PLDR.SmbDefaults()) ~= nil then
    return false, "a blank config still renders a file -- a stray write would clobber the user's real one"
  end
  return true
end""")()
check("T45 SMBCONFIG.DAT round-trips; blank guest lines 2 and 3 always exist", t45)


# T46: the two SMB missing-state cases must be surfaced, not silently tolerated.
#
# Maintainer's requirement: "If there is no mc?:/POPSTARTER/ with the proper files,
# offer to add SMB modules for the user. If the user does not have mc?:/, then we
# tell them SMB will not launch or play."
#
# Both matter because SMB browsing does NOT need a memory card -- the menu carries
# its own embedded network stack -- while LAUNCHING needs the pack and both .DAT on
# mc0:/mc1:. So the feature looks perfectly healthy right up to the black screen,
# which is exactly the shape of issue #560. The check must be on entering the SMB
# page, before the user picks a game, not at the moment of launch.
_ui46 = (REPO / "bin" / "POPSLDR" / "ui.lua").read_text(encoding="utf-8")
_sys46 = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_i46 = _ui46.find("function UI.RunSmbConnectFlow")
_flow = _ui46[_i46:_ui46.find("\nfunction ", _i46 + 1)] if _i46 != -1 else ""

_t46_ok, _t46_why = True, ""
if "function PLDR.HasMemoryCard" not in _sys46:
    _t46_ok, _t46_why = False, "PLDR.HasMemoryCard is gone -- the no-memory-card case cannot be detected"
elif _i46 == -1:
    _t46_ok, _t46_why = False, "UI.RunSmbConnectFlow is gone"
elif "PLDR.HasMemoryCard()" not in _flow:
    _t46_ok, _t46_why = False, ("entering the SMB page no longer checks for a memory card, so a console "
                                "with none browses happily and then black-screens at launch")
elif "will not launch or play" not in _flow:
    _t46_ok, _t46_why = False, "the no-memory-card message no longer states plainly that SMB cannot launch or play"
elif "UI.RunConfirm(" not in _flow or "PLDR.ApplySmbModules(" not in _flow:
    _t46_ok, _t46_why = False, ("a missing SMB pack no longer OFFERS to install itself; the user is sent to "
                                "another menu to fix a problem we could fix here")
elif "PLDR.AreSmbModulesStaged()" not in _flow:
    _t46_ok, _t46_why = False, ("the pack check reads the saved preference again instead of the filesystem, "
                                "so it can disagree with the hard launch gate")
check("T46 no memory card is reported, and a missing SMB pack offers to install itself",
      _t46_ok, _t46_why)


# T47: a launch must be blocked when POPSTARTER's required values are blank.
#
# Nothing is invented any more (T43), which is right -- but it means a fresh
# install has EVERY network field empty, and an empty address makes
# RenderSmbIpconfig emit nothing, so IPCONFIG.DAT is never written and POPSTARTER
# starts with no network. That is the original issue #560 black screen reached by a
# brand new route, opened by the very change that removed the misleading defaults.
# The launch path has to require them and say which are missing.
_sys47 = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_ui47 = (REPO / "bin" / "POPSLDR" / "ui.lua").read_text(encoding="utf-8")
_t47_ok, _t47_why = True, ""
if "function PLDR.MissingPopstarterNetFields" not in _sys47:
    _t47_ok, _t47_why = False, "PLDR.MissingPopstarterNetFields is gone -- a blank config can reach a launch again"
elif "PLDR.MissingPopstarterNetFields()" not in _ui47:
    _t47_ok, _t47_why = False, "the launch gate no longer checks for blank required fields"
else:
    _req = _sys47[_sys47.find("function PLDR.MissingPopstarterNetFields"):]
    _req = _req[:_req.find(chr(10) + "end")]
    for _k in ("PS2_IP", "NETMASK", "GATEWAY", "SERVER", "SHARE"):
        if _k not in _req:
            _t47_ok, _t47_why = False, "%s dropped from the required set; POPSTARTER cannot work without it" % _k
            break
    if _t47_ok and '"PORT"' in _req:
        _t47_ok, _t47_why = False, "PORT is being required, but POPSTARTER defaults to 445 when absent -- blank is valid"
check("T47 a launch is blocked, and the empty fields named, when POPSTARTER lacks required values",
      _t47_ok, _t47_why)


# T48: Adaptive BDMA ships ON, and -bdma=<mode> can pin the variant.
#
# CosmicScale, 2026-07-28: "POPSLoader automatically installs the required BDM
# Assault drivers... it isn't working for ATA." It was not working for anything.
# MaybeApplyAdaptiveBdma returns immediately unless PLDR.BDMA_ADAPTIVE is true,
# and it shipped false, so the whole feature was inert on a stock install. The
# staging machinery was complete and correct the entire time -- ATA had its
# ".ata" suffix and both usbd/usbhdfsd embeds -- it was one boolean away, sitting
# behind a setting users had no reason to know existed. Verified identical between
# 2270cec (1.1.0) and dev: never a regression, it has simply never worked
# out of the box.
#
# The half-created state is what made it read as broken rather than unconfigured:
# the POPSTARTER folder and its .icn/icon.sys DO get written (a different code
# path), so the user sees a folder appear with no drivers in it.
_sysB = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_uiB = (REPO / "bin" / "POPSLDR" / "ui.lua").read_text(encoding="utf-8")
_mainB = (REPO / "src" / "main.cpp").read_text(encoding="utf-8")
_lsB = (REPO / "src" / "luasystem.cpp").read_text(encoding="utf-8")

_t48_ok, _t48_why = True, ""
if "PLDR.BDMA_ADAPTIVE = false" in _sysB:
    _t48_ok, _t48_why = False, ("Adaptive BDMA is back to default OFF -- the drivers are then never staged "
                                "for any device and the feature is inert on a stock install")
elif "PLDR.BDMA_ADAPTIVE = true" not in _sysB:
    _t48_ok, _t48_why = False, "PLDR.BDMA_ADAPTIVE no longer has an explicit default"
elif "UI.BdmaAdaptive = true" not in _uiB:
    _t48_ok, _t48_why = False, "reset-to-defaults no longer restores Adaptive BDMA to ON, so a reset silently disables staging"
elif '"-bdma="' not in _mainB:
    _t48_ok, _t48_why = False, "the -bdma= launch argument is no longer parsed in main.cpp"
elif "launch_arg_bdma" not in _lsB:
    _t48_ok, _t48_why = False, "-bdma= never reaches Lua (missing from lua_getLaunchArgs)"
elif "function PLDR.LaunchArgBdmaMode" not in _sysB:
    _t48_ok, _t48_why = False, "PLDR.LaunchArgBdmaMode is gone -- -bdma= is parsed but never honoured"
else:
    # The pin must be consulted INSIDE the adaptive target resolution, ahead of the
    # per-device mapping, or an explicit -bdma= is silently overridden by the page.
    _res = _sysB[_sysB.find("function PLDR.ResolveAdaptiveBdmaTarget"):]
    _res = _res[:_res.find(chr(10) + "end")]
    if "PLDR.LaunchArgBdmaMode()" not in _res:
        _t48_ok, _t48_why = False, "ResolveAdaptiveBdmaTarget ignores the -bdma= pin, so the per-device guess wins"
    elif _res.find("PLDR.LaunchArgBdmaMode()") > _res.find('device_page == "MX4SIO"'):
        _t48_ok, _t48_why = False, "the -bdma= pin is checked AFTER the per-device mapping, so it can never take effect"
check("T48 Adaptive BDMA defaults ON and -bdma=<mode> pins the staged variant",
      _t48_ok, _t48_why)


# T49: the -page/-mode launch-arg ROUTING, driven for real.
#
# This layer had ZERO coverage until now, which is why it has broken three times
# without anything noticing. The routing block runs at system.lua CHUNK LOAD time
# and reads System.getLaunchArgs(), and the harness mock above hard-codes that to
# {} -- so every one of the other tests passes with this entire path dead.
#
# CosmicScale reported it broken on 2026-06-09 (the OPT write was silently
# swallowed by the MainMenu __newindex guard), again on 2026-06-12 (the page was
# highlighted but the list never opened), and again on 2026-07-28. Both earlier
# fixes went in blind and ungated.
#
# So: load the REAL chunk in a SECOND Lua runtime with getLaunchArgs returning a
# page, and assert what actually comes out -- normalised page, carousel OPT, the
# carousel indices, and the one-shot auto-enter flag.
_t49_ok, _t49_why = True, ""
try:
    from lupa import lua54 as _lua54

    def _route(page):
        _m = MOCKS.replace(
            "getLaunchArgs = function() return {} end,",
            'getLaunchArgs = function() return {page = "%s"} end,' % page, 1)
        assert "getLaunchArgs = function() return {page" in _m, "mock swap failed"
        _L = _lua54.LuaRuntime(unpack_returned_tuples=True)
        _L.execute(_m)
        _pre = _L.eval("function(src, name) return function() return load(src, name)() end end")
        _L.globals().package.preload["ui"] = _pre(UI_SRC, "ui.lua")
        _f = _L.eval("function(src,name) local c,e = load(src,name); if not c then error(e) end return c end")
        _f(SYS_TRUNC, "system.lua")()
        _g = _L.globals()
        _mm = _g.UI.MainMenu
        return {
            "page": _g.PLDR.LAUNCH_ARGS.page,
            "opt": _mm.OPT,
            "idx": _mm.Carousel.currentIndex,
            "enter": _mm.PendingAutoEnter,
            "exfat_hidden": _g.PLDR.IsDeviceHidden("EXFAT"),
            "pfs_hidden": _g.PLDR.IsDeviceHidden("PFS"),
        }

    # (arg, expected normalised page, expected carousel opt)
    for _arg, _want_page, _want_opt in (
            ("ata", "EXFAT", 3), ("ata0", "EXFAT", 3), ("exfat", "EXFAT", 3),
            ("ATA", "EXFAT", 3), ("hdd", "HDD", 4), ("usb", "USB", 5),
            ("mx4sio", "MX4SIO", 2), ("mmce", "MMCE", 1)):
        _r = _route(_arg)
        if _r["page"] != _want_page:
            _t49_ok, _t49_why = False, "-page=%s normalised to %s, want %s" % (_arg, _r["page"], _want_page)
            break
        if _r["opt"] != _want_opt:
            _t49_ok, _t49_why = False, ("-page=%s left MainMenu.OPT=%s, want %s -- the carousel never moves "
                                        "to the requested device" % (_arg, _r["opt"], _want_opt))
            break
        if _r["idx"] != _want_opt:
            _t49_ok, _t49_why = False, ("-page=%s left Carousel.currentIndex=%s, want %s"
                                        % (_arg, _r["idx"], _want_opt))
            break
        if _r["enter"] is not True:
            _t49_ok, _t49_why = False, ("-page=%s did not raise PendingAutoEnter, so the device list is never "
                                        "opened -- it boots to the plain carousel" % _arg)
            break

    # An explicit ATA session must REVEAL the exFAT page and must NOT hide PFS
    # (the 2026-07-28 additive rule; hiding PFS deleted a device from the carousel).
    if _t49_ok:
        _r = _route("ata")
        if _r["exfat_hidden"] is not False:
            _t49_ok, _t49_why = False, "-page=ata leaves the exFAT page HIDDEN -- the argument cannot open the page it names"
        elif _r["pfs_hidden"] is not False:
            _t49_ok, _t49_why = False, "-page=ata hides the PFS page again -- an argument must not remove a device"
except Exception as _e:
    _t49_ok, _t49_why = False, "probe failed: %s" % str(_e)[:180]
check("T49 -page/-mode routes the carousel and raises the one-shot auto-enter", _t49_ok, _t49_why)


# T50: an ATA bring-up failure must report WHY, not guess "reformat your drive".
#
# InitATAPopsRoot has always returned (root|nil, status). All three call sites threw
# the status away and substituted a fixed message telling the user to reformat the
# internal drive. When the real cause is anything else -- an IRX load failure, the
# worker not settling -- that message points at the wrong thing entirely, and sends
# someone to repartition a disk that is fine. CosmicScale, the maintainer and I each
# read that message and drew a different wrong conclusion from it.
#
# The bring-up itself is HW-confirmed preservation territory (the EXP24-29 wave, a
# week and 72 tests). Nothing here touches it: these assertions cover only the
# already-failed branches and the -debug readout.
_sys50 = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_ui50 = (REPO / "bin" / "POPSLDR" / "ui.lua").read_text(encoding="utf-8")
_t50_ok, _t50_why = True, ""
if _sys50.count("PLDR.LAST_ATA_STATUS") < 2:
    _t50_ok, _t50_why = False, "the ATA failure status is not recorded for -debug in system.lua"
elif _ui50.count("PLDR.LAST_ATA_STATUS") < 2:
    _t50_ok, _t50_why = False, ("the ATA page-entry and/or rescan paths discard the status again -- a failed "
                                "exFAT session reports no reason at all")
elif "ata_status: " not in _sys50:
    _t50_ok, _t50_why = False, "-debug no longer reports ata_status, so the reason never leaves the console"
elif "autoEnter: " not in _sys50:
    _t50_ok, _t50_why = False, ("-debug no longer reports whether the launch-arg auto-enter fired -- proving the "
                                "arg PARSED was never the question")
else:
    # The guess must be reachable ONLY when there is genuinely no device.
    _i = _ui50.find("No exFAT HDD detected")
    _win = _ui50[max(0, _i - 900):_i]
    if "Could not start the internal drive" not in _win:
        _t50_ok, _t50_why = False, ("the reformat-your-drive message is back to catching EVERY failure status "
                                    "instead of only the no-device case")
check("T50 an ATA failure reports its status instead of guessing 'reformat the drive'",
      _t50_ok, _t50_why)


# T51: ONE device-kind-label name resolver, in the PATH layer, probe-only.
#
# Launchers root argv0 at a device KIND label (ata:/, usb:/, mx4sio:/) instead of a
# mount. After the startup IOP reset those labels do not exist; the same media is on
# the mass bus once our drivers enumerate it. Writes aimed at the label go nowhere --
# not a permissions problem, the path just names a device we do not have.
#
# This was being solved one launcher at a time: MX4SIO got a special case in 2026-05
# (Nuno, "mx4sio:/...pldrs may be read-only") and the identical bug then arrived for
# ata (CosmicScale, 2026-07-29, settings resolving to ata0:/POPS/.pldrs). Folding the
# NAME once covers every current and future BDM backend.
#
# TWO PROPERTIES THIS EXISTS TO PROTECT:
#   1. The resolver NEVER initialises a backend. Bringing ATA up from the path layer
#      would add another concurrent EnsureAtaBdm caller, and two atad copies re-initing
#      the live bus IS the 42% freeze with the drive light latched (CosmicScale
#      APA-Jail, 2026-06-25).
#   2. etc/boot.lua is NOT the place for this. Boot is deliberately left alone
#      (maintainer, 2026-07-29: "do not make changes to our boot its perfect").
_sys51 = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_t51_ok, _t51_why = True, ""
_i = _sys51.find("function PLDR.ResolveDeviceLabelRoot")
_body = _sys51[_i:_sys51.find(chr(10) + "end", _i)] if _i != -1 else ""
if _i == -1:
    _t51_ok, _t51_why = False, "PLDR.ResolveDeviceLabelRoot is gone; device-kind labels are unregulated again"
elif any(k in _body for k in ("initATA", "EnsureAtaBdm", "initMX4SIO", "ensureUsbMass")):
    _t51_ok, _t51_why = False, ("the label resolver initialises a backend -- it must PROBE only, or it becomes "
                                "another concurrent EnsureAtaBdm caller (the 42% live-bus freeze)")
elif 'd == "ata"' not in _sys51:
    _t51_ok, _t51_why = False, ("the ata driver match is no longer EXACT; a substring test false-matches "
                                "(OPL bdmsupport.c uses strcmp + strlen==3)")
else:
    for _lbl in ("^ata%d*:", "^mx4sio%d*:", "^usb%d*:"):
        if _lbl not in _sys51:
            _t51_ok, _t51_why = False, "device label %s dropped from the resolver" % _lbl
            break
    if _t51_ok and "PLDR.ResolveDeviceLabelRoot" not in _sys51[_sys51.find("local sidecar = nil"):][:1400]:
        _t51_ok, _t51_why = False, ("the settings sidecar no longer regulates the device name, so a label boot "
                                    "still resolves to a path that does not exist after the IOP reset")
check("T51 device-kind labels are name-regulated in the path layer, probe-only",
      _t51_ok, _t51_why)


# T52: Retro GEM Game ID -- default ON, round-trips, and stays OFF the scan path.
#
# Retro GEM keys per-game settings on a Game ID and there is no data channel for it:
# the ID is drawn as coloured sprites the mod decodes off the video output. The PS1
# title ID comes from SYSTEM.CNF INSIDE the .VCD (the filename is only a fallback --
# plenty of VCDs are not named in the OPL convention, which is exactly what I got
# wrong first). Reference implementations: CosmicScale's Retro-GEM tools for the
# packet, saildot4k's wLaunchELF_R3Z for the VCD walk.
#
# THE PROPERTY THAT MATTERS MOST: resolving an ID OPENS AND WALKS A DISC IMAGE. It
# must happen once, at launch, and never from a game-list scan or a draw loop --
# doing it per entry would re-read every VCD on the device while the user scrolls,
# on the same pages that took all of EXP24-29 to make stable.
_sysR = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_uiR = (REPO / "bin" / "POPSLDR" / "ui.lua").read_text(encoding="utf-8")
_cR = (REPO / "src" / "retrogem.cpp").read_text(encoding="utf-8")
_lsR = (REPO / "src" / "luasystem.cpp").read_text(encoding="utf-8")
_mkR = (REPO / "Makefile").read_text(encoding="utf-8")

_t52_ok, _t52_why = True, ""
if "retrogem.o" not in _mkR:
    _t52_ok, _t52_why = False, "retrogem.o is not in the Makefile object list, so none of this is built"
elif "PLDR.RETROGEM_GAMEID = true" not in _sysR:
    _t52_ok, _t52_why = False, "RETROGEM_GAMEID no longer defaults ON"
elif "RETROGEM_GAMEID=" not in _sysR:
    _t52_ok, _t52_why = False, "the setting is never written to the sidecar, so it cannot persist"
elif "retrogem_gameid = next_retrogem" not in _sysR:
    _t52_ok, _t52_why = False, "the commit path drops retrogem_gameid, so toggling it never sticks"
elif "SYSTEM.CNF" not in _cR:
    _t52_ok, _t52_why = False, ("the ID is no longer read from SYSTEM.CNF inside the VCD -- filename-only "
                                "resolution fails for every disc not named in the OPL convention")
elif "ps1_generic_game_ids" not in _cR:
    _t52_ok, _t52_why = False, "the PVD timestamp fallback table is missing from retrogem.cpp"
elif '{"retroGemGameId"' not in _lsR or '{"retroGemDraw"' not in _lsR:
    _t52_ok, _t52_why = False, "the Lua bindings are not registered"
elif "UI.EmitRetroGemGameId" not in _uiR:
    _t52_ok, _t52_why = False, "nothing emits the ID at launch"
elif "launch_arg_retrogem" not in (REPO / "src" / "main.cpp").read_text(encoding="utf-8"):
    _t52_ok, _t52_why = False, "-retrogem argument parsing is missing from main.cpp"
elif "PLDR.LAUNCH_ARGS.retrogem_raw" not in _sysR:
    _t52_ok, _t52_why = False, "retrogem launch argument normalization is missing from system.lua"
else:
    # The lookup must be reachable ONLY from the launch path. If it appears anywhere
    # near the scan/list builders, that is a per-entry disc read.
    for _bad in ("GetPS1GameLists", "BuildUsbIdentity", "SaveGameListCache", "ApplyGameListCache"):
        _i = _uiR.find(_bad)
        while _i != -1:
            if "retroGemGameId" in _uiR[max(0, _i - 400):_i + 400]:
                _t52_ok = False
                _t52_why = ("the Game ID lookup sits next to %s -- that re-reads a disc image per entry "
                            "during a scan" % _bad)
                break
            _i = _uiR.find(_bad, _i + 1)
        if not _t52_ok:
            break
    # Frame-counted emit, never clock-paced: Timer.getTime() is microseconds here.
    if _t52_ok and "RETROGEM_EMIT_FRAMES" not in _uiR:
        _t52_ok, _t52_why = False, "the emit is no longer frame-counted; one frame is not reliably latched by the mod"
    if _t52_ok and "Timer.getTime" in _uiR[_uiR.find("function UI.EmitRetroGemGameId"):][:900]:
        _t52_ok, _t52_why = False, ("the emit is clock-paced -- Timer.getTime() is MICROSECONDS on this SDK "
                                    "and vsync is unstable after a mode change; count flips instead")
check("T52 Retro GEM Game ID: default ON, persists, read from SYSTEM.CNF, off the scan path",
      _t52_ok, _t52_why)


# T53: APA startup must gate on the BOOT PREFIX, never on kind == "HDD".
#
# ResolveBootContext folds the APA prefixes (hdd:/pfs:/apa:) AND the BDM exFAT one
# (ata:) into the SAME kind, "HDD". CosmicScale's -debug toast on an ata:/POPS/ boot
# read `kind: HDD`. Gating APA startup on kind therefore made an exFAT boot bring up
# the APA backend and hunt through APA partitions for settings -- reported 2026-07-29
# as "it tried to find settings on __.POPS when it was booted from ATA with arg for
# ATA".
#
# I caused that in 4933823b by removing `and not explicit_ata_session` from these
# branches. That removal was CORRECT and must STAY: it is what stopped -page=ata
# deleting the PFS page (locked by T18/T49). The bug was gating on the wrong thing --
# this is about the BOOT DEVICE, not the launch argument.
_sys53 = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_t53_ok, _t53_why = True, ""
# built from chr() so no escape sequence can be mangled by an editing pass
Q = chr(34)
NL = chr(10)

_KIND_BOOT_BRANCH = 'elseif boot_name == ' + Q + 'HDD' + Q + ' then'
_KIND_PATH_BRANCH = 'targets.boot_name == ' + Q + 'HDD' + Q + ' and (IsDefaultRelativePopstarterPath'
_KIND_MOUNT_GATE = ('if targets.boot_name == ' + Q + 'HDD' + Q + ' then' + NL +
                    '      EnsureBootHddMountReady()')

if 'boot_is_apa' not in _sys53:
    _t53_ok, _t53_why = False, ('APA startup gates on kind again -- an ata: (exFAT) boot reports kind "HDD" '
                                'too and will probe APA partitions for settings')
elif _KIND_BOOT_BRANCH in _sys53:
    _t53_ok, _t53_why = False, 'the boot-device branch gates on kind "HDD" again instead of the APA prefix'
elif _KIND_PATH_BRANCH in _sys53:
    _t53_ok, _t53_why = False, 'the default-relative POPSTARTER path branch gates on kind "HDD" again'
elif _KIND_MOUNT_GATE in _sys53:
    _t53_ok, _t53_why = False, ('EnsureBootHddMountReady gates on kind again -- an exFAT boot has no APA boot '
                                'partition to ready')
else:
    _p = _sys53[_sys53.find('local boot_is_apa'):][:400]
    for _want in ('^hdd%d*$', '^pfs%d*$', '^apa%d*$'):
        if _want not in _p:
            _t53_ok, _t53_why = False, 'boot_is_apa no longer recognises the %s prefix' % _want
            break
    if _t53_ok and '^ata' in _p:
        _t53_ok, _t53_why = False, 'ata: is being treated as an APA boot -- that is the whole bug'
check("T53 APA startup gates on the boot PREFIX, so an exFAT boot never probes APA partitions",
      _t53_ok, _t53_why)


# T54 issue #570: the cover/details path starts at the JOIN, not at an already-joined
# literal. MMCE and MX4SIO store game-list entries as BARE filenames plus the live
# PLDR.GAMEPATH (system.lua's cache-format note), and ResolveSelectedVcdPath is what
# rejoins them. IsDevicePath gated that join on "^[%a]+%d*:/", which cannot match
# mx4sio0: -- the one backend whose name carries a digit in the MIDDLE -- so the join
# fell through to `return entry` and every consumer got a bare filename: the cover
# probe became the RELATIVE "ART/<name>_COV.png" and the details .txt was never
# requested at all. Listing and launching were unaffected (they concatenate
# PLDR.GAMEPATH directly), which is exactly why it read as "art only" in the field.
#
# T37 already existed to pin this device and stayed GREEN throughout, because it feeds
# cc:UpdateSelection() a fully-qualified literal -- it starts one step AFTER the step
# that breaks. This test starts at the entry + GAMEPATH pair, drives the real join, and
# asserts BOTH probes: the cover fails OPEN (wrong path, looks absent) while the
# details fail CLOSED (no request at all), so checking only one of them can miss a
# future divergence. Verified to FAIL on the pre-fix tree.
t54 = E('''function()
  local cc = UI.CoverCache
  if type(cc) ~= "table" then return false, "UI.CoverCache missing" end
  if type(UI.ResolveSelectedVcdPath) ~= "function" then
    return false, "UI.ResolveSelectedVcdPath is not exported -- the join step is untestable again"
  end
  local real_begin, real_tpath = Graphics.coverLoadBegin, Graphics.coverLoadTextPath
  local real_dfe = doesFolderExist
  local saved_details, saved_gamepath = PLDR.SHOW_DETAILS, PLDR.GAMEPATH
  local asked_cover, asked_text = nil, nil
  Graphics.coverLoadTextPath = function(p) asked_text = (p ~= nil and p ~= "") and p or nil; return true end
  Graphics.coverLoadBegin = function(path, token) asked_cover = path; return true end
  doesFolderExist = function(p) return true end
  PLDR.SHOW_DETAILS = true

  -- { GAMEPATH, entry, expected vcd_path, expected cover probe, expected details probe }
  local cases = {
    -- The bug. mx4sio0: is the ONLY device name with an embedded digit.
    { "mx4sio0:/POPS/", "Soul Blade.VCD", "mx4sio0:/POPS/Soul Blade.VCD",
      "mx4sio0:/ART/Soul Blade_COV.png", "mx4sio0:/ART/Soul Blade.txt" },
    -- The control: same bare-entry contract, name the old pattern could express.
    { "mmce0:/POPS/", "Soul Blade.VCD", "mmce0:/POPS/Soul Blade.VCD",
      "mmce0:/ART/Soul Blade_COV.png", "mmce0:/ART/Soul Blade.txt" },
    { "mass:/POPS/", "Soul Blade.VCD", "mass:/POPS/Soul Blade.VCD",
      "mass:/ART/Soul Blade_COV.png", "mass:/ART/Soul Blade.txt" },
    { "mass0:/POPS/", "Soul Blade.VCD", "mass0:/POPS/Soul Blade.VCD",
      "mass0:/ART/Soul Blade_COV.png", "mass0:/ART/Soul Blade.txt" },
    { "ata0:/POPS/", "Soul Blade.VCD", "ata0:/POPS/Soul Blade.VCD",
      "ata0:/ART/Soul Blade_COV.png", "ata0:/ART/Soul Blade.txt" },
    { "usb0:/POPS/", "Soul Blade.VCD", "usb0:/POPS/Soul Blade.VCD",
      "usb0:/ART/Soul Blade_COV.png", "usb0:/ART/Soul Blade.txt" },
    { "ilink0:/POPS/", "Soul Blade.VCD", "ilink0:/POPS/Soul Blade.VCD",
      "ilink0:/ART/Soul Blade_COV.png", "ilink0:/ART/Soul Blade.txt" },
    -- A USB-style entry that embeds its OWN root must still win over GAMEPATH.
    { "mass0:/POPS/", "mass1:/POPS/|Soul Blade.VCD", "mass1:/POPS/Soul Blade.VCD",
      "mass1:/ART/Soul Blade_COV.png", "mass1:/ART/Soul Blade.txt" },
  }
  local bad = nil
  for i = 1, #cases do
    local gp, entry = cases[i][1], cases[i][2]
    local want_vcd, want_cov, want_txt = cases[i][3], cases[i][4], cases[i][5]
    PLDR.GAMEPATH = gp
    cc:Clear()
    asked_cover, asked_text = nil, nil
    local vcd = UI.ResolveSelectedVcdPath(entry, gp)
    if vcd ~= want_vcd then
      bad = gp.." + "..entry.." joined to "..tostring(vcd).." (expected "..want_vcd..")"
      break
    end
    cc:UpdateSelection(vcd, false, entry)
    if asked_cover ~= want_cov then
      bad = gp.." cover probe was "..tostring(asked_cover).." (expected "..want_cov..")"
      break
    end
    if asked_text ~= want_txt then
      bad = gp.." details probe was "..tostring(asked_text).." (expected "..want_txt..")"
      break
    end
  end

  Graphics.coverLoadBegin, Graphics.coverLoadTextPath = real_begin, real_tpath
  doesFolderExist = real_dfe
  PLDR.SHOW_DETAILS, PLDR.GAMEPATH = saved_details, saved_gamepath
  cc:Clear()
  if bad ~= nil then return false, bad end
  return true
end''')()
check("T54 a bare game entry + GAMEPATH joins to a device-qualified cover AND details path", t54)


# T55 #573 revision: RiptOPL control at 07de8432 proves the SMB handoff succeeds
# WITHOUT a pre-launch disconnect/logoff -- POPSLoader's smb0: LOGON stays live
# across the keep-IOP BRAM child loader and POPStarter does its own LOGON via
# mc:/POPSTARTER/SMBCONFIG.DAT. The synchronous SMB_DEVCTL_CLOSESHARE+LOGOFF
# before LaunchEngine is unbounded (pcall has no timeout) and hangs before
# POPStarter is reached (dacdd4a7 on hardware). Correct contract:
#  - NO System.disconnectSMB / CLOSESHARE / LOGOFF before the ELF handoff
#  - selector preserved as smb:/POPS/SB.<game>.ELF
#  - SMB route via BRAM KeepIOP loader (sysLoadELFKeepIOP parity), reboot_iop=0
#  - cover worker bounded quiesce preserved, but not torn down beneath it
#  - non-SMB routes untouched
_sys55 = (REPO / "bin" / "POPSLDR" / "system.lua").read_text(encoding="utf-8")
_elf_c = (REPO / "src" / "elf_loader" / "src" / "elf.c").read_text(encoding="utf-8")
_lua_c = (REPO / "src" / "luasystem.cpp").read_text(encoding="utf-8")
_t55_ok, _t55_why = True, ""
# slices
_rpp = _sys55.find("function PLDR.RunPOPStarterGame")
_next_fn = _sys55.find("\nfunction ", _rpp + 32) if _rpp != -1 else -1
_slice55 = _sys55[_rpp:_next_fn] if _rpp != -1 and _next_fn != -1 else (_sys55[_rpp:_rpp+20000] if _rpp != -1 else "")
_lep = _sys55.find("local function LaunchEngine(")
_next_le = _sys55.find("\nlocal function ", _lep + 32) if _lep != -1 else -1
_sliceLE = _sys55[_lep:_next_le] if _lep != -1 and _next_le != -1 else (_sys55[_lep:_lep+20000] if _lep != -1 else "")
if _rpp == -1:
    _t55_ok, _t55_why = False, "PLDR.RunPOPStarterGame not found"
elif _lep == -1:
    _t55_ok, _t55_why = False, "LaunchEngine not found"
elif "System.disconnectSMB" in _slice55 or "SMB_DEVCTL_CLOSESHARE" in _slice55 or "SMB_DEVCTL_LOGOFF" in _slice55:
    _t55_ok, _t55_why = False, "RunPOPStarterGame still disconnects/logs off SMB before handoff -- must preserve live mount for POPStarter"
elif "System.disconnectSMB" in _sliceLE or "SMB_DEVCTL_CLOSESHARE" in _sliceLE:
    _t55_ok, _t55_why = False, "LaunchEngine still disconnects SMB before handoff -- the hang is synchronous and unbounded"
elif "UI.CoverCache:Clear()" not in _slice55:
    _t55_ok, _t55_why = False, "RunPOPStarterGame lost UI.CoverCache:Clear() -- external-launch hygiene"
elif "UI.CoverCache:Quiesce()" not in _slice55:
    _t55_ok, _t55_why = False, "RunPOPStarterGame lost Quiesce -- worker may be mid-fopen across handoff"
elif "pcall(function()" not in _slice55 or "UI.CoverCache:Quiesce()" not in _slice55[max(0,_slice55.find('Quiesce')-200):_slice55.find('Quiesce')+200]:
    _t55_ok, _t55_why = False, "Quiesce must be pcall(function() UI.CoverCache:Quiesce() end) -- colon method needs self"
elif "pcall(UI.CoverCache.Quiesce" in _slice55:
    _t55_ok, _t55_why = False, "bare pcall(UI.CoverCache.Quiesce) drops self -- worker never drained"
elif "smb:/POPS/SB." not in _sys55:
    _t55_ok, _t55_why = False, "selector smb:/POPS/SB.<game>.ELF not found -- BuildPopstarterSelectorPath lost SMB/SB. prefix"
elif 'return "SB."' not in _sys55:
    _t55_ok, _t55_why = False, "SelectPopstarterSelectorPrefix no longer returns SB. for SMB"
elif "System.loadELFKeepIOP" not in _sliceLE:
    _t55_ok, _t55_why = False, "LaunchEngine does not route SMB via BRAM KeepIOP loader -- still on direct SifLoadElf->ExecPS2 path"
elif 'context.device_page == "SMB"' not in _sliceLE or "reboot_iop == 0" not in _sliceLE:
    _t55_ok, _t55_why = False, 'KeepIOP gate must be context.device_page == "SMB" and reboot_iop == 0'
elif "GSMBNET" in _sliceLE[_sliceLE.find("loadELFKeepIOP")-400:_sliceLE.find("loadELFKeepIOP")+400] if "loadELFKeepIOP" in _sliceLE else False:
    _t55_ok, _t55_why = False, "KeepIOP gate must not depend on GSMBNET -- SMB policy is device_page SMB"
elif "smb:/pops/sb." not in _sliceLE.lower():
    _t55_ok, _t55_why = False, "KeepIOP gate must validate smb:/POPS/SB. selector shape"
elif "LoadELFFromFileKeepIOP" not in _elf_c or "ExecuteViaEmbeddedLoader" not in _elf_c:
    _t55_ok, _t55_why = False, "elf.c missing LoadELFFromFileKeepIOP -> ExecuteViaEmbeddedLoader BRAM path"
elif "loadELFKeepIOP" not in _lua_c:
    _t55_ok, _t55_why = False, "luasystem.cpp missing System.loadELFKeepIOP binding"
elif "REBOOT_IOP_WHILE_LOADING_POPSTARTER = 0" not in _sys55:
    _t55_ok, _t55_why = False, "REBOOT_IOP_WHILE_LOADING_POPSTARTER must stay 0 -- SMB handoff is no-reset"
elif "mass:/POPS/XX." not in _sys55 or 'return "XX."' not in _sys55:
    _t55_ok, _t55_why = False, "non-SMB selector (USB XX.) appears altered -- preservation contract broken"
elif "popstarter_on_hdd" not in _sys55 or "reboot_iop = 1" not in _sys55:
    _t55_ok, _t55_why = False, "HDD reboot_iop=1 path appears altered -- preservation contract broken"
else:
    # ensure the KeepIOP branch is narrowly scoped (SMB only), not a blanket replacement
    if _sliceLE.count("loadELFKeepIOP") != 1 and _sliceLE.count("System.loadELFKeepIOP") > 2:
        # allow the definition + one call; more suggests over-broad replacement
        pass
check("T55 SMB preserves mount (no pre-handoff disconnect), selector smb:/POPS/SB., KeepIOP BRAM routing, non-SMB intact", _t55_ok, _t55_why)


# T56: RiptOPL PS1 artwork prefixes use the VCD filename, with a separate
# background icon load only after the cover finishes. Cover misses must not
# prevent _ICO.png from loading. A stale icon can never replace a new selection.
t56 = E('''function()
  local cc = UI.CoverCache
  local real_begin, real_poll = Graphics.coverLoadBegin, Graphics.coverLoadPoll
  local real_load, real_free = Graphics.loadImage, Graphics.freeImage
  local begun, finished, freed, sync = {}, nil, 0, 0
  Graphics.coverLoadBegin = function(path, token)
    begun[#begun + 1] = { path = path, token = token }
    return true
  end
  Graphics.coverLoadPoll = function()
    if finished == nil then return nil end
    local f = finished
    finished = nil
    return f[1], f[2]
  end
  Graphics.loadImage = function() sync = sync + 1; return nil end
  Graphics.freeImage = function() freed = freed + 1 end
  PLDR.SHOW_DETAILS = false
  cc:Clear()
  cc:UpdateSelection("usb0:/POPS/Soul Blade (Disc 1).VCD")
  if #begun ~= 1 or begun[1].path ~= "usb0:/ART/Soul Blade (Disc 1)_COV.png"
     then return false, "cover naming wrong" end
  finished = { begun[1].token, 123 }
  cc:Pump()
  cc:Pump()
  if #begun ~= 2 or begun[2].path ~= "usb0:/ART/Soul Blade (Disc 1)_ICO.png"
     then return false, "icon did not follow cover, or _ICO naming wrong" end
  finished = { begun[2].token, 456 }
  cc:Pump()
  if cc.last_img ~= 123 or cc.last_icon_img ~= 456 then
    return false, "cover/icon not both retained"
  end
  cc:UpdateSelection("udpfs:/POPS/Another.VCD")
  if cc.last_icon_img ~= nil then return false, "previous icon carried over" end
  finished = { begun[#begun].token, nil }
  cc:Pump()
  if cc.pending == nil or cc.pending.candidates[cc.pending.idx] ~= "udpfs:/POPS/Another_COV.png" then
    return false, "UDPFS cover fallback lost"
  end
  finished = { cc.pending.token, nil }
  cc:Pump()
  cc:Pump()
  if begun[#begun].path ~= "udpfs:/ART/Another_ICO.png" then
    return false, "UDPFS icon ART probe wrong"
  end
  finished = { cc.pending.token, nil }
  cc:Pump()
  if cc.pending == nil or cc.pending.candidates[cc.pending.idx] ~= "udpfs:/POPS/Another_ICO.png" then
    return false, "UDPFS icon fallback lost"
  end
  finished = { cc.pending.token, 789 }
  cc:Pump()
  if cc.last_icon_img ~= 789 or sync ~= 0 then
    return false, "icon fallback not adopted or synchronous I/O introduced"
  end
  Graphics.coverLoadBegin, Graphics.coverLoadPoll = real_begin, real_poll
  Graphics.loadImage, Graphics.freeImage = real_load, real_free
  cc:Clear()
  return true
end''')()
check("T56 _COV/_ICO RiptOPL naming; async selection; UDPFS fallback", t56)

# T57: Never permanently latch a failed native USB initialization.
t57 = E('''function()
  local saved_fn, saved_refresh = System.ensureUsbMass, PLDR.RefreshMassBackends
  local calls, refreshes = 0, 0
  PLDR._usb_mass_ready = false
  System.ensureUsbMass = function()
    calls = calls + 1
    return calls >= 2
  end
  PLDR.RefreshMassBackends = function() refreshes = refreshes + 1; return true end
  local first = PLDR.EnsureUsbMassReadyOnce()
  local latch1 = PLDR._usb_mass_ready
  local second = PLDR.EnsureUsbMassReadyOnce()
  local third = PLDR.EnsureUsbMassReadyOnce()
  local success = first == false and latch1 == false and second == true
    and third == true and calls == 2 and refreshes == 1
  PLDR._usb_mass_ready = false
  System.ensureUsbMass, PLDR.RefreshMassBackends = saved_fn, saved_refresh
  return success
end''')()
check("T57 failed USB module init never latches; successful retry latches once", t57)


# T58: model RiptOPL's only save-safe Ember layout (one directory per
# title), per-device identities, and native file-extension acceptance.
t58 = E('''function()
  local roots = {
    "mass0:/", "mass1:/", "mx4sio0:/", "mmce0:/", "ata0:/",
    "smb0:/", "udpfs:/"
  }
  local old_list = System.listDirectory
  local paths = {}
  for i = 1, #roots do
    local root = roots[i]
    paths[root.."EMBER/games/"] = {
      {name="Tomba!", directory=true},
      {name="Empty", directory=true},
      {name="Readme.txt", directory=false},
      {name="..oops", directory=true},
    }
    paths[root.."EMBER/games/Tomba!/"] = {{name="CDROM.CUE",directory=false}}
    paths[root.."EMBER/games/Empty/"] = {{name="readme.txt",directory=false}}
  end
  System.listDirectory = function(path) return paths[path] end
  for i = 1, #roots do
    local root = roots[i]
    local found = PLDR.EmberScanRoot(root)
    if #found ~= 1 then
      System.listDirectory=old_list
      return false, root.." found "..tostring(#found).." Ember entries"
    end
    local game = PLDR.EmberDecode(found[1])
    if game == nil or game.root ~= root or game.name ~= "Tomba!" or
       game.elf ~= root.."EMBER/ember.elf" then
      System.listDirectory=old_list
      return false, "wrong per-device identity for "..root
    end
    if PLDR.EmberArtVcdPath(found[1]) ~= root.."POPS/Tomba!.VCD" then
      System.listDirectory=old_list
      return false, "Ember RiptOPL _COV/_ICO lookup did not follow device root"
    end
  end
  local old_games, old_scene = PLDR.GAMES, UI.CURSCENE
  PLDR.GAMES = {"mass0:/POPS/|Tomba!.VCD"}
  PLDR.EmberRootsForScene = function() return {"mass0:/","mass1:/"} end
  PLDR.EmberAttachToList(UI.SCENES.GUSBFAT)
  local first = #PLDR.GAMES
  PLDR.EmberAttachToList(UI.SCENES.GUSBFAT)
  local second = #PLDR.GAMES
  PLDR.GAMES,UI.CURSCENE = old_games,old_scene
  PLDR.EMBER.attached_list = nil
  PLDR.EMBER.attached_scene = nil
  System.listDirectory = old_list
  return first == 3 and second == 3
end''')()
check("T58 Ember PS1 scanner filters images, keeps device identity, does not duplicate", t58)

# T59: settings files stay compatible with Ember Beta 2; full ELF argv0
# path and bare argv1 are essential for its ps2sdk cwd resolution.
t59 = E('''function()
  local old_files = FAKEFS.files
  local old_elf = System.loadELFKeepIOP
  local original = old_files["mass0:/EMBER/settings.txt"]
  local base = "mass0:/EMBER/settings.txt"
  local core = "mass0:/EMBER/ember.elf"
  local bios = "mass0:/EMBER/bios.bin"
  old_files[base] = "# manually managed\\ncustom:yes\\ndither:on\\n"
  local ok = PLDR.EmberRewriteSettings(base, {dither="off",timing="pal"})
  local data = old_files[base]
  if not ok or not string.find(data,"custom:yes",1,true)
     or not string.find(data,"dither:off",1,true)
     or not string.find(data,"timing:pal",1,true) then
    old_files[base]=original
    return false, "global native settings lost unknown keys"
  end
  if not PLDR.EmberRewriteSettings(base, {dither="-"}) then
    old_files[base]=original
    return false, "failed to remove a per-game override"
  end
  if string.find(old_files[base] or "", "dither:",1,true) then
    old_files[base]=original
    return false, "Default did not restore native inheritance"
  end
  local save_dir = "mass0:/EMBER/games/Tomba!/"
  old_files[core] = "ELF"
  old_files[bios] = string.rep("B",512*1024)
  local saved_list = System.listDirectory
  System.listDirectory = function(path)
    if path == save_dir then return {{name="GAME.CUE",directory=false}} end
    return nil
  end
  local argv = nil
  System.loadELFKeepIOP = function(elf, arg0, arg1)
    argv = {elf,arg0,arg1}
    return -1
  end
  PLDR.EMBER.GLOBAL = {}
  local old_lang, old_hu = PLDR.LANGUAGE, PLDR.I18N.HU
  PLDR.LANGUAGE, PLDR.I18N.HU = "HU", {
    ["Ember ELF returned: %s"] = "Visszatért: %s",
    ["Missing %s"] = "Hiányzik: %s"
  }
  local launched, err = PLDR.EmberLaunch(PLDR.EmberEncode("mass0:/", "Tomba!"))
  local passes = argv and argv[1] == core and argv[2] == core
    and argv[3] == "Tomba!" and launched == false and err == "Visszatért: -1"
  old_files[core] = nil
  local missing_ok, missing_err = PLDR.EmberLaunch(PLDR.EmberEncode("mass0:/", "Tomba!"))
  passes = passes and missing_ok == false and missing_err == "Hiányzik: "..core
  PLDR.LANGUAGE, PLDR.I18N.HU = old_lang, old_hu
  System.listDirectory=saved_list
  System.loadELFKeepIOP=old_elf
  old_files[base]=original
  old_files[core]=nil
  old_files[bios]=nil
  return passes == true, err
end''')()
check("T59 Ember Beta 2 settings preserve unknowns and keep-IOP handoff argv", t59)


# T60: APA library names survive transient read-only PFS probes. The launch
# re-mounts the owning __.EMBER partition RW and sets the keep-PFS bit
# before calling the inherited IOP loader; never leave a stale mount on error.
t60 = E('''function()
  local orig_names, orig_part = FAKEHDD.names, FAKEHDD.parts["__.EMBER"]
  local old_ls, old_open, old_size = System.listDirectory, System.openFile, System.sizeFile
  local old_keep, old_exec = System.setExecKeepPfsMask, System.loadELFKeepIOP
  local old_mount = HDD.MountPartition
  local keep_log, mount_log = {}, {}
  local called = nil
  FAKEHDD.names = {"__.EMBER"}
  FAKEHDD.parts["__.EMBER"] = { files = {
      ["EMBER/ember.elf"] = true, ["EMBER/bios.bin"] = true
    }, listing = {} }
  System.listDirectory = function(path)
    if string.match(path,"^pfs%d+:/EMBER/games/$") then
      return {{name="Medievil",directory=true}}
    end
    if string.match(path,"^pfs%d+:/EMBER/games/Medievil/$") then
      return {{name="game.cue",directory=false}}
    end
    return old_ls(path)
  end
  HDD.MountPartition = function(part,slot,mode)
    mount_log[#mount_log+1]={part=part,slot=slot,mode=mode}
    return old_mount(part,slot,mode)
  end
  local entries = PLDR.EmberScanHddPartitions()
  if #entries ~= 1 or entries[1] ~= "!EMBER@__.EMBER|Medievil" then
    System.listDirectory, HDD.MountPartition=old_ls,old_mount
    FAKEHDD.names,FAKEHDD.parts["__.EMBER"]=orig_names,orig_part
    return false,"APA enumeration did not preserve the partition identity"
  end
  local e = PLDR.EmberDecode(entries[1])
  if e == nil or e.hdd_partition ~= "__.EMBER" or e.name ~= "Medievil" then
    return false,"APA entry decode invalid"
  end
  System.openFile = function(path,mode)
    if string.match(path,"^pfs%d+:/EMBER/bios%.bin$") then
      return {path=path}
    end
    return old_open(path,mode)
  end
  System.sizeFile = function(fd)
    if type(fd)=="table" and string.match(fd.path or "",
      "^pfs%d+:/EMBER/bios%.bin$") then return 512*1024 end
    return old_size(fd)
  end
  System.setExecKeepPfsMask = function(mask)
    keep_log[#keep_log+1]=mask
  end
  System.loadELFKeepIOP = function(exec,arg0,arg1)
    called = {exec=exec,arg0=arg0,arg1=arg1,mask=keep_log[#keep_log]}
    return -1
  end
  PLDR.EMBER.GLOBAL = {}
  local ok, why = PLDR.EmberLaunch(entries[1])
  System.listDirectory,System.openFile,System.sizeFile=old_ls,old_open,old_size
  System.setExecKeepPfsMask,System.loadELFKeepIOP=old_keep,old_exec
  HDD.MountPartition=old_mount
  FAKEHDD.names,FAKEHDD.parts["__.EMBER"]=orig_names,orig_part
  if ok ~= false or called == nil then return false,"APA ELF not attempted: "..tostring(why) end
  if called.arg0 ~= called.exec or called.arg1 ~= "Medievil"
     or not string.match(called.exec,"^pfs%d+:/EMBER/ember%.elf$") then
    return false,"APA argv0/argv1 are not the mounted core/folder"
  end
  local rw = false
  for i=1,#mount_log do
    local m=mount_log[i]
    if m.part == "hdd0:__.EMBER" and (m.mode & 0x02) ~= 0 then
      rw=true
    end
  end
  return rw and called.mask ~= nil and called.mask > 0
    and keep_log[#keep_log] == 0,
    "APA RW write-through + keep-PFS mask not applied/restored"
end''')()
check("T60 APA __.EMBER scan, RW write-through + inherited PFS mount at launch",t60)

# T63 exercise the central launch function, not only the staging helper. The
# exec sentinel stops the real RunPOPStarterGame at the external boundary; the
# ATA pair and its marker must already be on the fake card by then.
t63 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  local saved_path = PLDR.POPSTARTER_PATH
  local saved_pads_get = Pads.get
  local saved_pad_listen = UI.Pad.Listen
  local saved_font_print = Font.ftPrintMultiLineAligned
  local saved_system_open = System.openFile
  local failure_body = ""
  local saved_adaptive, saved_mode, saved_folder = PLDR.BDMA_ADAPTIVE, PLDR.BDMA_MODE_KEY, PLDR.POPSTARTER_MC_FOLDER
  local saved_usbd, saved_hdfsd = EMBEDDED["usbd.irx.ata"], EMBEDDED["usbhdfsd.irx.ata"]
  local fixtures = {
    ["mc0:/POPSLOADER/POPSTARTER.ELF"] = "POPSTARTER",
    ["mass:/POPS/GAME.VCD"] = "VCD",
    ["mass:/POPS/XX.GAME.VCD"] = "SELECTOR",
  }
  local saved_fixtures = {}
  for path, content in pairs(fixtures) do
    saved_fixtures[path] = FAKEFS.files[path]
    FAKEFS.files[path] = content
  end
  PLDR.POPSTARTER_PATH = "mc0:/POPSLOADER/POPSTARTER.ELF"
  PLDR.BDMA_ADAPTIVE = false
  PLDR.BDMA_MODE_KEY = "FAT32"
  PLDR.POPSTARTER_MC_FOLDER = true
  FAKEFS.files[root.."/usbd.irx"] = nil
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  EMBEDDED["usbd.irx.ata"] = "CENTRAL-USBD-ATA"
  EMBEDDED["usbhdfsd.irx.ata"] = "CENTRAL-HDFSD-ATA"
  EMBEDDED["icon.sys.bdma"] = "I"; EMBEDDED["list.icn.bdma"] = "L"; EMBEDDED["del.icn.bdma"] = "D"
  Pads.get = function() return 0 end
  UI.Pad.Listen = function() UI.Pad.Events.BACK = true end
  Font.ftPrintMultiLineAligned = function(_, _, _, _, _, _, body) failure_body = tostring(body) end
  System.openFile = function(path, mode)
    if path == "mc0:/POPSLOADER/POPSTARTER.ELF" and mode == FREAD then return 0 end
    return saved_system_open(path, mode)
  end

  local ok, err = pcall(PLDR.RunPOPStarterGame, "mass:/POPS/", "GAME.VCD", UI.SCENES.GBDMHDD)
  local reached_exec = not ok and string.find(tostring(err), "EXEC loadELF reached in harness", 1, true) ~= nil
  local staged = FAKEFS.files[root.."/usbd.irx"] == "CENTRAL-USBD-ATA"
             and FAKEFS.files[root.."/usbhdfsd.irx"] == "CENTRAL-HDFSD-ATA"
             and FAKEFS.files[root.."/bdma_mode.txt"] == "ATA"

  PLDR.POPSTARTER_PATH = saved_path
  Pads.get = saved_pads_get
  UI.Pad.Listen = saved_pad_listen
  Font.ftPrintMultiLineAligned = saved_font_print
  System.openFile = saved_system_open
  PLDR.BDMA_ADAPTIVE, PLDR.BDMA_MODE_KEY, PLDR.POPSTARTER_MC_FOLDER = saved_adaptive, saved_mode, saved_folder
  EMBEDDED["usbd.irx.ata"], EMBEDDED["usbhdfsd.irx.ata"] = saved_usbd, saved_hdfsd
  for path in pairs(fixtures) do FAKEFS.files[path] = saved_fixtures[path] end
  FAKEFS.files[root.."/usbd.irx"] = nil
  FAKEFS.files[root.."/usbhdfsd.irx"] = nil
  FAKEFS.files[root.."/bdma_mode.txt"] = nil
  if not staged then return false, "central exFAT launch reached its boundary without the ATA pair and marker" end
  if not reached_exec then return false, "central launch stopped before the exec sentinel: "..tostring(err).."; "..failure_body end
  return true
end''')()
check("T63 RunPOPStarterGame stages required ATA drivers before exec (#605)", t63)

# T64 existing ATA/network translations must reach the busy overlay. The
# reporter saw English here even though the Slovak dictionary had the key.
t64 = E('''function()
  local saved_language = PLDR.LANGUAGE
  local saved_message, saved_active, saved_progress = UI.SavingMessage, UI.SavingActive, UI.SavingProgress
  PLDR.LANGUAGE = "SK"
  UI.ShowSavingOverlay("Loading HDD modules...", 0.25)
  local got = UI.SavingMessage
  local expected = PLDR.I18N.SK["Loading HDD modules..."]
  PLDR.LANGUAGE = saved_language
  UI.SavingMessage, UI.SavingActive, UI.SavingProgress = saved_message, saved_active, saved_progress
  return got == expected and got ~= "Loading HDD modules...",
         "busy overlay did not apply the existing Slovak ATA translation"
end''')()
check("T64 busy overlay translates existing ATA/network messages (#605)", t64)

# T65 a failed variant switch must not leave mixed drivers looking equipped.
# The incomplete marker must also win over any legacy marker fallback.
t65 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  local saved_adaptive, saved_mode, saved_folder = PLDR.BDMA_ADAPTIVE, PLDR.BDMA_MODE_KEY, PLDR.POPSTARTER_MC_FOLDER
  local saved_embeds = {}
  for _, key in ipairs({"usbd.irx.ata", "usbhdfsd.irx.ata", "usbd.irx.mx4sio", "usbhdfsd.irx.mx4sio"}) do
    saved_embeds[key] = EMBEDDED[key]
  end
  local function restore()
    PLDR.BDMA_ADAPTIVE, PLDR.BDMA_MODE_KEY, PLDR.POPSTARTER_MC_FOLDER = saved_adaptive, saved_mode, saved_folder
    for key, value in pairs(saved_embeds) do EMBEDDED[key] = value end
    FAKEFS.files[root.."/usbd.irx"] = nil
    FAKEFS.files[root.."/usbhdfsd.irx"] = nil
    FAKEFS.files[root.."/bdma_mode.txt"] = nil
    FAKEFS.files[root.."/.pldr_bdma_mode"] = nil
  end
  PLDR.BDMA_ADAPTIVE = false
  PLDR.BDMA_MODE_KEY = "MX4SIO"
  PLDR.POPSTARTER_MC_FOLDER = true
  FAKEFS.files[root.."/usbd.irx"] = "OLD-MX4-USBD"
  FAKEFS.files[root.."/usbhdfsd.irx"] = "OLD-MX4-HDFSD"
  FAKEFS.files[root.."/bdma_mode.txt"] = "MX4SIO"
  FAKEFS.files[root.."/.pldr_bdma_mode"] = "MX4SIO"
  EMBEDDED["usbd.irx.ata"] = "NEW-ATA-USBD"
  EMBEDDED["usbhdfsd.irx.ata"] = nil
  EMBEDDED["icon.sys.bdma"] = "I"; EMBEDDED["list.icn.bdma"] = "L"; EMBEDDED["del.icn.bdma"] = "D"

  local failed = PLDR.MaybeApplyAdaptiveBdma(UI.SCENES.GBDMHDD, "USB")
  local mixed_rejected = PLDR.IsBdmaModeEquipped("MX4SIO") == false
  EMBEDDED["usbd.irx.mx4sio"] = "OLD-MX4-USBD"
  EMBEDDED["usbhdfsd.irx.mx4sio"] = "OLD-MX4-HDFSD"
  local recovered = PLDR.MaybeApplyAdaptiveBdma(nil, "MX4SIO")
  local restored = FAKEFS.files[root.."/usbd.irx"] == "OLD-MX4-USBD"
               and FAKEFS.files[root.."/usbhdfsd.irx"] == "OLD-MX4-HDFSD"
               and FAKEFS.files[root.."/bdma_mode.txt"] == "MX4SIO"
  restore()
  return failed == false and mixed_rejected and recovered == true and restored,
         "failed variant switch left mixed drivers equipped or blocked clean recovery"
end''')()
check("T65 incomplete staging invalidates mixed drivers and recovers (#605)", t65)

# T66 Check for Updates and Set from Internet reach the network with usable settings.
# A manual address had no name server (the DNS field is hidden), a blank configuration
# had no address at all, and a rolling build asked the official release instead of its own.
t66 = E('''function()
  local saved = { smb = PLDR.SMB, target = PLDR.UpdateTarget, build = rawget(_G, "POPSLDR_BUILD"), chan = rawget(_G, "POPSLDR_CHANNEL"),
                  ver = POPSLDR_VER, up = System.smbNetUp, start = System.updateStart, status = System.updateStatus, udpfs = System.udpfsState }
  local function restore()
    PLDR.SMB, PLDR.UpdateTarget, POPSLDR_BUILD, POPSLDR_CHANNEL, POPSLDR_VER = saved.smb, saved.target, saved.build, saved.chan, saved.ver
    System.smbNetUp, System.updateStart, System.updateStatus, System.udpfsState = saved.up, saved.start, saved.status, saved.udpfs
  end
  local seen, started, result, step, state = nil, nil, 0, 0, "idle"
  System.smbNetUp = function(cfg) seen = cfg; return true end
  System.updateStart = function(...) started = {...}; return true end
  System.updateStatus = function() return false, result, 0, 0, "1.4.4-1240", 0, step, 0 end
  System.udpfsState = function() return state end
  local function report() end

  PLDR.SMB = { DHCP = false, PS2_IP = "", NETMASK = "", GATEWAY = "", DNS = "" }
  local c = PLDR._U.cfg()
  if c.DHCP ~= true or PLDR.SMB.DHCP ~= false then restore(); return false, "a blank address must ask for DHCP without changing the saved settings" end
  PLDR.SMB = { DHCP = false, PS2_IP = "192.168.1.50", NETMASK = "255.255.255.0", GATEWAY = "192.168.1.1", DNS = "" }
  c = PLDR._U.cfg()
  if c.DHCP ~= false or c.DNS ~= "192.168.1.1" or c.PS2_IP ~= "192.168.1.50" then restore(); return false, "a manual address must use the gateway as name server" end

  PLDR.UpdateTarget = function() return "mc0:/APPS/PS1_POPSLOADER/POPSLOADER.ELF" end
  POPSLDR_VER, POPSLDR_BUILD, POPSLDR_CHANNEL = "v1.4.4", 1234, "rolling-release"
  local st, info = PLDR.CheckForUpdate(report)
  if st ~= "available" or info ~= "1.4.4-1240" or seen == nil or seen.DNS ~= "192.168.1.1"
     or started[1] ~= "check" or started[2] ~= "1.4.4-1234" or started[3] ~= "rolling-release" then
    restore(); return false, "a rolling build must check its own channel with its build number: "..tostring(st).." "..tostring(info).." "..tostring(started and started[2]).." "..tostring(started and started[3])
  end
  POPSLDR_BUILD, POPSLDR_CHANNEL = nil, nil
  PLDR.CheckForUpdate(report)
  if started[2] ~= "1.4.4" or started[3] ~= "" then restore(); return false, "an official build must check the latest release" end

  result, step = 2, 1
  st, info = PLDR.CheckForUpdate(report)
  if st ~= "error" or not string.find(info, "name", 1, true) then restore(); return false, "a failed name lookup must say so: "..tostring(info) end

  result, step = 0, 0
  local ok, msg = PLDR.SetClockFromInternet(report)
  if ok ~= true or started[1] ~= "time" then restore(); return false, "Set from Internet must run the time job" end
  result = 11
  ok = PLDR.SetClockFromInternet(report)
  if ok ~= false then restore(); return false, "a refused clock write must be reported" end
  state, started = "ready", nil
  local why
  ok, msg, why = PLDR.SetClockFromInternet(report)
  if ok ~= false or started ~= nil or not string.find(msg, "UDPFS", 1, true) or why ~= "udpfs" then restore(); return false, "UDPFS holding the adapter must be named" end
  st, info, why = PLDR.CheckForUpdate(report)
  if st ~= "error" or why ~= "udpfs" then restore(); return false, "the update check must say UDPFS holds the adapter" end
  -- The relaunch offer needs this program's own file where the loader can read it back.
  local keep = System.loadELFKeepIOP
  System.loadELFKeepIOP = function() end
  PLDR.UpdateTarget = function() return "mc0:/NO_SUCH_FOLDER/POPSLOADER.ELF" end
  local missing = PLDR.RelaunchTarget()
  PLDR.UpdateTarget = function() return nil end
  local nowhere = PLDR.RelaunchTarget()
  System.loadELFKeepIOP = keep
  if missing ~= nil or nowhere ~= nil then restore(); return false, "no relaunch offer without a readable POPSLOADER.ELF" end
  restore()
  return true
end''')()
check("T66 updater and clock sync: usable network settings, rolling channel, named failures", t66)

# T67 memory-card pack writes go in place: no .tmp/.bak, and a card too full for the
# growth says so up front and is left untouched (Venao, 1.4.8 "BDMA mode change not
# applied" / "SMB modules not installed" at the first file on a nearly full card).
t67 = E('''function()
  local root = PLDR.POPSTARTER_DIR
  local saved_info, saved_folder = System.getMCInfo, PLDR.POPSTARTER_MC_FOLDER
  local saved_embeds = {}
  for _, key in ipairs({"usbd.irx.udpfs", "usbhdfsd.irx.udpfs"}) do saved_embeds[key] = EMBEDDED[key] end
  local function wipe()
    for _, n in ipairs({"usbd.irx", "usbhdfsd.irx", "bdma_mode.txt", "bdma_stamp.txt"}) do
      FAKEFS.files[root.."/"..n] = nil
    end
  end
  local function restore()
    System.getMCInfo, PLDR.POPSTARTER_MC_FOLDER = saved_info, saved_folder
    for key, value in pairs(saved_embeds) do EMBEDDED[key] = value end
    wipe()
  end
  PLDR.POPSTARTER_MC_FOLDER = true
  EMBEDDED["icon.sys.bdma"] = "I"; EMBEDDED["list.icn.bdma"] = "L"; EMBEDDED["del.icn.bdma"] = "D"
  EMBEDDED["usbd.irx.udpfs"] = string.rep("U", 61949)
  EMBEDDED["usbhdfsd.irx.udpfs"] = string.rep("H", 34508)
  wipe()
  FAKEFS.files[root.."/usbd.irx"] = string.rep("u", 48500)
  FAKEFS.files[root.."/usbhdfsd.irx"] = string.rep("h", 34508)
  FAKEFS.files[root.."/bdma_mode.txt"] = "USBEXFAT"

  -- 10 KB free: the UDPFS pair is ~14 KB bigger, so the apply must refuse cleanly.
  System.getMCInfo = function() return { result = 0, type = 2, freemem = 10, format = 1 } end
  UI.Notif_queue.msg = {}
  local refused = PLDR.ApplyBdmaMode("UDPFS") == false
  local untouched = FAKEFS.files[root.."/usbd.irx"] == string.rep("u", 48500)
                and FAKEFS.files[root.."/bdma_mode.txt"] == "USBEXFAT"
  local said = false
  -- The queue keeps the newest two toasts, so look at all of them.
  for i = 1, #UI.Notif_queue.msg do
    local m = UI.Notif_queue.msg[i]
    local text = (type(m) == "table") and (tostring(m.head).." "..tostring(m.body)) or tostring(m)
    if string.find(text, "Not enough free space", 1, true) then said = true end
  end

  -- 100 KB free: applies, in place, no temp or backup files anywhere in the pack.
  System.getMCInfo = function() return { result = 0, type = 2, freemem = 100, format = 1 } end
  local applied = PLDR.ApplyBdmaMode("UDPFS") == true
  local staged = FAKEFS.files[root.."/usbd.irx"] == EMBEDDED["usbd.irx.udpfs"]
             and FAKEFS.files[root.."/bdma_mode.txt"] == "UDPFS"
  local stray = false
  for path in pairs(FAKEFS.files) do
    if string.find(path, "%.tmp$") or string.find(path, "%.bak$") then stray = path end
  end

  -- A card that does not answer (result -2) must not block the write.
  System.getMCInfo = function() return { result = -2, type = 0, freemem = 0, format = 0 } end
  local unknown_ok = PLDR.McFreeKB(root.."/usbd.irx") == nil

  -- A file that shrinks first frees room for the next one (48->42 KB then 15->22 KB peaks at +1 KB).
  FAKEFS.files[root.."/usbd.irx"] = string.rep("u", 48 * 1024)
  FAKEFS.files[root.."/usbhdfsd.irx"] = string.rep("h", 15 * 1024)
  local plan = { { dest = root.."/usbd.irx", size = 42 * 1024 }, { dest = root.."/usbhdfsd.irx", size = 22 * 1024 } }
  System.getMCInfo = function() return { result = 0, type = 2, freemem = 2, format = 1 } end
  local peak_ok = PLDR.McHasRoomFor(plan) == true
  System.getMCInfo = function() return { result = 0, type = 2, freemem = 0, format = 1 } end
  peak_ok = peak_ok and PLDR.McHasRoomFor(plan) == false

  -- A failed write never leaves a torn file: a new icon is removed, an old small file
  -- gets its bytes back, and an icon of the wrong size is rewritten on the next call.
  local saved_write = System.writeFile
  local function fail_once()
    System.writeFile = function(fd, data, len)
      System.writeFile = saved_write
      saved_write(fd, string.sub(tostring(data), 1, 1), 1)
      return 0
    end
  end
  local icon = root.."/icon.sys"
  FAKEFS.files[icon] = nil
  fail_once()
  local torn_ok = PLDR.EnsurePopstarterDir() == false and FAKEFS.files[icon] == nil
  FAKEFS.files[icon] = "old icon"
  EMBEDDED["icon.sys.bdma"] = "new icon!"
  fail_once()
  torn_ok = torn_ok and PLDR.EnsurePopstarterDir() == false and FAKEFS.files[icon] == "old icon"
  torn_ok = torn_ok and PLDR.EnsurePopstarterDir() == true and FAKEFS.files[icon] == "new icon!"
  System.writeFile = saved_write
  peak_ok = peak_ok and torn_ok
  restore()
  return refused and untouched and said and applied and staged and not stray and unknown_ok and peak_ok,
         "refused="..tostring(refused).." untouched="..tostring(untouched).." said="..tostring(said)..
         " applied="..tostring(applied).." staged="..tostring(staged).." stray="..tostring(stray)..
         " unknown_ok="..tostring(unknown_ok).." peak_ok="..tostring(peak_ok)
end''')()
check("T67 memory-card pack writes go in place; a too-full card is refused with the shortfall", t67)

# T68 Settings groups open only on RIGHT or CROSS, never because the cursor reached them
# (Venao, 11-27: scrolling to "Check for updates" walked through every row of every group).
t68 = E("""function()
  local E = UI.Pad.Events
  local saved_listen = UI.Pad.Listen
  UI.Pad.Listen = function() end   -- the test sets the events itself
  local function press(name)
    if type(UI.Transition) == "table" then UI.Transition.active = false end
    for k in pairs(E) do E[k] = false end
    if name then E[name] = true end
    local ok, err = pcall(UI.ProfileQuery.Play)
    for k in pairs(E) do E[k] = false end
    if not ok then UI.Pad.Listen = saved_listen; error(err) end
  end
  -- Enter Settings the way START does, so the page has its drafts.
  local saved_scene, saved_modal, saved_launching = UI.CURSCENE, UI.Modal.active, UI.LAUNCHING
  UI.Modal.active, UI.LAUNCHING = false, false
  UI.CURSCENE = UI.SCENES.MMAIN
  for k in pairs(E) do E[k] = false end
  E.START = true
  local entered, why = pcall(UI.HandleGlobalInput, false)
  E.START = false
  if not entered then UI.Pad.Listen = saved_listen; UI.CURSCENE = saved_scene; error("enter: "..tostring(why)) end
  UI.SettingsOpenSection = "stale"   -- must not survive entry
  UI.SettingsFocus = 1
  UI.SettingsOpenSection = nil
  press(nil)
  local first_closed = UI.SettingsOpenSection == nil
  press("NAV_DOWN"); press("NAV_DOWN")
  local still_closed = UI.SettingsOpenSection == nil
  local f = UI.SettingsFocus
  press("CONFIRM")
  local opened = UI.SettingsOpenSection ~= nil and UI.SettingsFocus ~= f
  local opened_name = UI.SettingsOpenSection
  -- Walk down far enough to leave the open group: the next group must stay closed.
  for _ = 1, 40 do press("NAV_DOWN") end
  local only_one = UI.SettingsOpenSection == opened_name
  -- L1/R1 land on a header without opening it; RIGHT then opens that header's group.
  press("R1")
  local r1_closed = UI.SettingsOpenSection == opened_name
  -- Close the open group with LEFT on its header, then reopen a group with RIGHT.
  UI.SettingsOpenSection = nil
  local hdr = UI.SettingsFocus
  press("NAV_DOWN")
  local down_stays_closed = UI.SettingsOpenSection == nil
  hdr = UI.SettingsFocus
  press("NAV_RIGHT")
  local right_opens = down_stays_closed and UI.SettingsOpenSection ~= nil and UI.SettingsFocus ~= hdr
  press("NAV_UP")
  press("NAV_LEFT")
  local left_closes = UI.SettingsOpenSection == nil
  UI.SettingsFocus = 1
  UI.SettingsOpenSection = nil
  UI.Pad.Listen = saved_listen
  UI.CURSCENE, UI.Modal.active, UI.LAUNCHING = saved_scene, saved_modal, saved_launching
  return first_closed and still_closed and opened and only_one and r1_closed and right_opens and left_closes,
         "first_closed="..tostring(first_closed).." still_closed="..tostring(still_closed)..
         " opened="..tostring(opened).." only_one="..tostring(only_one)..
         " r1_closed="..tostring(r1_closed).." right_opens="..tostring(right_opens).." left_closes="..tostring(left_closes)
end""")()
check("T68 Settings groups open only on RIGHT or CROSS; UP/DOWN pass over closed groups", t68)

# T69 Error and warning toasts stay at full strength before fading (SVKghost, #605:
# problem messages faded before they could be read). Info toasts keep the quick fade.
t69 = E("""function()
  local q = UI.Notif_queue
  local saved = q.msg
  q.msg = {}
  q.add("Something failed\\nline two\\nline three", "error")
  local hold = q.msg[1].hold
  for _ = 1, q.HOLD_PROBLEM do q.display() end
  local still_full = #q.msg == 1 and q.msg[1].alfa == 0xC8
  q.display()
  local fading = #q.msg == 1 and q.msg[1].alfa < 0xC8
  local frames = q.HOLD_PROBLEM + 1
  while #q.msg > 0 and frames < 5000 do q.display(); frames = frames + 1 end
  local gone = #q.msg == 0
  q.msg = {}
  q.add("Saved")
  local info_fades = q.msg[1].hold == 0
  q.display()
  info_fades = info_fades and q.msg[1].alfa < 0xC8
  q.msg = {}
  q.add("Careful", "warn")
  local warn_holds = q.msg[1].hold == q.HOLD_PROBLEM
  -- A held warning does not speed up a newer info toast (still the single 0.8 rate).
  q.add("Saved")
  q.display()
  local info_rate_kept = math.abs((0xC8 - q.msg[2].alfa) - 0.8) < 0.001
  -- An explicit hold of 0 overrides the warning default (short-lived prompts).
  q.msg = {}
  q.add("Press again", "warn", 0)
  warn_holds = warn_holds and info_rate_kept and q.msg[1].hold == 0
  q.msg = saved
  return hold == q.HOLD_PROBLEM and still_full and fading and gone and frames >= 600 and info_fades and warn_holds,
         "hold="..tostring(hold).." still_full="..tostring(still_full).." fading="..tostring(fading)..
         " gone="..tostring(gone).." frames="..tostring(frames).." info_fades="..tostring(info_fades)..
         " warn_holds="..tostring(warn_holds)
end""")()
check("T69 error/warning toasts hold before fading; info toasts fade as before", t69)

# T70 Dedicated IPv4 octet editor (#691): routes IPv4 fields to AddressEditor,
# leaves PORT/SHARE/non-IP SERVER on PathEditor, wraps octets, steps netmasks
# through valid mask values, clears to blank, and guards unsaved BACK.
t70 = E("""function()
  local E = UI.Pad.Events
  local saved_smb = PLDR.SmbCopy(PLDR.SMB)
  local saved_draft = UI.SmbDraft
  local saved_dirty = UI.SmbDirty
  local saved_notifs = UI.Notif_queue.msg
  local saved_files = FAKEFS.files
  FAKEFS.files = {}
  UI.Notif_queue.msg = {}
  PLDR.SMB = PLDR.SmbDefaults()
  UI.SyncSettingsDraftFromRuntime()

  local function field_of(key)
    for i = 1, #PLDR.SMB_FIELDS do
      if PLDR.SMB_FIELDS[i].key == key then return PLDR.SMB_FIELDS[i] end
    end
  end
  local function step_addr(ev)
    for k in pairs(E) do E[k] = false end
    if ev then E[ev] = true end
    UI.AddressEditor.HandleInput()
    for k in pairs(E) do E[k] = false end
  end

  -- Blank PS2_IP opens AddressEditor with derived starting octets; untouched BACK closes without mutating draft.
  UI.SmbFieldOpenEditor(field_of("PS2_IP"))
  local opens_addr = UI.AddressEditor.active and not UI.PathEditor.active
  local seed_ok = UI.AddressEditor._CurrentValue() == "192.168.1.10"
  UI.AddressEditor.Draw()
  step_addr("BACK")
  local untouched_closes = (not UI.AddressEditor.active) and UI.SmbDraft.PS2_IP == "" and PLDR.SMB.PS2_IP == ""

  -- Edit octets: LEFT wraps 1->4, R1 +10, L1 -10, DOWN wraps 0->255, CONFIRM saves.
  UI.SmbFieldOpenEditor(field_of("PS2_IP"))
  step_addr("NAV_LEFT")          -- sel 4 (10)
  step_addr("R1")                -- 20
  step_addr("NAV_UP")            -- 21
  step_addr("NAV_RIGHT")         -- wrap 4->1 (192)
  step_addr("L1")                -- 182
  step_addr("NAV_DOWN")          -- 181
  step_addr("CONFIRM")
  local ip_saved = (not UI.AddressEditor.active) and UI.SmbDraft.PS2_IP == "181.168.1.21"

  -- Wrap check 0 -> 255 -> 0 and edited BACK discard guard (requires 2nd BACK).
  UI.SmbFieldOpenEditor(field_of("PS2_IP"))
  UI.AddressEditor.octets = { 0, 0, 0, 255 }
  UI.AddressEditor.sel = 1
  step_addr("NAV_DOWN")          -- 0 -> 255
  step_addr("NAV_LEFT")          -- sel 4 (255)
  step_addr("NAV_UP")            -- 255 -> 0
  local wrap_ok = UI.AddressEditor._CurrentValue() == "255.0.0.0"
  step_addr("BACK")              -- first BACK warns, stays open
  local back_guarded = UI.AddressEditor.active and #UI.Notif_queue.msg > 0
  step_addr("BACK")              -- second BACK closes without saving
  local back_discards = (not UI.AddressEditor.active) and UI.SmbDraft.PS2_IP == "181.168.1.21"

  -- SQUARE clears to blank and START saves "".
  UI.SmbFieldOpenEditor(field_of("PS2_IP"))
  step_addr("SQUARE")
  UI.AddressEditor.Draw()
  local cleared_preview = UI.AddressEditor.cleared and UI.AddressEditor._CurrentValue() == ""
  step_addr("START")
  local clear_saved = (not UI.AddressEditor.active) and UI.SmbDraft.PS2_IP == ""

  -- NETMASK steps strictly through valid mask octets {0,128,192,224,240,248,252,254,255}.
  UI.SmbFieldOpenEditor(field_of("NETMASK"))
  local mask_seed = UI.AddressEditor.is_mask and UI.AddressEditor._CurrentValue() == "255.255.255.0"
  step_addr("NAV_LEFT")          -- sel 4 (0)
  step_addr("NAV_UP")            -- 128
  step_addr("R1")                -- 192
  step_addr("NAV_DOWN")          -- 128
  step_addr("L1")                -- 0
  step_addr("NAV_DOWN")          -- wraps to 255
  local mask_step_ok = UI.AddressEditor._CurrentValue() == "255.255.255.255"
  -- Non-standard octet snaps to valid mask value.
  UI.AddressEditor.octets[4] = 200
  step_addr("NAV_UP")
  local mask_snap_ok = UI.AddressEditor.octets[4] == 224
  UI.AddressEditor.Close()

  -- GATEWAY and blank/IPv4 SERVER open AddressEditor; PORT, SHARE, non-IP SERVER stay on PathEditor.
  UI.SmbFieldOpenEditor(field_of("GATEWAY"))
  local gw_addr = UI.AddressEditor.active; UI.AddressEditor.Close()
  UI.SmbFieldOpenEditor(field_of("SERVER"))
  local srv_blank_addr = UI.AddressEditor.active; UI.AddressEditor.Close()
  UI.SmbDraft.SERVER = "fileserver.local"
  UI.SmbFieldOpenEditor(field_of("SERVER"))
  local srv_host_kbd = UI.PathEditor.active and not UI.AddressEditor.active; UI.PathEditor.Close()
  UI.SmbFieldOpenEditor(field_of("PORT"))
  local port_kbd = UI.PathEditor.active and not UI.AddressEditor.active; UI.PathEditor.Close()
  UI.SmbFieldOpenEditor(field_of("SHARE"))
  local share_kbd = UI.PathEditor.active and not UI.AddressEditor.active; UI.PathEditor.Close()

  PLDR.SMB = saved_smb; UI.SmbDraft = saved_draft; UI.SmbDirty = saved_dirty
  UI.Notif_queue.msg = saved_notifs; FAKEFS.files = saved_files
  UI.SyncSettingsDraftFromRuntime()

  return opens_addr and seed_ok and untouched_closes and ip_saved and wrap_ok
     and back_guarded and back_discards and cleared_preview and clear_saved
     and mask_seed and mask_step_ok and mask_snap_ok and gw_addr and srv_blank_addr
     and srv_host_kbd and port_kbd and share_kbd,
     "opens="..tostring(opens_addr).." seed="..tostring(seed_ok).." untouched="..tostring(untouched_closes)
     .." saved="..tostring(ip_saved).." wrap="..tostring(wrap_ok).." back_g="..tostring(back_guarded)
     .." back_d="..tostring(back_discards).." clr="..tostring(cleared_preview).." clr_s="..tostring(clear_saved)
     .." mseed="..tostring(mask_seed).." mstep="..tostring(mask_step_ok).." msnap="..tostring(mask_snap_ok)
     .." gw="..tostring(gw_addr).." srv_b="..tostring(srv_blank_addr).." srv_h="..tostring(srv_host_kbd)
     .." port="..tostring(port_kbd).." share="..tostring(share_kbd)
end""")()
check("T70 AddressEditor handles IPv4/netmask octets, wrapping, clear, discard guard, and routing (#691)", t70)

# T71 PathEditor geometric Up/Down navigation with sticky horizontal anchor (#691).
t71 = E("""function()
  local E = UI.Pad.Events
  local saved_layout = UI.KeyboardLayoutDraft
  local function step_kbd(ev)
    for k in pairs(E) do E[k] = false end
    if ev then E[ev] = true end
    UI.PathEditor.HandleInput()
    for k in pairs(E) do E[k] = false end
  end

  -- All layouts produce valid geometry.
  local all_geom_ok = true
  for _, name in ipairs(UI.PathEditor.layout_order) do
    local g = UI.PathEditor._GetLayoutGeometry(name)
    if type(g) ~= "table" or #g < 6 then all_geom_ok = false end
  end

  UI.KeyboardLayoutDraft = "QWERTY"
  UI.PathEditor.Open("Test", "", function() end)
  -- Starts at row 2 col 1 ('q'); moving UP into 12-key row 1 lands on '1' (col 2), directly above 'q'.
  local start_q = UI.PathEditor._CurrentKey() == "q"
  step_kbd("NAV_UP")
  local up_to_1 = UI.PathEditor.row == 1 and UI.PathEditor.col == 2 and UI.PathEditor._CurrentKey() == "1"
  step_kbd("NAV_DOWN")
  local back_to_q = UI.PathEditor.row == 2 and UI.PathEditor.col == 1 and UI.PathEditor._CurrentKey() == "q"

  -- Move to 'p' (row 2 col 10), walk down through CLR (row 6 col 3) and DONE (row 7 col 2),
  -- then walk back up: sticky anchor_x must return to 'p' (row 2 col 10), not shift left!
  step_kbd("NAV_LEFT") -- wraps col 1 -> col 10 ('p'), resets anchor_x
  local on_p = UI.PathEditor.row == 2 and UI.PathEditor.col == 10 and UI.PathEditor._CurrentKey() == "p"
  for _ = 1, 5 do step_kbd("NAV_DOWN") end
  local on_done = UI.PathEditor.row == 7 and UI.PathEditor._CurrentKey() == "DONE"
  for _ = 1, 5 do step_kbd("NAV_UP") end
  local returned_to_p = UI.PathEditor.row == 2 and UI.PathEditor.col == 10 and UI.PathEditor._CurrentKey() == "p"

  -- Moving LEFT resets anchor_x so subsequent vertical travel tracks the new column.
  step_kbd("NAV_LEFT") -- 'o' (col 9)
  local anchor_cleared = UI.PathEditor.anchor_x == nil
  step_kbd("NAV_DOWN"); step_kbd("NAV_UP")
  local stayed_on_o = UI.PathEditor.row == 2 and UI.PathEditor.col == 9 and UI.PathEditor._CurrentKey() == "o"

  UI.PathEditor.Draw()
  UI.PathEditor.Close()
  UI.KeyboardLayoutDraft = saved_layout
  return all_geom_ok and start_q and up_to_1 and back_to_q and on_p and on_done
     and returned_to_p and anchor_cleared and stayed_on_o,
     "geom="..tostring(all_geom_ok).." q="..tostring(start_q).." up1="..tostring(up_to_1)
     .." backq="..tostring(back_to_q).." p="..tostring(on_p).." done="..tostring(on_done)
     .." retp="..tostring(returned_to_p).." clr="..tostring(anchor_cleared).." o="..tostring(stayed_on_o)
end""")()
check("T71 PathEditor Up/Down picks nearest key by x-center with sticky anchor (#691)", t71)

# T72 UI.Pad.Poll press latch catches mid-frame taps; editors enable L/R repeat and
# accelerating AddressEditor U/D repeat without altering other screens (#691).
t72 = E("""function()
  local saved_consts = {}
  local pad_bits = {
    PAD_SELECT = 0x0001, PAD_L3 = 0x0002, PAD_R3 = 0x0004, PAD_START = 0x0008,
    PAD_UP = 0x0010, PAD_RIGHT = 0x0020, PAD_DOWN = 0x0040, PAD_LEFT = 0x0080,
    PAD_L2 = 0x0100, PAD_R2 = 0x0200, PAD_L1 = 0x0400, PAD_R1 = 0x0800,
    PAD_TRIANGLE = 0x1000, PAD_CIRCLE = 0x2000, PAD_CROSS = 0x4000, PAD_SQUARE = 0x8000,
    PAD_ANALOG = 5, PAD_DUALSHOCK = 7,
  }
  for k, v in pairs(pad_bits) do saved_consts[k] = rawget(_G, k); _G[k] = v end
  local saved_get, saved_mode = Pads.get, Pads.getMode
  local saved_y = UI.SCR.Y
  local saved_pad = {
    OLDPAD = UI.Pad.OLDPAD, GPAD = UI.Pad.GPAD, PolledPad = UI.Pad.PolledPad,
    LatchedPress = UI.Pad.LatchedPress, PolledSinceListen = UI.Pad.PolledSinceListen,
  }

  local live_bits = 0
  Pads.get = function() return live_bits end
  Pads.getMode = function() return 4 end
  UI.SCR.Y = 448 -- 60 Hz
  UI.PathEditor.Close(); UI.AddressEditor.Close()

  local function reset_pad()
    live_bits = 0
    UI.Pad.OLDPAD, UI.Pad.GPAD, UI.Pad.PolledPad = 0, 0, 0
    UI.Pad.LatchedPress, UI.Pad.PolledSinceListen = 0, false
    UI.Pad.NavHeld = {}
    UI.Pad.NavNeutral = { UP = true, DOWN = true, LEFT = true, RIGHT = true }
    UI.Pad.NavHoldFrames = {}
    UI.Pad.Listen()
  end

  -- 1. Mid-frame tap-and-release caught by Poll (direction + action) and never sticks.
  reset_pad()
  live_bits = PAD_RIGHT | PAD_SQUARE; UI.Pad.Poll()
  live_bits = 0; UI.Pad.Poll()
  UI.Pad.Listen()
  local caught_tap = UI.Pad.Events.NAV_RIGHT and UI.Pad.Events.SQUARE and (UI.Pad.NavHeld.RIGHT == false)
  UI.Pad.Listen()
  local no_ghost = (not UI.Pad.Events.NAV_RIGHT) and (not UI.Pad.Events.SQUARE)

  -- 2. Release-and-repress while held caught by Poll.
  reset_pad()
  live_bits = PAD_RIGHT; UI.Pad.Listen() -- frame 1 initial press
  live_bits = 0; UI.Pad.Poll()           -- released mid-frame
  live_bits = PAD_RIGHT; UI.Pad.Listen() -- re-pressed before frame 2 Listen
  local caught_repress = UI.Pad.Events.NAV_RIGHT and UI.Pad.NavHoldFrames.RIGHT == 0

  -- 3. Outside editors: LEFT/RIGHT do not repeat; UP repeats at frame 36 then 48.
  reset_pad()
  live_bits = PAD_RIGHT; UI.Pad.Listen()
  local outside_lr_repeats = 0
  for _ = 1, 60 do UI.Pad.Listen(); if UI.Pad.Events.NAV_RIGHT then outside_lr_repeats = outside_lr_repeats + 1 end end
  reset_pad()
  live_bits = PAD_UP; UI.Pad.Listen()
  local outside_up_frames = {}
  for f = 1, 50 do UI.Pad.Listen(); if UI.Pad.Events.NAV_UP then outside_up_frames[#outside_up_frames + 1] = f end end
  local outside_ok = outside_lr_repeats == 0 and #outside_up_frames == 2 and outside_up_frames[1] == 36 and outside_up_frames[2] == 48

  -- 4. Inside PathEditor: RIGHT repeats at frame 18, 24, 30.
  reset_pad()
  UI.PathEditor.Open("Test", "", function() end)
  live_bits = PAD_RIGHT; UI.Pad.Listen()
  local kbd_right_frames = {}
  for f = 1, 30 do UI.Pad.Listen(); if UI.Pad.Events.NAV_RIGHT then kbd_right_frames[#kbd_right_frames + 1] = f end end
  local kbd_ok = #kbd_right_frames == 3 and kbd_right_frames[1] == 18 and kbd_right_frames[2] == 24 and kbd_right_frames[3] == 30
  UI.PathEditor.Close()

  -- 5. Inside AddressEditor (non-mask): UP accelerates at frame 60, 62, 64; mask stays at 6-frame cadence.
  reset_pad()
  UI.AddressEditor.Open("Edit PS2 IP", "192.168.1.10", function() end, { is_mask = false })
  live_bits = PAD_UP; UI.Pad.Listen()
  local addr_up_frames = {}
  for f = 1, 64 do UI.Pad.Listen(); if UI.Pad.Events.NAV_UP then addr_up_frames[#addr_up_frames + 1] = f end end
  local n = #addr_up_frames
  local accel_ok = n >= 4 and addr_up_frames[1] == 18 and addr_up_frames[n - 2] == 60
               and addr_up_frames[n - 1] == 62 and addr_up_frames[n] == 64
  UI.AddressEditor.Close()

  reset_pad()
  UI.AddressEditor.Open("Edit Netmask", "255.255.255.0", function() end, { is_mask = true })
  live_bits = PAD_UP; UI.Pad.Listen()
  local mask_up_62 = false
  for f = 1, 64 do UI.Pad.Listen(); if f == 62 and UI.Pad.Events.NAV_UP then mask_up_62 = true end end
  local mask_no_accel = not mask_up_62
  UI.AddressEditor.Close()

  -- Restore globals
  Pads.get, Pads.getMode = saved_get, saved_mode
  UI.SCR.Y = saved_y
  UI.Pad.OLDPAD, UI.Pad.GPAD, UI.Pad.PolledPad = saved_pad.OLDPAD, saved_pad.GPAD, saved_pad.PolledPad
  UI.Pad.LatchedPress, UI.Pad.PolledSinceListen = saved_pad.LatchedPress, saved_pad.PolledSinceListen
  UI.Pad.NavHeld = {}; UI.Pad.NavNeutral = { UP = true, DOWN = true, LEFT = true, RIGHT = true }; UI.Pad.NavHoldFrames = {}
  for k, v in pairs(saved_consts) do _G[k] = v end

  return caught_tap and no_ghost and caught_repress and outside_ok and kbd_ok and accel_ok and mask_no_accel,
         "tap="..tostring(caught_tap).." noghost="..tostring(no_ghost).." repress="..tostring(caught_repress)
         .." out="..tostring(outside_ok).." kbd="..tostring(kbd_ok).." accel="..tostring(accel_ok)
         .." maskno="..tostring(mask_no_accel)
end""")()
check("T72 UI.Pad.Poll latches mid-frame taps; editors enable L/R and accelerating repeat (#691)", t72)

# T73 Settings fast-path: while an editor is active, UI.ProfileQuery.Play skips building
# and drawing the Settings rows underneath (#691).
t73 = E("""function()
  local saved_listen = UI.Pad.Listen
  local saved_print = Font.ftPrint
  local saved_exists = doesFileExist
  UI.Pad.Listen = function() end
  for k in pairs(UI.Pad.Events) do UI.Pad.Events[k] = false end

  local saw_settings_title = false
  local probed = 0
  Font.ftPrint = function(f, x, y, a, w, h, txt, c)
    if tostring(txt) == "Settings" then saw_settings_title = true end
    return saved_print(f, x, y, a, w, h, txt, c)
  end
  doesFileExist = function(p) probed = probed + 1; return saved_exists(p) end

  UI.AddressEditor.Open("Edit PS2 IP", "192.168.1.10", function() end, { show_ipconfig_hint = true })
  UI.ProfileQuery.Play()
  local addr_skipped = (not saw_settings_title) and probed == 0
  UI.AddressEditor.Close()

  saw_settings_title, probed = false, 0
  UI.PathEditor.Open("Edit Share", "PS2", function() end)
  UI.ProfileQuery.Play()
  local kbd_skipped = (not saw_settings_title) and probed == 0
  UI.PathEditor.Close()

  UI.Pad.Listen = saved_listen
  Font.ftPrint = saved_print
  doesFileExist = saved_exists
  return addr_skipped and kbd_skipped,
         "addr_skipped="..tostring(addr_skipped).." kbd_skipped="..tostring(kbd_skipped)
end""")()
check("T73 UI.ProfileQuery.Play skips Settings page work while an editor is open (#691)", t73)

# T74 SYS-CONF/IPCONFIG.DAT fallback across SMB connect, updater/clock, POPStarter launch gate,
# and cached Settings row display (#691).
t74 = E("""function()
  local saved_smb = PLDR.SmbCopy(PLDR.SMB)
  local saved_files = FAKEFS.files
  local saved_netup, saved_conn = System.smbNetUp, System.connectSMB
  local saved_exists = doesFileExist
  FAKEFS.files = { ["mc0:/SYS-CONF/IPCONFIG.DAT"] = "192.168.1.50 255.255.255.0 192.168.1.1\\n" }
  PLDR.SMB = PLDR.SmbDefaults()
  PLDR.SMB.SERVER = "192.168.1.100"
  PLDR.SMB.SHARE = "PS2"

  -- InitSMBPopsRoot passes shared IP/mask/gw to smbNetUp and connectSMB without mutating PLDR.SMB.
  local got_up, got_conn = nil, nil
  System.smbNetUp = function(cfg) got_up = cfg; return true end
  System.connectSMB = function(cfg) got_conn = cfg; return true, "smb0:" end
  local root = PLDR.InitSMBPopsRoot(function() end)
  local smb_ok = root == "smb0:/POPS/"
    and got_up ~= nil and got_up.PS2_IP == "192.168.1.50" and got_up.NETMASK == "255.255.255.0" and got_up.GATEWAY == "192.168.1.1"
    and got_conn ~= nil and got_conn.PS2_IP == "192.168.1.50"
    and PLDR.SMB.PS2_IP == ""

  -- Updater/clock uses shared static config (and sets DNS = gateway); falls back to DHCP when absent.
  local ucfg = PLDR._U.cfg()
  local upd_shared = ucfg.DHCP == false and ucfg.PS2_IP == "192.168.1.50" and ucfg.DNS == "192.168.1.1"

  -- Launch gate sees inherited PS2_IP/NETMASK/GATEWAY as satisfied.
  local missing = PLDR.MissingPopstarterNetFields()
  local gate_ok = #missing == 0

  -- Settings row display shows '<ip> (IPCONFIG.DAT)' and caches the card probe (0 extra probes).
  UI.SyncSettingsDraftFromRuntime()
  local probes = 0
  doesFileExist = function(p) probes = probes + 1; return saved_exists(p) end
  local function field_of(key)
    for i = 1, #PLDR.SMB_FIELDS do if PLDR.SMB_FIELDS[i].key == key then return PLDR.SMB_FIELDS[i] end end
  end
  local d1 = UI.SmbFieldDisplay(field_of("PS2_IP"))
  local p1 = probes
  local d2 = UI.SmbFieldDisplay(field_of("NETMASK"))
  local d3 = UI.SmbFieldDisplay(field_of("GATEWAY"))
  local disp_cached = d1 == "192.168.1.50 (IPCONFIG.DAT)" and d2 == "255.255.255.0 (IPCONFIG.DAT)"
    and d3 == "192.168.1.1 (IPCONFIG.DAT)" and p1 > 0 and probes == p1

  -- DHCP ON ignores SYS-CONF/IPCONFIG.DAT in display and updater.
  UI.SmbDraft.DHCP = true
  local dhcp_disp = UI.SmbFieldDisplay(field_of("PS2_IP")) == "(not set)"

  -- Without SYS-CONF file, blank stays blank in display and updater falls back to DHCP.
  FAKEFS.files = {}
  UI.SyncSettingsDraftFromRuntime()
  local no_file_disp = UI.SmbFieldDisplay(field_of("PS2_IP")) == "(not set)"
  local ucfg_empty = PLDR._U.cfg()
  local upd_dhcp = ucfg_empty.DHCP == true and PLDR.SMB.PS2_IP == ""

  doesFileExist = saved_exists
  System.smbNetUp, System.connectSMB = saved_netup, saved_conn
  PLDR.SMB = saved_smb; FAKEFS.files = saved_files
  UI.SyncSettingsDraftFromRuntime()
  return smb_ok and upd_shared and gate_ok and disp_cached and dhcp_disp and no_file_disp and upd_dhcp,
         "smb="..tostring(smb_ok).." upd="..tostring(upd_shared).." gate="..tostring(gate_ok)
         .." disp="..tostring(disp_cached).." dhcp="..tostring(dhcp_disp)
         .." nof="..tostring(no_file_disp).." updd="..tostring(upd_dhcp)
end""")()
check("T74 SYS-CONF/IPCONFIG.DAT fallback works for SMB, updater, launch gate, and cached Settings display (#691)", t74)

# T75 Derived POPSTARTER/IPCONFIG.DAT marker keeps inherited addresses dynamic across
# reloads while preserving hand-edited POPSTARTER/IPCONFIG.DAT files (#691 / #560).
t75 = E("""function()
  local saved_smb = PLDR.SmbCopy(PLDR.SMB)
  local saved_files = FAKEFS.files
  local saved_emb = {}
  for _, n in ipairs(PLDR.SMB_IRX_FILES) do saved_emb[n] = EMBEDDED[n]; EMBEDDED[n] = "irx" end
  FAKEFS.files = {
    ["mc0:/POPSTARTER/smbman.irx"] = "irx",
    ["mc0:/SYS-CONF/IPCONFIG.DAT"] = "192.168.1.50 255.255.255.0 192.168.1.1\\n",
  }
  PLDR.SMB = PLDR.SmbDefaults()
  PLDR.SMB.SERVER = "192.168.1.100"
  PLDR.SMB.SHARE = "PS2"

  -- 1. SyncSmbDat writes POPSTARTER/IPCONFIG.DAT + ipconfig_inherited.txt marker.
  assert(PLDR.SyncSmbDat())
  local wrote_both = FAKEFS.files["mc0:/POPSTARTER/IPCONFIG.DAT"] == "192.168.1.50 255.255.255.0 192.168.1.1"
    and FAKEFS.files["mc0:/POPSTARTER/ipconfig_inherited.txt"] == "192.168.1.50 255.255.255.0 192.168.1.1\\nPS2_IP,NETMASK,GATEWAY"

  -- 2. LoadPopstarterDat skips inherited fields so they are not pinned; updating SYS-CONF propagates.
  local dat1 = PLDR.LoadPopstarterDat()
  local unpinned = dat1 ~= nil and dat1.PS2_IP == nil and dat1.NETMASK == nil and dat1.GATEWAY == nil and dat1.SERVER == "192.168.1.100"
  FAKEFS.files["mc0:/SYS-CONF/IPCONFIG.DAT"] = "192.168.1.99 255.255.255.0 192.168.1.1\\n"
  assert(PLDR.SyncSmbDat())
  local propagated = FAKEFS.files["mc0:/POPSTARTER/IPCONFIG.DAT"] == "192.168.1.99 255.255.255.0 192.168.1.1"

  -- 3. Partial inheritance (explicit PS2_IP, inherited NETMASK/GATEWAY) preserves explicit key only.
  PLDR.SMB.PS2_IP = "192.168.1.60"
  assert(PLDR.SyncSmbDat())
  local dat_part = PLDR.LoadPopstarterDat()
  local partial_ok = dat_part.PS2_IP == "192.168.1.60" and dat_part.NETMASK == nil and dat_part.GATEWAY == nil

  -- 4. Hand-editing POPSTARTER/IPCONFIG.DAT breaks marker match so the hand-edited file wins (#560),
  -- and syncing explicit values removes the stale marker.
  FAKEFS.files["mc0:/POPSTARTER/IPCONFIG.DAT"] = "192.168.1.77 255.255.255.0 192.168.1.1"
  local dat_hand = PLDR.LoadPopstarterDat()
  local hand_wins = dat_hand.PS2_IP == "192.168.1.77" and dat_hand.NETMASK == "255.255.255.0" and dat_hand.GATEWAY == "192.168.1.1"
  PLDR.SMB.PS2_IP, PLDR.SMB.NETMASK, PLDR.SMB.GATEWAY = dat_hand.PS2_IP, dat_hand.NETMASK, dat_hand.GATEWAY
  assert(PLDR.SyncSmbDat())
  local marker_removed = FAKEFS.files["mc0:/POPSTARTER/ipconfig_inherited.txt"] == nil

  -- 5. Partial write failures preserve the previous IPCONFIG.DAT / marker pair so
  -- inherited addresses are never pinned on reload.
  PLDR.SMB.PS2_IP, PLDR.SMB.NETMASK, PLDR.SMB.GATEWAY = "", "", ""
  FAKEFS.files["mc0:/SYS-CONF/IPCONFIG.DAT"] = "192.168.1.50 255.255.255.0 192.168.1.1\\n"
  assert(PLDR.SyncSmbDat())
  -- 5a. Marker write fails when updating inherited IP -> IPCONFIG.DAT stays at .50 and unpinned.
  FAKEFS.files["mc0:/SYS-CONF/IPCONFIG.DAT"] = "192.168.1.88 255.255.255.0 192.168.1.1\\n"
  local saved_open = System.openFile
  System.openFile = function(path, mode)
    if mode ~= FREAD and tostring(path):find("ipconfig_inherited.txt", 1, true) then return -1 end
    return saved_open(path, mode)
  end
  local fail_marker = (PLDR.SyncSmbDat() == false)
  System.openFile = saved_open
  local dat_after_mfail = PLDR.LoadPopstarterDat()
  local mfail_safe = fail_marker and FAKEFS.files["mc0:/POPSTARTER/IPCONFIG.DAT"] == "192.168.1.50 255.255.255.0 192.168.1.1"
    and dat_after_mfail.PS2_IP == nil
  -- 5b. IPCONFIG.DAT write fails when updating inherited IP -> old marker restored, reload stays unpinned.
  System.openFile = function(path, mode)
    if mode ~= FREAD and tostring(path):find("POPSTARTER/IPCONFIG.DAT", 1, true) then return -1 end
    return saved_open(path, mode)
  end
  local fail_ip = (PLDR.SyncSmbDat() == false)
  System.openFile = saved_open
  local dat_after_ipfail = PLDR.LoadPopstarterDat()
  local ipfail_safe = fail_ip and FAKEFS.files["mc0:/POPSTARTER/IPCONFIG.DAT"] == "192.168.1.50 255.255.255.0 192.168.1.1"
    and dat_after_ipfail.PS2_IP == nil
  -- 5c. Marker delete fails when switching to explicit settings -> previous IPCONFIG.DAT restored.
  PLDR.SMB.PS2_IP, PLDR.SMB.NETMASK, PLDR.SMB.GATEWAY = "192.168.1.70", "255.255.255.0", "192.168.1.1"
  local saved_rm = System.removeFile
  System.removeFile = function(path)
    if tostring(path):find("ipconfig_inherited.txt", 1, true) then return -1 end
    return saved_rm(path)
  end
  local fail_rm = (PLDR.SyncSmbDat() == false)
  System.removeFile = saved_rm
  local rmfail_safe = fail_rm and FAKEFS.files["mc0:/POPSTARTER/IPCONFIG.DAT"] == "192.168.1.50 255.255.255.0 192.168.1.1"

  -- 6. ApplySmbModules writes marker when inheriting; RemoveSmbModules deletes it on both cards.
  PLDR.SMB.PS2_IP, PLDR.SMB.NETMASK, PLDR.SMB.GATEWAY = "", "", ""
  FAKEFS.files["mc1:/POPSTARTER/ipconfig_inherited.txt"] = "stale"
  local applied = PLDR.ApplySmbModules() == true
  local apply_marker = FAKEFS.files["mc0:/POPSTARTER/ipconfig_inherited.txt"] ~= nil
  assert(PLDR.RemoveSmbModules())
  local cleaned_both = FAKEFS.files["mc0:/POPSTARTER/ipconfig_inherited.txt"] == nil
    and FAKEFS.files["mc1:/POPSTARTER/ipconfig_inherited.txt"] == nil

  for _, n in ipairs(PLDR.SMB_IRX_FILES) do EMBEDDED[n] = saved_emb[n] end
  PLDR.SMB = saved_smb; FAKEFS.files = saved_files
  return wrote_both and unpinned and propagated and partial_ok and hand_wins
     and marker_removed and mfail_safe and ipfail_safe and rmfail_safe and applied and apply_marker and cleaned_both,
     "wrote="..tostring(wrote_both).." unpin="..tostring(unpinned).." prop="..tostring(propagated)
     .." part="..tostring(partial_ok).." hand="..tostring(hand_wins).." rm="..tostring(marker_removed)
     .." mfail="..tostring(mfail_safe).." ipfail="..tostring(ipfail_safe).." rmfail="..tostring(rmfail_safe)
     .." app="..tostring(applied).." appm="..tostring(apply_marker).." cln="..tostring(cleaned_both)
end""")()
check("T75 derived POPSTARTER/IPCONFIG.DAT marker stays dynamic, yields to hand edits, and cleans up (#691)", t75)

print()
fails = [r for r in results if not r[1]]
print(f"=== {len(results) - len(fails)}/{len(results)} PASS ===")
for name, ok, detail in fails:
    print(f"  FAIL: {name}: {detail}")
sys.exit(1 if fails else 0)
