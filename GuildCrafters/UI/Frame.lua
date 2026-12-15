local _, ns = ...

-- Hovedvinduet: Blizzard-stil, én ramme med faner nederst. Fanerne registrerer sig selv via AddTab.
local UI = {}
ns.UI = UI

local WIDTH, HEIGHT = 740, 480
local TAB_WIDTH = 105          -- mindste bredde; bredere hvis en fanetekst ikke kan være der
local TAB_TEXT_MARGIN = 8      -- luft mellem tekst og fanens kanter
UI.CONTENT_HEIGHT = HEIGHT - 40     -- fanernes indholdsområde (se SelectTab)
UI.CONTENT_WIDTH = WIDTH - 24
local tabs = {}         -- { label, build = fn(content), refresh = fn(content), content }
local frame
local currentTab
local FitTabs
local status
local STATUS_WIDTH = 250       -- plads til statuslinjen til højre i fodlinjen (se CreateStatus)

------------------------------------------------------------------------
-- Fælles hjælpere til fanerne
------------------------------------------------------------------------

local ICON = "Interface\\Icons\\"

local PROF_ICONS = {
    ["Alchemy"]        = ICON .. "Trade_Alchemy",
    ["Blacksmithing"]  = ICON .. "Trade_BlackSmithing",
    ["Enchanting"]     = ICON .. "Trade_Engraving",
    ["Engineering"]    = ICON .. "Trade_Engineering",
    ["Herbalism"]      = ICON .. "Trade_Herbalism",
    ["Jewelcrafting"]  = ICON .. "INV_Misc_Gem_01",
    ["Leatherworking"] = ICON .. "Trade_LeatherWorking",
    ["Mining"]         = ICON .. "Trade_Mining",
    ["Skinning"]       = ICON .. "INV_Misc_Pelt_Wolf_01",
    ["Tailoring"]      = ICON .. "Trade_Tailoring",
    ["Cooking"]        = ICON .. "INV_Misc_Food_15",
    ["First Aid"]      = ICON .. "Spell_Holy_SealOfSacrifice",
    ["Fishing"]        = ICON .. "Trade_Fishing",
}

UI.SECONDARY_PROFS = { ["Cooking"] = true, ["First Aid"] = true, ["Fishing"] = true }

function UI.ProfIcon(name)
    return PROF_ICONS[name] or (ICON .. "INV_Misc_QuestionMark")
end

local ROLE_ICONS = {
    TANK   = ICON .. "Ability_Defend",
    HEALER = ICON .. "Spell_Holy_FlashHeal",
    DPS    = ICON .. "Ability_DualWield",
}

UI.ROLE_NAMES = { TANK = "Tank", HEALER = "Healer", DPS = "DPS" }

function UI.RoleIcon(role)
    return ROLE_ICONS[role]
end

function UI.ClassColor(class)
    local c = class and RAID_CLASS_COLORS[class]
    if not c then return 1, 1, 1 end
    return c.r, c.g, c.b
end

function UI.ColorText(text, r, g, b)
    return string.format("|cff%02x%02x%02x%s|r", r * 255, g * 255, b * 255, text)
end

-- Itemnavn i kvalitetsfarve, så items ser ens ud i alle faner (og som i resten af spillet).
function UI.ItemTitle(id, name)
    local details = ns.Compat.ItemDetails(id)
    return (details and ns.Compat.QualityColor(details.quality) or "|cffffffff") .. name .. "|r"
end

-- "3 hours ago" ud fra et time()-tidsstempel.
function UI.Ago(timestamp)
    if not timestamp then return "never" end
    local s = time() - timestamp
    if s < 120 then return "just now" end
    if s < 7200 then return string.format("%d min ago", math.floor(s / 60)) end
    if s < 172800 then return string.format("%d hours ago", math.floor(s / 3600)) end
    return string.format("%d days ago", math.floor(s / 86400))
end

------------------------------------------------------------------------
-- Udseende (fra v0.19, valgt af brugeren ud fra mockups): "/gc skin modern" giver et fladt, mørkt
-- vindue; standard er Blizzards egne rammer, faner og knapper. Det moderne udseende tegnes kun med
-- ensfarvede teksturer og skrifttyper, der findes på alle klienter, så det ikke afhænger af, hvilke
-- teksturer en klient har. Valget læses, når vinduet bygges; et skift kræver /reload.
------------------------------------------------------------------------

local SKIN = {
    bg        = { 0.075, 0.082, 0.098, 0.96 },
    bar       = { 0.13, 0.14, 0.17, 1 },
    border    = { 0.29, 0.30, 0.34, 1 },
    button    = { 0.17, 0.18, 0.22, 1 },
    hover     = { 1, 1, 1, 0.08 },
    accent    = { 1, 0.82, 0, 1 },
}

-- Når vinduet er bygget, gælder det udseende, det blev bygget med, indtil næste /reload; ellers
-- ville et skift midt i en session blande de to (fx Blizzards fane-funktioner på flade faner).
local builtModern

local function WantModern()
    return ns.db ~= nil and ns.db.settings.skin == "modern"
end

function UI.Modern()
    if builtModern ~= nil then return builtModern end
    return WantModern()
end

local function Fill(parent, layer, color)
    local tex = parent:CreateTexture(nil, layer)
    tex:SetColorTexture(color[1], color[2], color[3], color[4])
    return tex
end

-- 1 px kant hele vejen rundt om en frame.
local function Border(f, color)
    local function Edge(p1, p2, width, height)
        local tex = Fill(f, "BORDER", color)
        tex:SetPoint(p1)
        tex:SetPoint(p2)
        if width then tex:SetWidth(width) else tex:SetHeight(height) end
    end
    Edge("TOPLEFT", "TOPRIGHT", nil, 1)
    Edge("BOTTOMLEFT", "BOTTOMRIGHT", nil, 1)
    Edge("TOPLEFT", "BOTTOMLEFT", 1)
    Edge("TOPRIGHT", "BOTTOMRIGHT", 1)
end

-- Markeringen under musen på en række eller overskrift.
function UI.RowHighlight(button)
    if UI.Modern() then
        Fill(button, "HIGHLIGHT", SKIN.hover):SetAllPoints()
    else
        button:SetHighlightTexture("Interface\\QuestFrame\\UI-QuestTitleHighlight", "ADD")
    end
end

-- En almindelig knap med tekst: Blizzards røde knap, eller en flad mørk knap i det moderne udseende.
function UI.CreateButton(parent)
    if not UI.Modern() then
        return CreateFrame("Button", nil, parent, "UIPanelButtonTemplate")
    end
    local button = CreateFrame("Button", nil, parent)
    Fill(button, "BACKGROUND", SKIN.button):SetAllPoints()
    Border(button, SKIN.border)
    Fill(button, "HIGHLIGHT", SKIN.hover):SetAllPoints()
    -- Skrifttyperne skal sættes før teksten: en knap uden skrifttype kan ikke få tekst.
    button:SetNormalFontObject("GameFontNormalSmall")
    button:SetHighlightFontObject("GameFontHighlightSmall")
    button:SetDisabledFontObject("GameFontDisableSmall")
    return button
end

------------------------------------------------------------------------
-- Vindue og faner
------------------------------------------------------------------------

function UI:AddTab(label, build, refresh)
    table.insert(tabs, { label = label, build = build, refresh = refresh })
end

local function SavePosition()
    local point, _, relPoint, x, y = frame:GetPoint()
    ns.db.settings.window = { point = point, relPoint = relPoint, x = x, y = y }
end

local function RestorePosition()
    local pos = ns.db.settings.window
    frame:ClearAllPoints()
    if pos then
        frame:SetPoint(pos.point, UIParent, pos.relPoint, pos.x, pos.y)
    else
        frame:SetPoint("CENTER")
    end
end

------------------------------------------------------------------------
-- Vinduets størrelse (fra v0.17, valgt af brugeren ud fra mockups): /gc scale 1.2 eller Ctrl+musehjul
-- over vinduet, i trin på 10 %. Gælder også trackeren (UI/Tracker.lua).
------------------------------------------------------------------------

local SCALE_MIN, SCALE_MAX, SCALE_STEP = 0.8, 1.5, 0.1
local scaled = {}           -- vinduer, der følger størrelsen: { frame, onMoved }

function UI.Scale()
    return ns.db and ns.db.settings.scale or 1
end

-- Skalerer et vindue uden at flytte det: positionen er i vinduets egen skala, så den regnes om.
local function ApplyScale(f, scale)
    local old = f:GetScale()
    if not old or old <= 0 then old = 1 end
    local point, rel, relPoint, x, y = f:GetPoint()
    f:SetScale(scale)
    if point and x and y then
        f:ClearAllPoints()
        f:SetPoint(point, rel, relPoint, x * old / scale, y * old / scale)
    end
end

function UI.SetScale(scale)
    scale = math.floor(math.max(SCALE_MIN, math.min(SCALE_MAX, scale)) * 10 + 0.5) / 10
    ns.db.settings.scale = scale
    for _, s in ipairs(scaled) do
        ApplyScale(s.frame, scale)
        if s.onMoved then s.onMoved() end
    end
    return scale
end

-- Et vindue følger /gc scale; onMoved gemmer positionen, efter at den er regnet om.
function UI.FollowScale(f, onMoved)
    f:SetScale(UI.Scale())
    table.insert(scaled, { frame = f, onMoved = onMoved })
end

-- Ctrl+musehjul ændrer størrelsen; uden Ctrl gør hjulet det, det plejer (listerne scroller). Listerne
-- fanger selv hjulet, så deres egen handler pakkes ind (UI.CtrlWheel kaldes, hvor de oprettes).
function UI.CtrlWheel(f)
    local original = f:GetScript("OnMouseWheel")
    f:EnableMouseWheel(true)
    f:SetScript("OnMouseWheel", function(self, delta)
        if IsControlKeyDown() then
            UI.SetScale(UI.Scale() + (delta > 0 and SCALE_STEP or -SCALE_STEP))
        elseif original then
            original(self, delta)
        end
    end)
end

ns:RegisterCommand("scale", function(arg)
    arg = (arg or ""):gsub("%%", "")
    local n = tonumber(arg)
    if arg ~= "" and not n then
        ns:Print("Use /gc scale 1.2 (from 0.8 to 1.5), or /gc scale to go back to normal.")
        return
    end
    if n and n > 3 then n = n / 100 end     -- "/gc scale 120" betyder 120 %
    local scale = UI.SetScale(n or 1)
    ns:Print(string.format("Window scale: %d %%", math.floor(scale * 100 + 0.5)))
end, "/gc scale [0.8-1.5] - window size (Ctrl + mouse wheel over the window works too)")

ns:RegisterCommand("skin", function(arg)
    arg = (arg or ""):lower():match("^%s*(%S*)")
    if arg ~= "modern" and arg ~= "classic" then
        ns:Print(string.format("Look: %s. Use /gc skin modern or /gc skin classic.",
            WantModern() and "modern" or "classic"))
        return
    end
    ns.db.settings.skin = arg == "modern" and "modern" or nil
    if builtModern == nil then
        ns:Print("Look: " .. arg .. ". Open the window with /gc.")
    elseif builtModern == (arg == "modern") then
        ns:Print("Look: " .. arg .. ".")
    else
        ns:Print("Look: " .. arg .. ". Type /reload to see it.")
    end
end, "/gc skin modern|classic - flat dark window, or the standard Blizzard look")

function UI:SelectTab(index)
    currentTab = index
    ns.db.settings.lastTab = index
    if UI.Modern() then
        for i = 1, #tabs do
            local button = _G["GuildCraftersFrameTab" .. i]
            button.selected:SetShown(i == index)
            button:SetNormalFontObject(i == index and "GameFontHighlightSmall" or "GameFontDisableSmall")
        end
    else
        PanelTemplates_SetTab(frame, index)
    end
    FitTabs()   -- valgt/ikke-valgt fane kan ændre tekstens bredde
    UI.UpdateStatus()
    for i, tab in ipairs(tabs) do
        if i == index then
            if not tab.content then
                tab.content = CreateFrame("Frame", nil, frame)
                tab.content:SetPoint("TOPLEFT", 12, -30)
                tab.content:SetPoint("BOTTOMRIGHT", -12, 10)
                tab.build(tab.content)
            end
            tab.content:Show()
            if tab.refresh then tab.refresh(tab.content) end
        elseif tab.content then
            tab.content:Hide()
        end
    end
end

-- Samme bredde på alle faner, bred nok til den længste tekst. PanelTemplates_TabResize giver teksten
-- fanens bredde minus 2x venstre kant-tekstur; i spillet blev "Crafting" til "Craft..." ved 105 px.
-- Kaldes igen, hver gang en fane vises: templaten ændrer selv bredden ved OnShow, og tekstens
-- bredde kan først måles sikkert, når vinduet er synligt.
FitTabs = function()
    local buttons = {}
    for i = 1, #tabs do buttons[i] = _G["GuildCraftersFrameTab" .. i] end
    if #buttons == 0 or UI.Modern() or not PanelTemplates_TabResize then return end
    local width = TAB_WIDTH
    for _, button in ipairs(buttons) do
        local text = button:GetFontString()
        local name = button:GetName()
        local left = button.Left or (name and _G[name .. "Left"])
        if text then
            text:SetWidth(0)
            local sides = left and left:GetWidth() * 2 or 40
            width = math.max(width, math.ceil(text:GetStringWidth() + sides) + TAB_TEXT_MARGIN)
        end
    end
    for _, button in ipairs(buttons) do
        PanelTemplates_TabResize(button, 0, width)
        -- Sidste sikring: bliver teksten alligevel afkortet, får den den bredde, den skal bruge.
        local text = button:GetFontString()
        if text and text.IsTruncated and text:IsTruncated() then text:SetWidth(0) end
    end
end

-- Statuslinje (valgt af brugeren ud fra mockups, v0.15): til højre i fodlinjen på alle faner står én
-- kort tekst, "Synced 2 min ago · 7 with addon", som kun skifter, når der sker noget ("Syncing...",
-- "Sync paused (in combat)", ...). Resten står i tooltippen. Teksterne kommer fra Sync.lua.
function UI.UpdateStatus()
    if status and frame:IsShown() then status.text:SetText(ns.Sync:StatusText()) end
end

local function CreateStatus()
    status = CreateFrame("Button", nil, frame)
    status:SetSize(STATUS_WIDTH, 14)
    status:SetPoint("BOTTOMRIGHT", frame, "BOTTOMRIGHT", -20, 11)
    status:SetFrameLevel(frame:GetFrameLevel() + 10)    -- over fanernes indhold, så musen rammer den
    status.text = status:CreateFontString(nil, "ARTWORK", "GameFontDisableSmall")
    status.text:SetAllPoints()
    status.text:SetJustifyH("RIGHT")
    status:SetScript("OnEnter", function(self)
        GameTooltip:SetOwner(self, "ANCHOR_TOPRIGHT")
        for _, line in ipairs(ns.Sync:StatusLines()) do
            GameTooltip:AddLine(line, 1, 1, 1)
        end
        GameTooltip:Show()
    end)
    status:SetScript("OnLeave", function() GameTooltip:Hide() end)
    -- "2 min ago" skal følge med tiden, også når intet andet opdaterer vinduet.
    C_Timer.NewTicker(15, UI.UpdateStatus)
end

-- Det moderne vindue: mørk flade, tynd kant, titelbjælke og Blizzards luk-knap.
local function CreateModernFrame()
    local f = CreateFrame("Frame", "GuildCraftersFrame", UIParent)
    Fill(f, "BACKGROUND", SKIN.bg):SetAllPoints()
    Border(f, SKIN.border)
    local bar = Fill(f, "BORDER", SKIN.bar)
    bar:SetPoint("TOPLEFT", 1, -1)
    bar:SetPoint("TOPRIGHT", -1, -1)
    bar:SetHeight(23)
    local line = Fill(f, "ARTWORK", SKIN.border)
    line:SetPoint("TOPLEFT", bar, "BOTTOMLEFT")
    line:SetPoint("TOPRIGHT", bar, "BOTTOMRIGHT")
    line:SetHeight(1)
    f.TitleText = f:CreateFontString(nil, "OVERLAY", "GameFontNormal")
    f.TitleText:SetPoint("TOP", 0, -6)
    local close = CreateFrame("Button", nil, f, "UIPanelCloseButton")
    close:SetPoint("TOPRIGHT", 3, 3)
    return f
end

-- En flad fane under vinduet; den valgte får en guldstreg og hvid tekst (se SelectTab).
local function CreateModernTab(i)
    local button = CreateFrame("Button", "GuildCraftersFrameTab" .. i, frame)
    button:SetSize(TAB_WIDTH + 15, 24)
    Fill(button, "BACKGROUND", SKIN.bar):SetAllPoints()
    Border(button, SKIN.border)
    Fill(button, "HIGHLIGHT", SKIN.hover):SetAllPoints()
    button.selected = Fill(button, "ARTWORK", SKIN.accent)
    button.selected:SetPoint("BOTTOMLEFT", 1, 1)
    button.selected:SetPoint("BOTTOMRIGHT", -1, 1)
    button.selected:SetHeight(2)
    button.selected:Hide()
    button:SetNormalFontObject("GameFontDisableSmall")
    button:SetHighlightFontObject("GameFontHighlightSmall")
    return button
end

local function CreateMainFrame()
    builtModern = WantModern()
    local modern = builtModern
    if modern then
        frame = CreateModernFrame()
    else
        local template = ns.Compat.HasTemplate("BasicFrameTemplateWithInset")
            and "BasicFrameTemplateWithInset" or "BasicFrameTemplate"
        frame = CreateFrame("Frame", "GuildCraftersFrame", UIParent, template)
    end
    frame:SetSize(WIDTH, HEIGHT)
    frame:SetFrameStrata("HIGH")
    frame:SetClampedToScreen(true)
    frame:SetMovable(true)
    frame:EnableMouse(true)
    frame:RegisterForDrag("LeftButton")
    frame:SetScript("OnDragStart", frame.StartMoving)
    frame:SetScript("OnDragStop", function(self)
        self:StopMovingOrSizing()
        SavePosition()
    end)
    UI.FollowScale(frame, SavePosition)
    UI.CtrlWheel(frame)
    RestorePosition()

    local title = frame.TitleText
    if not title then
        title = frame:CreateFontString(nil, "OVERLAY", "GameFontHighlight")
        title:SetPoint("TOP", 0, -5)
    end
    title:SetText(ns.IS_TEST and "GuildCrafters |cffff8000[TEST]|r" or "GuildCrafters")

    -- ESC lukker vinduet.
    table.insert(UISpecialFrames, "GuildCraftersFrame")

    -- Den nye fane-stil (PanelTabButtonTemplate) har små mellemrum mellem fanerne; den gamle
    -- (CharacterFrameTabButtonTemplate) har gennemsigtige kanter og skal overlappe.
    local tabTemplate, spacing = ns.Compat.TabTemplate()
    if modern then spacing = 3 end
    for i, tab in ipairs(tabs) do
        local button = modern and CreateModernTab(i)
            or CreateFrame("Button", "GuildCraftersFrameTab" .. i, frame, tabTemplate)
        button:SetID(i)
        button:SetText(tab.label)
        if i == 1 then
            button:SetPoint("TOPLEFT", frame, "BOTTOMLEFT", 10, modern and -2 or 2)
        else
            button:SetPoint("LEFT", _G["GuildCraftersFrameTab" .. (i - 1)], "RIGHT", spacing, 0)
        end
        button:SetScript("OnClick", function(self)
            PlaySound(SOUNDKIT and SOUNDKIT.IG_CHARACTER_INFO_TAB or 841)
            UI:SelectTab(self:GetID())
        end)
        button:HookScript("OnShow", FitTabs)
    end
    if not modern then PanelTemplates_SetNumTabs(frame, #tabs) end
    FitTabs()
    CreateStatus()

    frame:Hide()
    UI:SelectTab(math.min(ns.db.settings.lastTab or 1, #tabs))
end

function UI:Toggle()
    if not frame then CreateMainFrame() end
    if frame:IsShown() then
        frame:Hide()
    else
        frame:Show()
        UI:SelectTab(currentTab)
    end
end

-- Åbner vinduet på fanen med det navn og returnerer fanens indholdsframe (bruges af /gc debug tour).
function UI:ShowTab(label)
    if not frame then CreateMainFrame() end
    frame:Show()
    for i, tab in ipairs(tabs) do
        if tab.label == label then
            UI:SelectTab(i)
            return tab.content
        end
    end
end

function UI:CurrentTab() return currentTab end

-- Hører en frame (fx ejeren af en tooltip) til addonens vindue?
function UI.Owns(owner)
    if not frame then return false end
    for _ = 1, 20 do
        if type(owner) ~= "table" then return false end
        if owner == frame then return true end
        owner = owner.GetParent and owner:GetParent()
    end
    return false
end

-- Opdatér den synlige fane, når data ændrer sig. Samler bursts af events til én opdatering.
-- I kamp venter opdateringen, til kampen er slut: en opdatering af Crafting-fanen var det eneste i
-- belastningstesten (600 medlemmer, 200 med addonen), der nåede over 200 ms. Det, man selv klikker
-- på, opdaterer stadig med det samme.
local refreshPending = false
local refreshAfterCombat = false
function UI:RequestRefresh()
    if not frame or not frame:IsShown() or refreshPending then return end
    if ns.Compat.InCombat() then
        refreshAfterCombat = true
        return
    end
    refreshPending = true
    C_Timer.After(0.3, function()
        refreshPending = false
        local tab = tabs[currentTab]
        if frame:IsShown() and tab and tab.refresh and tab.content then
            tab.refresh(tab.content)
        end
        UI.UpdateStatus()
    end)
end

ns:On("ROSTER_CHANGED", function() UI:RequestRefresh() end)
ns:On("INDEX_CHANGED", function() UI:RequestRefresh() end)
ns:On("ITEM_NAMES", function() UI:RequestRefresh() end)
ns:On("CRAFTLIST_CHANGED", function() UI:RequestRefresh() end)
local function RefreshAfterCombat()
    if refreshAfterCombat and not ns.Compat.InCombat() then
        refreshAfterCombat = false
        UI:RequestRefresh()
    end
end
-- SYNC_STATUS kommer også, når pausen slutter, uden at kamp-eventet er set (Comm tjekker selv).
ns:On("SYNC_STATUS", function()
    UI.UpdateStatus()
    RefreshAfterCombat()
end)
ns:RegisterEvent("PLAYER_REGEN_ENABLED", RefreshAfterCombat)

-- Fodlinje nederst i en fane (antal, "Not in a guild" osv.). Den højre del af linjen tilhører
-- statuslinjen (CreateStatus), så teksten her må ikke brede sig derind.
function UI.CreateFooter(content)
    local footer = content:CreateFontString(nil, "ARTWORK", "GameFontDisableSmall")
    footer:SetPoint("BOTTOMLEFT", 8, 2)
    footer:SetPoint("BOTTOMRIGHT", -(STATUS_WIDTH + 16), 2)
    footer:SetJustifyH("LEFT")
    if footer.SetWordWrap then footer:SetWordWrap(false) end
    return footer
end

UI.FOOTER_HEIGHT = 16
