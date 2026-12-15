"""
Simulerer flere WoW-klienter med GuildCrafters i samme guild, uden spillet.

Kører den rigtige addon-kode (inkl. AceComm/ChatThrottleLib) i hver sin Lua 5.1-runtime
mod en falsk WoW-API (wowmock.lua) og et fælles falsk netværk med forsinkelse.

    pip install lupa
    python tools/sim/sim.py            # kør alle scenarier
    python tools/sim/sim.py -v         # vis også chat-output fra klienterne
"""
import atexit
import io
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

from lupa import lua51

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADDON = os.path.join(ROOT, "GuildCrafters")
MOCK = os.path.join(os.path.dirname(__file__), "wowmock.lua")
VERBOSE = "-v" in sys.argv

REALM = "Spineshatter"
GUILD = "Testguild"
NOT_FOUND = "No player named '%s' is currently playing."

# id: (navn, classID, subclassID, quality, required level, tooltip-tekst adskilt med ;)
ITEMS = {
    13510: ("Flask of the Titans", 0, 3, 1, 50, "Use: Increases the player's maximum health by 400"),
    13446: ("Major Healing Potion", 0, 1, 1, 45, "Use: Restores 1050 to 1750 health"),
    2996: ("Bolt of Linen Cloth", 7, 5, 1, 0, ""),
    2568: ("Brown Linen Vest", 4, 1, 1, 10, "Chest;Cloth;+1 Stamina"),
    10620: ("Thorium Ore", 7, 7, 1, 0, ""),
    13468: ("Black Lotus", 7, 9, 1, 0, ""),
    8925: ("Crystal Vial", 7, 11, 1, 0, ""),
    2589: ("Linen Cloth", 7, 5, 1, 0, ""),
    23445: ("Fel Iron Bar", 7, 7, 1, 0, ""),
    14047: ("Runecloth", 7, 5, 1, 0, ""),
    6948: ("Hearthstone", 15, 0, 1, 0, ""),
}
SPELLS = {7418: "Enchant Bracer - Minor Health", 13646: "Enchant Bracer - Lesser Deflection"}
SPELL_TEXT = {7418: "Permanently enchant bracers to increase health by 5.",
              13646: "Permanently enchant bracers to increase defense by 1."}


_sources = {}


def addon_source(ref=None):
    """Mappen med addon-kilden: arbejdskopien, eller en udgivet version hentet med git (fx "v0.14.0"),
    så en ældre klient kan køre i samme guild som den nye."""
    if not ref:
        return ADDON
    if ref not in _sources:
        def git(*args):
            return subprocess.run(["git", "-C", ROOT, *args], capture_output=True)
        if git("rev-parse", "-q", "--verify", ref + "^{commit}").returncode != 0:
            git("fetch", "--depth", "1", "origin", "tag", ref)      # CI henter ikke altid tags
        archive = git("archive", "--format=tar", ref, "GuildCrafters")
        if archive.returncode != 0:
            raise RuntimeError(f"Kan ikke hente {ref} med git: {archive.stderr.decode(errors='replace')}")
        tmp = tempfile.mkdtemp(prefix="gcsim-")
        atexit.register(shutil.rmtree, tmp, True)
        tar = tarfile.open(fileobj=io.BytesIO(archive.stdout))
        try:
            tar.extractall(tmp, filter="data")
        except TypeError:           # ældre Python uden filter-argumentet
            tar.extractall(tmp)
        _sources[ref] = os.path.join(tmp, "GuildCrafters")
    return _sources[ref]


OLD = "v0.14.0"     # den udgivne version, som vennerne kører, mens 0.15 testes


def toc_files(addon="GuildCrafters", root=ADDON):
    files = []
    for line in open(os.path.join(root, addon + ".toc"), encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        path = line.replace("\\", "/")
        if path.endswith(".xml"):
            base = os.path.dirname(path)
            xml = open(os.path.join(root, path), encoding="utf-8").read()
            for f in re.findall(r'<(?:Script|Include) file="([^"]+)"', xml):
                files.append(os.path.join(base, f.replace("\\", "/")))
        else:
            files.append(path)
    return files


def toc_version(base=ADDON):
    for line in open(os.path.join(base, "GuildCrafters.toc"), encoding="utf-8"):
        if line.startswith("## Version:"):
            return line.split(":", 1)[1].strip()


class World:
    def __init__(self):
        self.now = 0.0
        self.epoch = 0       # sekunder lagt til time(): et spring i kalenderen, mens alle er logget af
        self.clients = []
        self.queue = []      # (deliver_at, client, prefix, text, channel, sender)
        self.sent = []       # log af alle beskeder: (tid, afsender, type-hint, bytes)
        self.ghosts = []     # guild-medlemmer uden addon: (navn, level, class, online)
        self.loss = 0.0      # andel af guild-beskeder, serveren taber for alle (tilfældigt)
        self.chat_log = []   # chatlinjer: (tid, afsender, "GUILD"/"WHISPER", modtager, tekst)
        self.rng = random.Random(7)

    def roster(self):
        members = {}
        for c in self.clients:
            if c.guild:
                members[c.key] = c
        return members

    def send(self, sender, prefix, text, channel, target):
        self.sent.append((self.now, sender.name, channel, len(text)))
        if channel == "GUILD" and getattr(sender, "guild_muted", False):
            return      # serveren svarer "Success", men leverer ikke (set i spillet 2026-10-12)
        if channel == "GUILD" and getattr(sender, "drop_guild", 0) > 0:
            sender.drop_guild -= 1
            return      # enkelte tabte beskeder (serverens throttling)
        if channel == "GUILD" and self.loss and self.rng.random() < self.loss:
            return
        if channel == "GUILD":
            receivers = [c for c in self.clients if c.online and c.guild == sender.guild]
        elif channel == "WHISPER":
            receivers = [c for c in self.clients if c.online and c.whisper_to(target)]
            if not receivers:
                # Som i spillet: en whisper til en, der ikke er online, giver afsenderen en systembesked.
                self.queue.append((self.now + 0.1, sender, None, NOT_FOUND % target, "SYSTEM", None))
        else:
            receivers = []
        for r in receivers:
            self.queue.append((self.now + 0.1, r, prefix, text, channel, sender.wire))

    def chat(self, sender_key, guild, text, chat_type, target=None):
        """En chatlinje fra en spiller (med eller uden addon) til guild-chatten eller som whisper."""
        self.chat_log.append((self.now, sender_key.split("-")[0], chat_type, target, text))
        if chat_type == "GUILD":
            receivers = [c for c in self.clients if c.online and c.guild == guild]
            event = "CHAT_MSG_GUILD"
        elif chat_type == "WHISPER":
            receivers = [c for c in self.clients if c.online and c.whisper_to(target)]
            event = "CHAT_MSG_WHISPER"
        else:
            receivers = []
        for r in receivers:
            self.queue.append((self.now + 0.1, r, None, text, event, sender_key))

    def step(self, seconds, dt=0.1):
        end = self.now + seconds
        while self.now < end:
            self.now = round(self.now + dt, 3)
            due = [m for m in self.queue if m[0] <= self.now]
            self.queue = [m for m in self.queue if m[0] > self.now]
            for _, client, prefix, text, channel, sender in due:
                if client.online and channel == "SYSTEM":   # systembesked (se send)
                    client.L.globals().sim_systemMessage(text)
                elif client.online and prefix is None:      # chatlinje (se chat)
                    client.L.globals().sim_fire(channel, text, sender)
                elif client.online:
                    client.L.globals().sim_deliver(prefix, text, channel, sender)
            for c in self.clients:
                if c.online:
                    c.L.globals().sim_tick()

    def push_roster(self):
        for c in self.clients:
            if c.online:
                c.set_roster()


class Client:
    def __init__(self, world, name, cls, level, guild=GUILD, profs=None, talents=(0, 0, 0),
                 bags=None, saved=None, flavor="classic", spec_role=None, addon="GuildCrafters",
                 also_loaded=(), source=None, locale="enUS", surname=None):
        self.world = world
        self.source = source            # None = arbejdskopien, ellers et git-tag som "v0.14.0"
        self.base = addon_source(source)
        # Hvad guild-rosteren viser: "full", "empty" (ikke indlæst endnu), "online" (kun online-rækker,
        # men det samlede antal er rigtigt) eller "online_total" (også antallet tæller kun online).
        self.roster_mode = "full"
        self.roster_skip = set()        # navne, klientens kopi af rosteren (endnu) ikke har med
        self.flavor = flavor            # "classic" (TBC Anniversary) eller "mainline" (retail / WoW Forever)
        self.addon = addon              # mappenavnet: "GuildCrafters" eller testudgaven "GuildCraftersTest"
        self.name = name
        # WoW Forever: efternavn og tom realm. Andre ser os som "Navn Efternavn" (afsender, roster, whisper).
        self.surname = surname
        self.realm = "" if surname else REALM
        self.chat = f"{name} {surname}" if surname else name     # navnet, man whisper til
        self.key = f"{self.chat}-{self.realm}"
        self.wire = self.chat if surname else self.key           # afsendernavn i beskeder og roster
        self.guild = guild
        self.online = False
        self.prints = []
        L = lua51.LuaRuntime(unpack_returned_tuples=True)
        self.L = L
        g = L.globals()
        g.sim_py_now = lambda: world.now
        g.sim_py_epoch = lambda: world.epoch
        g.sim_locale = locale
        g.sim_py_send = lambda p, t, ch, tg: world.send(self, p, t, ch, tg)
        g.sim_py_chat = lambda t, ch, tg: world.chat(self.wire, self.guild, t, ch, tg)
        g.sim_py_print = self._print
        g.sim_version = toc_version(self.base)
        g.sim_flavor = flavor
        g.sim_addon = addon
        g.sim_loaded = L.table_from({name: True for name in also_loaded})
        L.execute(open(MOCK, encoding="utf-8").read())

        me = L.table_from({
            "name": name, "realm": self.realm, "class": cls, "level": level,
            "talents": L.table_from(list(talents)),
        })
        if surname:
            me.surname = surname
        if guild:
            me.guild = guild
        if spec_role:
            me.specRole = spec_role
        prof_list = []
        for p in profs or []:
            prof_list.append(L.table_from({
                "name": p["name"], "rank": p["rank"], "max": p["max"],
                "recipes": L.table_from(p["recipes"]),
                "reagents": L.table_from({k: L.table_from(v) for k, v in p.get("reagents", {}).items()}),
                "ranks": L.table_from(p.get("ranks", {})),
            }))
        me.profs = L.table_from(prof_list)
        bag_tbl = L.table()
        for bag, slots in (bags or {}).items():
            bag_tbl[bag] = L.table_from([L.table_from(list(s)) for s in slots])
        me.bags = bag_tbl
        g.sim_me = me

        for item_id, (iname, cls_id, sub, quality, req, text) in ITEMS.items():
            g.sim_items[item_id] = L.table_from({"name": iname, "class": cls_id, "sub": sub,
                                                 "quality": quality, "req": req, "text": text})
        for sid, stext in SPELL_TEXT.items():
            g.sim_spellText[sid] = stext
        for sid, sname in SPELLS.items():
            g.sim_spells[sid] = sname

        self.ns = L.table()
        for f in toc_files(addon, self.base):
            code = open(os.path.join(self.base, f), encoding="utf-8").read()
            g.sim_load_file(f, code, self.ns)
        if saved:
            g.sim_load_sv(saved)

    def _print(self, text):
        self.prints.append(text)
        if VERBOSE:
            print(f"  [{self.world.now:6.1f}] {self.name}: {text}")

    @property
    def g(self):
        return self.L.globals()

    def set_roster(self):
        L = self.L
        rows = []
        for c in self.world.clients:
            if c.guild and c.guild == self.guild:
                rows.append(L.table_from({"name": c.wire, "level": c.g.sim_me.level,
                                          "class": c.g.sim_me["class"], "online": c.online}))
        if self.guild == GUILD:
            for name, level, cls, online in self.world.ghosts:
                rows.append(L.table_from({"name": f"{name}-{REALM}", "level": level, "class": cls,
                                          "online": online}))
        rows = [r for r in rows if r.name.split("-")[0] not in self.roster_skip]
        total = len(rows)
        if self.roster_mode == "empty":
            rows, total = [], 0
        elif self.roster_mode in ("online", "online_total"):
            rows = [r for r in rows if r.online]
            if self.roster_mode == "online_total":
                total = len(rows)
        self.g.sim_roster = L.table_from(rows)
        self.g.sim_rosterTotal = total
        self.g.sim_showOffline = self.roster_mode not in ("online", "online_total")
        self.g.sim_fire("GUILD_ROSTER_UPDATE")

    def combat(self, on):
        self.g.sim_inCombat = on
        self.g.sim_fire("PLAYER_REGEN_DISABLED" if on else "PLAYER_REGEN_ENABLED")

    def login(self):
        self.online = True
        self.world.clients.append(self) if self not in self.world.clients else None
        self.g.sim_fire("ADDON_LOADED", self.addon)
        self.g.sim_fire("PLAYER_LOGIN")
        self.world.push_roster()

    @property
    def db(self):
        """Addonens gemte data: GuildCraftersDB, eller GuildCraftersTestDB for testudgaven."""
        return self.g[self.addon + "DB"]

    def logout(self):
        """Gem SavedVariables som tekst og gå offline."""
        saved = self.g.sim_dump(self.db)
        self.online = False
        self.world.push_roster()
        return saved

    def open_trade(self, prof):
        self.g.sim_openTrade = prof
        self.g.sim_fire("TRADE_SKILL_SHOW")
        self.g.sim_fire("TRADE_SKILL_LIST_UPDATE" if self.flavor == "mainline" else "TRADE_SKILL_UPDATE")

    def open_craft(self, prof):
        if self.flavor == "mainline":   # intet Craft-vindue: Enchanting åbnes som alle andre professions
            return self.open_trade(prof)
        self.g.sim_openCraft = prof
        self.g.sim_fire("CRAFT_SHOW")
        self.g.sim_fire("CRAFT_UPDATE")

    def slash(self, text):
        self.g.SlashCmdList.GUILDCRAFTERS(text)

    def whisper_to(self, target):
        """Når en whisper til target frem til denne klient? Forever: kun det hele navn, "Navn Efternavn"."""
        if self.surname:
            return target == self.chat
        return target.split("-")[0] == self.name

    def cache(self, key):
        guild = self.db.guilds[f"{self.realm}/{self.guild}"]
        return guild and guild.chars[key]

    def recipe_ids(self, key):
        c = self.cache(key)
        ids = set()
        if not c:
            return ids
        for _, prof in c.profs.items():
            for i in (prof["items"] or {}).keys():
                ids.add(("i", i))
            for i in (prof.enchants or {}).keys():
                ids.add(("e", i))
        return ids

    def tooltip(self, item_id):
        tt = self.g.GameTooltip
        tt.SetOwner(tt, self.g.UIParent)        # et item et sted i spillet, ikke i addonens vindue
        tt.SetHyperlink(tt, f"item:{item_id}")
        return [l for _, l in tt.sim_lines.items()]


# ----------------------------------------------------------------------
# Scenarier
# ----------------------------------------------------------------------

failures = []


def check(cond, text):
    print(("  OK   " if cond else "  FEJL ") + text)
    if not cond:
        failures.append(text)


def lua_errors(*clients):
    for c in clients:
        errs = [e for _, e in c.g.sim_errors.items()]
        check(not errs, f"{c.name}: ingen Lua-fejl" + (f" ({errs[0]})" if errs else ""))


ALCH = {"name": "Alchemy", "rank": 300, "max": 300, "recipes": [13510, 13446],
        "reagents": {13510: [13468, 1, 8925, 1]}}
TAIL = {"name": "Tailoring", "rank": 75, "max": 75, "recipes": [2996, 2568],
        "reagents": {2996: [2589, 2], 2568: [2996, 2]}}
ENCH = {"name": "Enchanting", "rank": 100, "max": 150, "recipes": [7418, 13646]}


def scenario_sync():
    print("\nScenarie 1: to online klienter synkroniserer recipes, roller og guild bank")
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15),
                  bags={0: [(10620, 20), (6948, 1)]})
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL, ENCH], talents=(5, 5, 41))
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    bob.open_craft("Enchanting")
    w.step(60)

    check(anna.recipe_ids(bob.key) == {("i", 2996), ("i", 2568), ("e", 7418), ("e", 13646)},
          "Anna kender Bobs tailoring- og enchanting-recipes")
    check(bob.recipe_ids(anna.key) == {("i", 13510), ("i", 13446)}, "Bob kender Annas alchemy-recipes")
    check(bob.cache(anna.key).role == "HEALER", "Annas rolle gættes som HEALER (Holy)")
    check(anna.cache(bob.key).role == "TANK", "Bobs rolle gættes som TANK (Protection)")

    # Nyt recipe efter login -> versionsbump -> HELLO -> REQ/DATA
    anna.g.sim_me.profs[1].recipes[3] = 2996
    anna.open_trade("Alchemy")
    w.step(30)
    check(("i", 2996) in bob.recipe_ids(anna.key), "Nyt recipe hos Anna når frem til Bob")

    # Guild bank
    anna.g.sim_fire("GUILDBANKFRAME_OPENED")
    w.step(15)
    gb = bob.g.GuildCraftersDB.guilds[f"{REALM}/{GUILD}"].guildBank
    check(gb is not None and gb.tabs[1][10620] == 40, "Guild bank-scan fra Anna når frem til Bob")

    # Mats: ikke delt som standard, derefter delt
    w.step(100)
    check(bob.cache(anna.key).mats is None, "Annas mats deles ikke, før hun slår det til")
    anna.slash("mats on")
    w.step(30)
    mats = bob.cache(anna.key).mats
    check(mats is not None and mats.bags[10620] == 20, "Annas mats (Thorium Ore 20) når frem efter /gc mats on")
    check(mats is not None and mats.bags[6948] is None, "Hearthstone tælles ikke som mat")
    # Ny mat i tasken (fx lige købt): annonceres samlet efter 90 s, ikke med det samme.
    anna.L.execute("table.insert(sim_me.bags[0], { 2996, 1 })")
    anna.g.sim_fire("BAG_UPDATE_DELAYED")
    w.step(30)
    check(bob.cache(anna.key).mats.bags[2996] is None, "Ny Bolt of Linen Cloth hos Anna sendes ikke med det samme")
    w.step(90)
    check(bob.cache(anna.key).mats.bags[2996] == 1, "Den når frem til Bob efter ventetiden (ca. 90 s)")
    anna.slash("mats off")
    w.step(30)
    check(bob.cache(anna.key).mats is None, "Annas mats fjernes hos Bob efter /gc mats off")

    # Tooltip og søgning hos Bob
    lines = bob.tooltip(13510)
    check(any("Crafted by" in l and "Anna" in l for l in lines), "Tooltip på Flask of the Titans viser Anna")
    lines = bob.tooltip(10620)
    check(any("Guild bank 40" in l for l in lines), "Tooltip på Thorium Ore viser guild bank")
    lua_errors(anna, bob)
    total = sum(s[3] for s in w.sent)
    print(f"  (info: {len(w.sent)} addon-beskeder, {total} bytes i alt)")
    return w, anna, bob


def scenario_relay():
    print("\nScenarie 2: relay - Cara logger ind for første gang, mens Anna er offline")
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15))
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41))
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    w.step(60)
    anna.logout()
    w.step(5)

    cara = Client(w, "Cara", "MAGE", 60, talents=(0, 0, 31))
    w.clients.append(cara)
    cara.login()
    w.step(60)
    check(cara.recipe_ids(bob.key) == {("i", 2996), ("i", 2568)}, "Cara får Bobs recipes direkte fra Bob")
    check(cara.recipe_ids(anna.key) == {("i", 13510), ("i", 13446)},
          "Cara får Annas recipes via relay fra Bob, selvom Anna er offline")
    c = cara.cache(anna.key)
    check(c is not None and c["class"] == "PRIEST" and c.role == "HEALER", "Cara får også Annas info via relay")
    lua_errors(bob, cara)


def scenario_alts():
    print("\nScenarie 3: alts - Annas alt logger ind med samme SavedVariables")
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15))
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41))
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    w.step(30)
    saved = anna.logout()

    annalt = Client(w, "Annalt", "MAGE", 25, profs=[TAIL], saved=saved)
    w.clients.append(annalt)
    annalt.login()
    annalt.open_trade("Tailoring")
    w.step(60)
    c = bob.cache(annalt.key)
    check(c is not None and c.main == anna.key, "Bob ser Annalt som alt af Anna")
    check(("i", 2996) in bob.recipe_ids(annalt.key), "Bob kender Annalts tailoring-recipes")
    check(bob.recipe_ids(anna.key) == {("i", 13510), ("i", 13446)}, "Bob har stadig Annas recipes i cache")

    # Craft List: kan en af ens egne alts lave det, står den på rækken (kort navn), også selvom en
    # anden crafter er online og derfor sorteres først.
    cara = Client(w, "Cara", "MAGE", 60, profs=[ALCH], talents=(0, 0, 31))
    w.clients.append(cara)
    cara.login()
    cara.open_trade("Alchemy")
    w.step(60)
    ns = annalt.ns
    ns.Data.CraftListAdd(ns.Data, "i", 13510, 1)
    ns.UI.ShowTab(ns.UI, "Craft List")
    w.step(2)
    def crafter_row(client, name):
        return _strip(client.L.eval("""function(name)
            for _, f in ipairs(sim_allFrames) do
                local item = rawget(f, "item")
                if item and rawget(f, "toggle") and f:IsVisible() and item.name == name then
                    return f.guild.sim_text
                end
            end
        end""")(name))

    row = crafter_row(annalt, "Flask of the Titans")
    check(row == "Crafter: Anna +1", f"Craft List foretrækker ens egen alt frem for en online crafter ({row})")
    # Set fra en anden spiller: kun det korte navn, ikke "Annalt (alt of Anna)".
    cara.ns.Data.CraftListAdd(cara.ns.Data, "i", 2568, 1)
    cara.ns.UI.ShowTab(cara.ns.UI, "Craft List")
    w.step(2)
    row = crafter_row(cara, "Brown Linen Vest")
    check(row.startswith("Crafter: Annalt") and "alt of" not in row, f"Crafteren står med det korte navn ({row})")
    # Højreklik på Annalts Flask: Cara kan whispes, men ikke Anna, som er ens egen alt.
    menu = annalt.L.eval("""function()
        sim_menu = nil
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and rawget(f, "toggle") and f:IsVisible() and item.name == "Flask of the Titans" then
                f.sim_scripts.OnClick(f, "RightButton")
                break
            end
        end
        local out = {}
        for _, info in ipairs(sim_menu or {}) do table.insert(out, info.text) end
        return table.concat(out, ";")
    end""")()
    check("Whisper Cara" in menu and "Anna" not in menu, f"Whisper-menuen foreslår ikke ens egen alt ({menu})")
    lua_errors(annalt, bob, cara)


def scenario_ui():
    print("\nScenarie 4: UI, søgning og kommandoer (røgtest)")
    w, anna, bob = scenario_sync_quiet()
    bob.slash("")                 # åbner vinduet
    ns = bob.ns
    for i in (1, 2, 3, 4):
        ns.UI.SelectTab(ns.UI, i)
    ns.UI.Toggle(ns.UI)
    bob.slash("")
    w.step(2)
    box = bob.g.GuildCraftersCraftingSearch
    box.SetText(box, "flask")
    box.sim_scripts.OnTextChanged(box)
    w.step(2)
    names = [ns.Index.Name("i", r.id) for _, r in ns.Index.Recipes(ns.Index).items() if r.kind == "i"]
    check("Flask of the Titans" in names, "Søgeindekset indeholder Flask of the Titans (efter async navneopslag)")
    for cmd in ("help", "debug dump", "debug dump alch", "debug fake 12", "role tank", "role auto",
                "main", "main auto", "forget nothing", "minimap", "minimap", "debug clear", "debug comm"):
        bob.slash(cmd)
    w.step(20)
    lua_errors(anna, bob)

    print("\nScenarie 5: klient uden guild")
    w2 = World()
    solo = Client(w2, "Solo", "ROGUE", 12, guild=None, profs=[TAIL])
    w2.clients = [solo]
    solo.login()
    solo.open_trade("Tailoring")
    solo.slash("")
    solo.slash("debug hello")
    solo.slash("debug ping")
    w2.step(20)
    check(any("<- HELLO" in p for p in solo.prints), "HELLO som whisper til sig selv kommer retur")
    lua_errors(solo)


def scenario_sync_quiet():
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15))
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL, ENCH], talents=(5, 5, 41))
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    w.step(60)
    return w, anna, bob


def scenario_protocol():
    print("\nScenarie 6: fremmed protokolversion og ødelagte beskeder")
    w, anna, bob = scenario_sync_quiet()
    ser = bob.L.eval('(LibStub("AceSerializer-3.0"))')
    future = ser.Serialize(ser, bob.L.table_from({"t": "HELLO", "p": 99}))
    bob.g.sim_deliver("GCRAFT", future, "GUILD", "Zed-" + REALM)
    bob.g.sim_deliver("GCRAFT", "noget vrøvl", "GUILD", "Zed-" + REALM)
    bad = ser.Serialize(ser, bob.L.table_from({"t": "DATA", "p": 2, "c": "Zed-" + REALM, "k": "recipes",
                                               "v": 5, "d": "ikke en tabel"}))
    bob.g.sim_deliver("GCRAFT", bad, "GUILD", "Zed-" + REALM)
    w.step(5)
    check(any("newer version" in p for p in bob.prints), "Advarsel om nyere protokolversion vises")
    check(bob.cache("Zed-" + REALM) is None, "Ugyldige data gemmes ikke")
    lua_errors(bob)


def scenario_storm():
    print("\nScenarie 7: 10 spillere logger ind inden for 30 sekunder (login-storm)")
    import random
    random.seed(1)
    w = World()
    pool = [ALCH, TAIL, ENCH]
    clients = []
    for i in range(10):
        c = Client(w, f"Spiller{i}", "MAGE", 60, profs=[pool[i % 3]], talents=(0, 0, 31))
        clients.append(c)
    w.clients = list(clients)
    for c in clients:
        c.login()
        prof = c.g.sim_me.profs[1].name
        if prof == "Enchanting":
            c.open_craft(prof)
        else:
            c.open_trade(prof)
        w.step(random.uniform(0, 3))
    w.step(120)
    complete = 0
    for c in clients:
        others = [o for o in clients if o is not c]
        if all(c.recipe_ids(o.key) for o in others):
            complete += 1
    check(complete == 10, f"Alle 10 kender alle andres recipes ({complete}/10)")
    total = sum(s[3] for s in w.sent)
    peak = max(sum(1 for s in w.sent if s[1] == c.name) for c in clients)
    print(f"  (info: {len(w.sent)} beskeder / {total} bytes i alt; travleste klient sendte {peak})")
    check(peak < 40, "Ingen klient sender over 40 beskeder under login-stormen")
    lua_errors(*clients)


def scenario_crafting():
    print("\nScenarie 8: reagents-sync, kategorier, stats-søgning og craft-liste")
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15),
                  bags={0: [(13468, 3), (10620, 5)]})              # Thorium Ore bruges ikke af craft-listen
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41),
                  bags={0: [(8925, 1), (2589, 10), (10620, 5)]})
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    anna.slash("mats on")
    w.step(150)
    ns = bob.ns
    rg = bob.g.GuildCraftersDB.reagents
    check(rg["i13510"] is not None and rg["i13510"].r[1] == 13468,
          "Bob kender reagents til Annas Flask of the Titans (via sync)")
    check(rg["i2568"] is not None, "Bob kender sine egne reagents (Brown Linen Vest)")

    # Kategorier (items skal først indlæses asynkront)
    ns.Index.CategoryTree(ns.Index)
    w.step(2)
    tree, _ = ns.Index.CategoryTree(ns.Index)
    tops = {t.name: {sb.name for _, sb in t.subs.items()} for _, t in tree.items()}
    check("Flasks" in tops.get("Consumables", set()) and "Potions" in tops.get("Consumables", set()),
          "Kategori Consumables > Flasks og Potions")
    check("Cloth" in tops.get("Armor", set()), "Kategori Armor > Cloth (Brown Linen Vest)")
    check("Trade Goods" in tops, "Kategori Trade Goods (Bolt of Linen Cloth)")

    def find(**f):
        found, _ = ns.Index.Find(ns.Index, bob.L.table_from(f))
        return {r.name for _, r in found.items()}
    check(find(query="maximum health") == {"Flask of the Titans"}, "Søgning i stats: \"maximum health\"")
    check(find(query="flask tit") == {"Flask of the Titans"}, "Flere ord: \"flask tit\"")
    check(find(query="stamina") == {"Brown Linen Vest"}, "Søgning i stats: \"stamina\"")
    check(find(top="Consumables", sub="Flasks") == {"Flask of the Titans"}, "Filter på Consumables > Flasks")
    check(find(crafter=anna.key) == {"Flask of the Titans", "Major Healing Potion"}, "Filter på crafter Anna")

    # Craft-liste: 2x Flask -> 2 Black Lotus + 2 Crystal Vial. Bob har 1 vial; Anna har 3 lotus (delt).
    ns.Data.CraftListAdd(ns.Data, "i", 13510, 2)
    made, reagents = ns.Index.Reagents(ns.Index, "i", 13510)
    need = {r.id: r.count * 2 for _, r in reagents.items()}
    check(need == {13468: 2, 8925: 2}, "Craft-liste: 2x Flask kræver 2 Black Lotus og 2 Crystal Vial")
    check(ns.Index.OwnCount(ns.Index, 8925) == 1, "Bob har selv 1 Crystal Vial")
    holders = [h.key for _, h in ns.Index.Holders(ns.Index, 13468).items()]
    check(anna.key in holders, "Anna står som en, der har Black Lotus")

    # UI-røgtest af de nye faner
    bob.slash("")
    for i in (1, 2, 3, 4):
        ns.UI.SelectTab(ns.UI, i)
    ns.UI.SelectTab(ns.UI, 2)
    # Klik på alle kategorier (folder ud), derefter alle underkategorier og crafters.
    lua_click_rows = bob.L.eval("""function()
        local n = 0
        for _, f in ipairs(sim_allFrames) do
            local e = rawget(f, "entry")
            if e and f.sim_scripts.OnClick and (e.type == "top" or e.type == "crafters") then
                f.sim_scripts.OnClick(f); n = n + 1
            end
        end
        for _, f in ipairs(sim_allFrames) do
            local e = rawget(f, "entry")
            if e and f.sim_scripts.OnClick and (e.type == "sub" or e.type == "crafter") then
                f.sim_scripts.OnClick(f); n = n + 1
            end
        end
        return n
    end""")
    clicked = lua_click_rows()
    check(clicked > 0, f"Klik på kategorier og underkategorier ({clicked} klik)")
    box = bob.g.GuildCraftersCraftingSearch
    box.SetText(box, "stamina")
    box.sim_scripts.OnTextChanged(box)
    w.step(1)

    # Klik på et søgeresultat: venstreklik gør ingenting, højreklik = menu, ctrl = dressing room.
    click = bob.L.eval("""function(button, ctrl)
        sim_ctrl = ctrl
        sim_menu = nil
        local before = #sim_dressUp
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.keys and f.sim_shown and f.sim_scripts.OnClick then
                f.sim_scripts.OnClick(f, button)
                break
            end
        end
        sim_ctrl = false
        return sim_menu ~= nil, #sim_dressUp > before
    end""")
    box.SetText(box, "flask")                          # Annas recipe, så der er en anden at whispe
    w.step(1)
    menu, dressed = click("LeftButton", False)
    check(not menu and not dressed, "Venstreklik på et søgeresultat åbner ikke menuen")
    menu, dressed = click("RightButton", False)
    check(menu, "Højreklik på et søgeresultat åbner menuen")
    whisper = bob.L.eval("""function()
        for _, info in ipairs(sim_menu or {}) do
            if info.text and info.text:find("^Whisper") and info.func then
                info.func()
                return sim_whispers[#sim_whispers], sim_chatText[#sim_chatText]
            end
        end
    end""")
    target, text = whisper()
    check(target is not None and text is not None and text.startswith("Hi! Could you craft ")
          and text.endswith(" for me?"), f"\"Whisper X\" åbner en whisper med færdig tekst ({target}: {text})")
    menu, dressed = click("LeftButton", True)
    check(dressed and not menu, "Ctrl-klik viser itemet i dressing room")

    # Craft List grupperet pr. item: status ud fra egne mats (Bob har 10 Linen Cloth og 1 Crystal Vial).
    statuses = bob.L.eval("""function()
        local out = {}
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.entry and f.sim_shown and rawget(f, "status") then
                out[item.name] = f.status.sim_text:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "")
            end
        end
        return out
    end""")
    ns.Data.CraftListAdd(ns.Data, "i", 2996, 3)        # 3 Bolt of Linen Cloth = 6 Linen Cloth
    ns.UI.ShowTab(ns.UI, "Craft List")
    st = dict(statuses().items())
    check(st.get("Flask of the Titans") == "Missing 2 mats", f"2x Flask: \"Missing 2 mats\" ({st.get('Flask of the Titans')})")
    check(st.get("Bolt of Linen Cloth") == "Ready", f"3x Bolt of Linen Cloth: \"Ready\" ({st.get('Bolt of Linen Cloth')})")
    ns.Data.CraftListSetQty(ns.Data, "i", 2996, 6)      # 12 Linen Cloth, Bob har 10
    ns.UI.ShowTab(ns.UI, "Craft List")
    st = dict(statuses().items())
    check(st.get("Bolt of Linen Cloth") == "Missing 1 mat", f"6x Bolt of Linen Cloth: \"Missing 1 mat\" ({st.get('Bolt of Linen Cloth')})")

    # Ready-items foldes sammen; fold-knappen folder ud igen.
    shown_mats = bob.L.eval("""function(forName)
        local n = 0
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.need and item.forName == forName and f.sim_shown then n = n + 1 end
        end
        return n
    end""")
    ns.Data.CraftListSetQty(ns.Data, "i", 2996, 3)      # Ready igen
    ns.UI.ShowTab(ns.UI, "Craft List")
    check(shown_mats("Bolt of Linen Cloth") == 0, "Ready-item (Bolt of Linen Cloth) er foldet sammen")
    check(shown_mats("Flask of the Titans") == 2, "Item med manglende mats viser sine 2 mats")
    bob.L.execute("""for _, f in ipairs(sim_allFrames) do
        local item = rawget(f, "item")
        if item and item.entry and item.name == "Bolt of Linen Cloth" and f.sim_shown then
            f.toggle.sim_scripts.OnClick(f.toggle) break
        end
    end""")
    check(shown_mats("Bolt of Linen Cloth") == 1, "Fold-knappen folder Bolt of Linen Cloth ud (Linen Cloth vises)")

    # Shift-klik på + i Crafting lægger 5 på; resultatet viser "On list".
    ns.UI.ShowTab(ns.UI, "Crafting")
    bob.L.execute("""for _, f in ipairs(sim_allFrames) do
        local e = rawget(f, "entry")
        if e and e.type == "all" then f.sim_scripts.OnClick(f) break end
    end""")                                            # "All recipes" (kategori-klikkene valgte en crafter)
    box.SetText(box, "flask")
    added = bob.L.eval("""function()
        sim_shift = true
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.name == "Flask of the Titans" and item.keys and f:IsVisible() then
                for _, c in ipairs({ f:GetChildren() }) do
                    if c:GetText() == "+" then c.sim_scripts.OnClick(c) end
                end
                break
            end
        end
        sim_shift = false
    end""")
    added()
    w.step(1)
    entry, _ = ns.Data.CraftListFind(ns.Data, "i", 13510)
    check(entry is not None and entry.qty == 7, "Shift-klik på + lægger 5 Flasks på (2 -> 7)")
    right = bob.L.eval("""function()
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.name == "Flask of the Titans" and item.keys and f:IsVisible() then return f.onList.sim_text end
        end
    end""")()
    check(right is not None and "x7" in right, f"Søgeresultatet viser \"x7\" (står på craft-listen) ({right})")

    # "Show recipes" fra rosteren åbner Crafting med Annas recipes.
    ns.UI.ShowCrafter(anna.key)
    prof_rows = bob.L.eval("""function()
        local out = {}
        for _, f in ipairs(sim_allFrames) do
            if rawget(f, "label") and rawget(f, "add") and f:IsVisible() and (rawget(f, "header") or rawget(f, "item")) then
                local t = f.label.sim_text:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "")
                table.insert(out, t)
            end
        end
        return out
    end""")
    rows = [r for _, r in prof_rows().items()]
    expected = ["- ALCHEMY", "- Flasks", "Flask of the Titans", "- Potions", "Major Healing Potion"]
    check(rows == expected, f"\"Show recipes\" grupperer Annas recipes pr. profession og kategori ({rows})")
    bob.L.execute("""for _, f in ipairs(sim_allFrames) do
        local h = rawget(f, "header")
        if h and h.name == "Flasks" and f:IsVisible() then f.sim_scripts.OnClick(f, "LeftButton") break end
    end""")
    rows = [r for _, r in prof_rows().items()]
    check(rows == ["- ALCHEMY", "+ Flasks", "- Potions", "Major Healing Potion"],
          f"Klik på en kategori-overskrift folder den sammen ({rows})")

    # Mats: "Only my craft list" viser kun de mats, listen skal bruge.
    ns.UI.ShowTab(ns.UI, "Mats")
    mats_count = bob.L.eval("""function()
        for _, f in ipairs(sim_allFrames) do
            local t = rawget(f, "sim_text")
            if type(t) == "string" and t:find("^%d+ mats?") then return tonumber(t:match("^(%d+)")) end
        end
    end""")
    total = mats_count()
    bob.L.execute("""for _, f in ipairs(sim_allFrames) do
        if f.label and f.label.sim_text == "Only my craft list" then
            f:SetChecked(true) f.sim_scripts.OnClick(f) break
        end
    end""")
    only = mats_count()
    check(total is not None and only is not None and 0 < only < total,
          f"\"Only my craft list\" viser færre mats ({only} af {total})")

    # "Clear list" spørger først.
    ns.UI.ShowTab(ns.UI, "Craft List")
    bob.L.execute("""for _, f in ipairs(sim_allFrames) do
        if f.sim_text == "Clear list" and f.sim_scripts.OnClick then f.sim_scripts.OnClick(f) break end
    end""")
    popups = [p for _, p in bob.g.sim_popups.items()]
    check(len(ns.db.craftList) > 0 and "GUILDCRAFTERS_CLEAR_LIST" in popups,
          "\"Clear list\" spørger først og rydder ikke listen med det samme")
    bob.g.StaticPopupDialogs.GUILDCRAFTERS_CLEAR_LIST.OnAccept()
    check(len(ns.db.craftList) == 0, "Listen ryddes, når man svarer Yes")
    lua_errors(anna, bob)


def scenario_tour():
    print("\nScenarie 9: /gc debug tour klikker gennem alle faner og tager screenshots")
    w, anna, bob = scenario_sync_quiet()
    ns = bob.ns
    ns.Data.CraftListAdd(ns.Data, "i", 2996, 4)       # brugerens egen liste skal overleve rundturen
    bob.L.execute("sim_handlerBefore = geterrorhandler()")
    bob.slash("debug tour")
    bob.slash("debug tour")                           # dobbeltstart afvises
    w.step(60)
    report = bob.g.GuildCraftersDB.debugTour
    check(report is not None and report.finished is not None, "Rundturen bliver færdig og gemmer en rapport")
    if report is None:
        return
    steps = [s.name for _, s in report.steps.items()]
    errors = [f"{e.step}: {e.msg}" for _, e in report.errors.items()]
    check(len(steps) == 20 and report.shotsOk == 20, f"20 trin med screenshot ({len(steps)} trin, {report.shotsOk} screenshots)")
    check(not errors, "Ingen fejl under rundturen" + (f" ({errors[0]})" if errors else ""))
    check(not any("added to your craft list" in p for p in bob.prints), "Ingen chat-linje for hver recipe, der lægges på listen")
    cl = [(e.kind, e.id, e.qty) for _, e in bob.g.GuildCraftersDB.craftList.items()]
    check(cl == [("i", 2996, 4)], f"Craft-listen er genskabt bagefter ({cl})")
    check(len(report.tabs) == 4, "Fanernes placering er med i rapporten")
    tips = {s.name: [l for _, l in (s.tooltip or {}).items()] for _, s in report.steps.items()}
    tip = tips.get("result-tooltip", [])
    check(tip and "Flask" in tip[0], f"Tooltip-trinnet viser en flask efter søgning på \"flask\" ({tip[:1]})")
    check(any("Crafted by" in l for l in tip), "Tooltippen på et søgeresultat har \"Crafted by\"")
    dupes = []
    for _, r in ns.Index.Recipes(ns.Index).items():
        keys = [k for _, k in ns.Index.Crafters(ns.Index, r.kind, r.id).items()]
        if len(keys) != len(set(keys)):
            dupes.append(r.id)
    check(not dupes, f"Ingen crafter står to gange på samme recipe ({dupes[:3]})")
    check(bob.L.eval("geterrorhandler() == sim_handlerBefore"), "Fejlhandleren er sat tilbage")
    check(any("already running" in p for p in bob.prints), "Anden /gc debug tour afvises, mens den første kører")
    lua_errors(anna, bob)


def scenario_blocked():
    print("\nScenarie 10: en spillers guild-beskeder forsvinder på serveren -> whisper som reserve")
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15))
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41))
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    w.step(60)

    # Kebab er ny (ingen cache, ingen talents), og hans guild-beskeder bliver ikke leveret.
    kebab = Client(w, "Kebab", "WARLOCK", 12, profs=[dict(ENCH)])
    kebab.guild_muted = True
    w.clients.append(kebab)
    kebab.login()
    kebab.open_craft("Enchanting")
    w.step(20)      # reserven kan tidligst slå til efter ca. 23 s (to HELLO + to gange ventetid)
    check(anna.cache(kebab.key) is None, "Før reserven slår til, har Anna intet hørt fra Kebab")
    w.step(130)
    check(any("not getting through" in p for p in kebab.prints), "Kebab får besked om, at guild-kanalen ikke virker")
    c = anna.cache(kebab.key)
    check(c is not None and c["class"] == "WARLOCK", "Anna ser nu Kebab (info kom som whisper)")
    check(anna.recipe_ids(kebab.key) == {("e", 7418), ("e", 13646)}, "Anna får Kebabs enchanting-recipes")
    check(bob.recipe_ids(kebab.key) == {("e", 7418), ("e", 13646)}, "Bob får også Kebabs recipes")
    check(kebab.recipe_ids(anna.key) == {("i", 13510), ("i", 13446)}, "Kebab ser stadig Annas recipes")

    # Ændringer hos Kebab bagefter når også frem.
    kebab.g.sim_me.profs[1].recipes[3] = 13890
    kebab.open_craft("Enchanting")
    w.step(60)
    check(("e", 13890) in anna.recipe_ids(kebab.key), "Nyt recipe hos Kebab når frem til Anna")

    # Whisper fra en, der ikke er i guilden, ignoreres.
    ser = anna.L.eval('(LibStub("AceSerializer-3.0"))')
    fake = ser.Serialize(ser, anna.L.table_from({"t": "HELLO", "p": 2, "class": "MAGE", "level": 60,
                                                  "profs": anna.L.table(), "v": anna.L.table_from({"info": 1})}))
    anna.g.sim_deliver("GCRAFT", fake, "WHISPER", "Stranger-" + REALM)
    w.step(5)
    check(anna.cache("Stranger-" + REALM) is None, "Whisper fra en uden for guilden gemmes ikke")

    # Virker guild-kanalen igen, skifter Kebab tilbage.
    kebab.guild_muted = False
    kebab.slash("role tank")
    w.step(40)
    check(any("getting through again" in p for p in kebab.prints), "Kebab skifter tilbage, når guild-kanalen virker igen")
    peak = sum(1 for s_ in w.sent if s_[1] == "Kebab")
    print(f"  (info: Kebab sendte {peak} beskeder i alt)")
    lua_errors(anna, bob, kebab)


# ----------------------------------------------------------------------
# Robusthed i synkroniseringen (tilføjet efter første test med en ven, 2026-10-12)
# ----------------------------------------------------------------------

def _recipes_of(prof):
    kind = "e" if prof["name"] == "Enchanting" else "i"
    return {(kind, i) for i in prof["recipes"]}


def _player(w, name, profs=(), muted=False, cls="MAGE", level=60, talents=(0, 0, 31), **kw):
    """Klient, der husker sine professions (spec), så _knows kan sammenligne."""
    c = Client(w, name, cls, level, profs=[dict(p) for p in profs], talents=talents, **kw)
    c.spec = [dict(p) for p in profs]
    c.guild_muted = muted
    return c


def _join(w, c, wait=0):
    if c not in w.clients:
        w.clients.append(c)
    c.login()
    for prof in c.spec:
        (c.open_craft if prof["name"] == "Enchanting" else c.open_trade)(prof["name"])
        w.step(1)
    w.step(wait)


def _knows(a, b):
    """Har a alle b's recipes?"""
    want = set()
    for prof in b.spec:
        want |= _recipes_of(prof)
    return a.cache(b.key) is not None and a.recipe_ids(b.key) == want


def _missing(clients):
    return [f"{a.name}->{b.name}" for a in clients for b in clients if a is not b and not _knows(a, b)]


def scenario_blocked_more():
    print("\nScenarie 11: blokeret guild-kanal i flere situationer")
    # Blokeret ven er online først; jeg logger ind senere.
    w = World()
    ven = _player(w, "Ven", [ENCH], muted=True)
    _join(w, ven, 120)
    jeg = _player(w, "Jeg", [TAIL])
    _join(w, jeg, 120)
    check(not _missing([jeg, ven]), f"Ven online først, jeg logger ind senere ({_missing([jeg, ven])})")

    # To blokerede og en normal finder alle hinanden.
    w = World()
    jeg = _player(w, "Jeg", [TAIL])
    _join(w, jeg, 30)
    a = _player(w, "Vena", [ENCH], muted=True)
    _join(w, a, 5)
    b = _player(w, "Venb", [ALCH], muted=True)
    _join(w, b, 240)
    check(not _missing([jeg, a, b]), f"To blokerede + en normal ({_missing([jeg, a, b])})")
    lua_errors(jeg, a, b)

    # Stor guild (45 online uden addon): ingen rundspørge, men vennen når frem, når han hører fra mig.
    w = World()
    w.ghosts = [(f"Ghost{i}", 20, "MAGE", True) for i in range(45)]
    jeg = _player(w, "Jeg", [TAIL])
    _join(w, jeg, 60)
    ven = _player(w, "Ven", [ENCH], muted=True)
    _join(w, ven, 180)
    whispers = sum(1 for m in w.sent if m[1] == "Ven" and m[2] == "WHISPER")
    check(whispers == 0, f"Stor guild: vennen whisper ikke 45 fremmede ({whispers} whispers)")
    jeg.slash("role tank")                      # en almindelig opdatering fra mig
    w.step(120)
    check(not _missing([jeg, ven]), f"Stor guild: vennen når frem efter min næste opdatering ({_missing([jeg, ven])})")

    # Relay: en tredje får den blokeredes data fra mig, mens han er offline.
    ven.logout()
    w.step(10)
    cara = _player(w, "Cara", [ALCH])
    _join(w, cara, 120)
    check(_knows(cara, ven), "Relay: Cara får den blokeredes recipes via mig, mens han er offline")

    # Navn med specialtegn + mange recipes (store beskeder) over whisper.
    big = {"name": "Alchemy", "rank": 375, "max": 375, "recipes": list(range(20000, 20300)),
           "reagents": {i: [2589, 2, 8925, 1] for i in range(20000, 20300)}}
    w = World()
    jeg = _player(w, "Jeg", [TAIL])
    _join(w, jeg, 30)
    ven = _player(w, "Købtkebab", [big], muted=True)
    _join(w, ven, 0)
    t = 0
    while t < 600 and not _knows(jeg, ven):
        w.step(10)
        t += 10
    check(_knows(jeg, ven), f"Blokeret \"Købtkebab\" med 300 recipes når frem (efter {t} s)")
    lua_errors(jeg, ven)


def scenario_loss():
    print("\nScenarie 12: serveren taber beskeder tilfældigt (genforsøg + hjerteslag)")
    # Én tabt besked: genforsøg, uden at skifte til whisper.
    w = World()
    jeg = _player(w, "Jeg", [TAIL])
    _join(w, jeg, 60)
    ven = _player(w, "Ven", [ENCH])
    ven.drop_guild = 1
    _join(w, ven, 120)
    check(not _missing([jeg, ven]), "Én tabt guild-besked: den sendes igen, og begge er synkroniseret")
    check(not any("not getting through" in p for p in ven.prints), "... uden at skifte til whisper")

    # 15 % og 30 % tab, 6 spillere, én af dem blokeret.
    for loss in (0.15, 0.30):
        w = World()
        w.loss = loss
        w.rng = random.Random(3)
        pool = [ALCH, TAIL, ENCH]
        cs = [_player(w, f"P{i}", [pool[i % 3]], muted=(i == 3)) for i in range(6)]
        for c in cs:
            _join(w, c, 2)
        w.step(900)
        check(not _missing(cs), f"{int(loss * 100)} % tab, 6 spillere (1 blokeret): alle synkroniseret efter 15 min "
              f"({len(_missing(cs))} mangler, {len(w.sent)} beskeder)")
        lua_errors(*cs)

    # En times stilstand: kun hjerteslag, ingen snak i ring.
    w = World()
    pool = [ALCH, TAIL, ENCH]
    cs = [_player(w, f"P{i}", [pool[i % 3]]) for i in range(6)]
    for c in cs:
        _join(w, c, 2)
    w.step(300)
    start = len(w.sent)
    w.step(3600)
    busiest = max(sum(1 for m in w.sent[start:] if m[1] == c.name) for c in cs)
    check(busiest <= 8, f"En times stilstand: travleste spiller sender {busiest} beskeder (hjerteslag)")


def scenario_gathering():
    print("\nScenarie 13: professions uden vindue (Skinning) vises også")
    w = World()
    jeg = _player(w, "Jeg", [TAIL])
    _join(w, jeg, 30)
    ven = Client(w, "Ven", "ROGUE", 11, profs=[{"name": "Skinning", "rank": 40, "max": 75, "recipes": []}])
    w.clients.append(ven)
    ven.login()
    w.step(60)
    c = jeg.cache(ven.key)
    profs = dict(c.profs.items()) if c else {}
    check("Skinning" in profs and profs["Skinning"].rank == 40, "Jeg ser vennens Skinning 40 uden at han har åbnet noget")
    lua_errors(jeg, ven)


def scenario_mainline():
    print("\nScenarie 14: Mainline-klienten (retail / WoW Forever) uden de gamle Classic-funktioner")
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], flavor="mainline", spec_role="HEALER",
                  bags={0: [(13468, 3)], 5: [(10620, 7)], 12: [(2589, 40)]})
    bob = Client(w, "Bob", "WARRIOR", 60, flavor="mainline", spec_role="DAMAGER",
                 profs=[TAIL, ENCH, {"name": "Skinning", "rank": 40, "max": 75, "recipes": []}],
                 bags={0: [(8925, 1), (2589, 10)]})
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    w.step(2)
    bob.open_trade("Tailoring")
    w.step(2)
    bob.open_craft("Enchanting")        # samme vindue som de andre professions i Mainline
    w.step(2)
    anna.slash("mats on")
    anna.g.sim_fire("BANKFRAME_OPENED")
    w.step(150)

    check(anna.recipe_ids(bob.key) == {("i", 2996), ("i", 2568), ("e", 7418), ("e", 13646)},
          "C_TradeSkillUI: Anna får Bobs tailoring-items og enchants (ulært recipe er ikke med)")
    check(bob.recipe_ids(anna.key) == {("i", 13510), ("i", 13446)}, "Bob får Annas alchemy-recipes")
    rg = bob.g.GuildCraftersDB.reagents
    check(rg["i13510"] is not None and list(rg["i13510"].r.values()) == [13468, 1, 8925, 1],
          "Reagents fra recipe-skemaet: kun faste pladser, laveste kvalitet")
    c = anna.cache(bob.key)
    check(c.role == "DPS" and bob.cache(anna.key).role == "HEALER", "Rolle fra specialization (ingen talent-tabs)")
    profs = {k: v.rank for k, v in c.profs.items()}
    check(profs == {"Tailoring": 75, "Enchanting": 100, "Skinning": 40},
          f"Professions og rank via GetProfessions, også Skinning ({profs})")
    mats = bob.cache(anna.key).mats
    check(mats is not None and mats.bags[10620] == 7, "Mats i reagent-tasken (5. taske) tælles med")
    check(mats is not None and mats.bank[2589] == 40, "Mats i bank-faner tælles med")
    lines = bob.tooltip(13510)
    check(any("Crafted by" in l and "Anna" in l for l in lines), "Tooltip via TooltipDataProcessor viser \"Crafted by\"")

    # Fanerne, menuer (MenuUtil) og hele rundturen.
    ns = bob.ns
    bob.slash("")
    for tab in ("Roster", "Crafting", "Craft List", "Mats"):
        ns.UI.ShowTab(ns.UI, tab)
    ns.Data.CraftListAdd(ns.Data, "i", 13510, 2)
    bob.slash("debug tour")
    w.step(70)
    report = bob.g.GuildCraftersDB.debugTour
    errors = [f"{e.step}: {e.msg}" for _, e in report.errors.items()] if report else ["ingen rapport"]
    check(report is not None and len(list(report.steps.items())) == 20 and not errors,
          "Rundturen gennem alle faner (20 trin) uden fejl" + (f" ({errors[0]})" if errors else ""))

    # Blokeret guild-kanal virker på samme måde.
    cara = Client(w, "Cara", "MAGE", 30, profs=[dict(ENCH)], flavor="mainline")
    cara.guild_muted = True
    w.clients.append(cara)
    cara.login()
    cara.open_craft("Enchanting")
    w.step(150)
    check(anna.recipe_ids(cara.key) == {("e", 7418), ("e", 13646)}, "Whisper-reserven virker også i Mainline")
    lua_errors(anna, bob, cara)


def _strip(text):
    return re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", str(text or ""))


def scenario_ux():
    print("\nScenarie 15: UX - Crafting som auktionshuset, /gc-søgning, roster-menu, hints og huskede filtre")
    w = World()
    me = Client(w, "Pepsi", "PRIEST", 34, profs=[TAIL, dict(ENCH)], talents=(5, 31, 15),
                bags={0: [(2589, 4), (8925, 1)]})
    anna = Client(w, "Anna", "DRUID", 60, profs=[ALCH], talents=(5, 31, 15), bags={0: [(13468, 3), (8925, 20)]})
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41), bags={0: [(2589, 60)]})
    w.ghosts = [("Aaron", 60, "ROGUE", True), ("Sleepy", 22, "MAGE", False)]
    w.clients = [me, anna, bob]
    for c in (me, anna, bob):
        c.login()
    me.open_trade("Tailoring")              # Enchanting åbnes først senere
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    anna.slash("mats on")
    bob.slash("mats on")
    w.step(200)
    ns, L, g = me.ns, me.L, me.g

    visible_text = L.eval("""function(prefix)
        for _, f in ipairs(sim_allFrames) do
            local t = rawget(f, "sim_text")
            if type(t) == "string" and t:sub(1, #prefix) == prefix and f:IsVisible() then return t end
        end
    end""")
    result_rows = L.eval("""function()
        local out = {}
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.keys and rawget(f, "crafters") and f:IsVisible() then
                table.insert(out, item.name .. "|" .. f.right.sim_text .. "|" .. f.crafters.sim_text
                    .. "|" .. f.onList.sim_text)
            end
        end
        return out
    end""")
    click_text = L.eval("""function(text, button)
        for _, f in ipairs(sim_allFrames) do
            local fs = rawget(f, "text") or rawget(f, "label")
            local t = (type(fs) == "table" and fs.sim_text) or rawget(f, "sim_text")
            if t == text and f:IsVisible() and f.sim_scripts.OnClick then
                if f.sim_kind == "CheckButton" then f:SetChecked(not f:GetChecked()) end
                f.sim_scripts.OnClick(f, button or "LeftButton")
                return true
            end
        end
        return false
    end""")
    menu_of = L.eval("""function(pred)
        sim_menu = nil
        for _, f in ipairs(sim_allFrames) do
            if f:IsVisible() and f.sim_scripts.OnClick and pred(f) then
                f.sim_scripts.OnClick(f, "RightButton")
                break
            end
        end
        local out = {}
        for _, info in ipairs(sim_menu or {}) do table.insert(out, info.text) end
        return out
    end""")
    tooltip_of = L.eval("""function(pred)
        GameTooltip.sim_lines = {}
        for _, f in ipairs(sim_allFrames) do
            if f:IsVisible() and f.sim_scripts.OnEnter and pred(f) then
                f.sim_scripts.OnEnter(f)
                break
            end
        end
        return GameTooltip.sim_lines
    end""")

    def rows():
        return [_strip(r).split("|") for _, r in result_rows().items()]

    def menu(pred):
        return [_strip(t) for _, t in menu_of(L.eval(pred)).items()]

    def tip(pred):
        return [_strip(t) for _, t in tooltip_of(L.eval(pred)).items()]

    # Hint om en profession, der aldrig er åbnet (Enchanting): én gang i chatten og øverst i Crafting.
    hints = [p for p in me.prints if "Open Enchanting once" in p]
    check(len(hints) == 1, f"Chat-hint om uåbnet Enchanting kommer én gang ({len(hints)})")
    ns.Data.HintUnscanned(ns.Data)
    check(sum("Open Enchanting once" in p for p in me.prints) == 1, "Hintet gentages ikke i chatten")
    ns.UI.ShowTab(ns.UI, "Crafting")
    w.step(2)
    check(visible_text("Open Enchanting once") is not None, "Crafting viser hintet øverst")
    me.open_craft("Enchanting")
    w.step(2)
    check(visible_text("Open Enchanting once") is None, "Hintet forsvinder, når Enchanting har været åbnet")

    # /gc <tekst> søger i Crafting; et shift-klikket item bliver til sit navn.
    ns.UI.Toggle(ns.UI)
    me.slash("flask")
    w.step(1)
    check(g.GuildCraftersCraftingSearch.sim_text == "flask" and [r[0] for r in rows()] == ["Flask of the Titans"],
          f"/gc flask åbner Crafting med søgningen ({[r[0] for r in rows()]})")
    me.slash("|cffffffff|Hitem:13446::::::::|h[Major Healing Potion]|h|r")
    w.step(1)
    check(g.GuildCraftersCraftingSearch.sim_text == "Major Healing Potion" and len(rows()) == 1,
          f"/gc [item-link] søger på itemets navn ({g.GuildCraftersCraftingSearch.sim_text})")
    me.prints.clear()
    me.slash("help")
    check(any("/gc <text>" in p for p in me.prints), "/gc help nævner søgningen")
    # "|h" og "|a" er styrekoder i chatten: i spillet blev "tank|healer|dps|auto" til "tankealer|dps|uto".
    role_help = next((p for p in me.prints if "/gc role" in p), "")
    check("tank|healer|dps|auto" in role_help, f"/gc help viser \"|\" rigtigt i chatten ({role_help})")
    me.slash("role nonsense")
    check("tank|healer|dps|auto" in me.prints[-1], f"... også i \"Usage: /gc role\" ({me.prints[-1]})")
    me.slash("mats")
    check("/gc mats on|off" in me.prints[-1], f"... og i /gc mats ({me.prints[-1]})")

    # Shift-klik på et item i taskerne sætter navnet i søgefeltet (som i AH), men kun når chatten er lukket.
    link = "|cffffffff|Hitem:13510::::::::|h[Flask of the Titans]|h|r"
    g.ChatEdit_InsertLink(link)
    check(g.GuildCraftersCraftingSearch.sim_text == "Major Healing Potion", "Åben chatboks: linket går i chatten, ikke i søgefeltet")
    g.sim_chatOpen = False
    g.ChatEdit_InsertLink(link)
    w.step(1)
    check(g.GuildCraftersCraftingSearch.sim_text == "Flask of the Titans" and [r[0] for r in rows()] == ["Flask of the Titans"],
          "Lukket chat: shift-klik sætter itemets navn i Crafting-søgningen")
    ns.UI.ShowTab(ns.UI, "Mats")
    g.ChatEdit_InsertLink("|cffffffff|Hitem:2589::::::::|h[Linen Cloth]|h|r")
    check(g.GuildCraftersMatsSearch.sim_text == "Linen Cloth", "På Mats-fanen går navnet i Mats-søgningen")
    g.sim_chatOpen = True
    box = g.GuildCraftersMatsSearch
    box.SetText(box, "")

    # Kolonner: Name | Lvl | Crafters på én linje; klik på overskriften sorterer, klik igen vender.
    ns.UI.ShowTab(ns.UI, "Crafting")
    check(click_text("Reset"), "Reset-knappen findes")
    w.step(1)
    check(g.GuildCraftersCraftingSearch.sim_text == "" and len(rows()) == 6, f"Reset rydder søgningen ({len(rows())} recipes)")
    names = [r[0] for r in rows()]
    check(names == sorted(names), "Standard: sorteret efter navn")
    flask = next(r for r in rows() if r[0] == "Flask of the Titans")
    check(flask[1] == "50" and flask[2] == "Anna", f"Rækken har level og crafter i kolonner ({flask})")
    click_text("Lvl")
    levels = [int(r[1] or 0) for r in rows()]
    check(levels == sorted(levels) and levels[-1] == 50, f"Klik på Lvl sorterer stigende ({levels})")
    click_text("Lvl")
    levels = [int(r[1] or 0) for r in rows()]
    check(levels == sorted(levels, reverse=True), f"Klik igen vender rækkefølgen ({levels})")
    click_text("Crafters")
    crafters = [r[2] for r in rows()]
    check(crafters[0] != "Pepsi" and crafters[-2:] == ["Pepsi", "Pepsi"],
          f"Klik på Crafters: det, en anden online kan lave, står først ({crafters})")
    click_text("Name")

    # "Usable items": Pepsi er level 34, så Flask (50) og Major Healing Potion (45) forsvinder.
    usable = L.eval("""function()
        for _, f in ipairs(sim_allFrames) do
            if f.sim_kind == "CheckButton" and rawget(f, "label") and f.label.sim_text == "Usable items" then return f end
        end
    end""")()
    usable.SetChecked(usable, True)
    usable.sim_scripts.OnClick(usable)
    names = [r[0] for r in rows()]
    check("Flask of the Titans" not in names and "Brown Linen Vest" in names and len(names) == 4,
          f"\"Usable items\" skjuler det, ens level ikke kan bruge ({names})")

    # "x2" foran + når en recipe står på listen; højreklik kan fjerne den igen.
    ns.Data.CraftListAdd(ns.Data, "i", 2568, 2)
    ns.Data.CraftListAdd(ns.Data, "i", 13510, 1)
    w.step(1)
    vest = next(r for r in rows() if r[0] == "Brown Linen Vest")
    check(vest[3] == "x2", f"Recipe på craft-listen viser x2 ({vest})")
    m = menu("function(f) local i = rawget(f, 'item') return i and i.name == 'Brown Linen Vest' and rawget(f, 'crafters') end")
    check("Remove from craft list" in m and "Add to craft list" in m and "Whisper Bob" in m, f"Menu på recipe ({m})")

    # Roster: søgning på profession/class, addon-brugere øverst, menu uden meningsløse punkter.
    ns.UI.ShowTab(ns.UI, "Roster")
    w.step(1)
    roster = L.eval("""function()
        local out = {}
        for _, f in ipairs(sim_allFrames) do
            local e = rawget(f, "entry")
            if e and rawget(f, "dot") and f:IsVisible() then table.insert(out, e.key) end
        end
        return out
    end""")

    def shown():
        return [k.split("-")[0] for _, k in roster().items()]
    check(shown() == ["Anna", "Bob", "Pepsi", "Aaron", "Sleepy"],
          f"Online først, og blandt dem addon-brugere før andre ({shown()})")
    box = g.GuildCraftersRosterSearch
    box.SetText(box, "alch")
    check(shown() == ["Anna"], f"Søgning på \"alch\" finder alchemisten ({shown()})")
    box.SetText(box, "priest")
    check(shown() == ["Pepsi"], f"Søgning på \"priest\" finder en class ({shown()})")
    box.sim_scripts.OnEscapePressed(box)
    check(box.sim_text == "" and len(shown()) == 5, "Esc rydder roster-søgningen")
    m = menu("function(f) local e = rawget(f, 'entry') return e and rawget(f, 'dot') and e.key:find('^Pepsi') end")
    check("Whisper" not in m and "Invite" not in m and "Set role: Auto (current)" in m and "Set as main" not in m,
          f"Egen række: ingen Whisper/Invite, nuværende rolle markeret ({m})")
    m = menu("function(f) local e = rawget(f, 'entry') return e and rawget(f, 'dot') and e.key:find('^Sleepy') end")
    check(m == ["Sleepy", "Whisper"], f"Offline medlem: ingen Invite ({m})")
    m = menu("function(f) local e = rawget(f, 'entry') return e and rawget(f, 'dot') and e.key:find('^Anna') end")
    check(m == ["Anna", "Whisper", "Invite", "Show recipes"], f"Online medlem med addon ({m})")
    t = tip("function(f) local e = rawget(f, 'entry') return e and rawget(f, 'dot') and e.key:find('^Sleepy') end")
    check("Last online: 3 days ago" in t, f"Tooltip på offline medlem viser sidst online ({t})")

    # Item-tooltip: "Guild has" uden en selv.
    t = [_strip(l) for l in me.tooltip(8925)]
    check(any(l == "Guild has: Anna 20" for l in t), f"Tooltip: \"Guild has\" uden ens egen char ({t})")

    # Craft List: crafter på rækken, og en manglende mat, som kan craftes.
    ns.UI.ShowTab(ns.UI, "Craft List")
    w.step(1)
    craft_rows = L.eval("""function()
        local out = {}
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and rawget(f, "toggle") and f:IsVisible() and not item.note then
                out[item.name] = f.guild.sim_text
            end
        end
        return out
    end""")
    cl = {k: _strip(v) for k, v in craft_rows().items()}
    check(cl.get("Flask of the Titans") == "Crafter: Anna", f"Item-rækken viser crafteren ({cl.get('Flask of the Titans')})")
    check(cl.get("Brown Linen Vest") == "Crafter: You +1",
          f"Kan man selv lave det, står der \"You\" (+1 for Bob) ({cl.get('Brown Linen Vest')})")
    check(cl.get("Bolt of Linen Cloth") == "You can craft it",
          f"Manglende mat, man selv kan lave: \"You can craft it\" ({cl.get('Bolt of Linen Cloth')})")
    m = menu("function(f) local i = rawget(f, 'item') return i and i.need and i.name == 'Bolt of Linen Cloth' end")
    check("Add 4x to craft list" in m, f"Højreklik på matten kan lægge den på listen ({m})")
    L.execute("""for _, info in ipairs(sim_menu) do
        if info.text and info.text:find("^Add 4x") then info.func() end
    end""")
    entry, _ = ns.Data.CraftListFind(ns.Data, "i", 2996)
    check(entry is not None and entry.qty == 4, "Bolt of Linen Cloth x4 ligger nu på craft-listen")
    w.step(1)
    cl = {k: _strip(v) for k, v in craft_rows().items()}
    check(cl.get("Bolt of Linen Cloth") == "Crafter: You +1", f"Egen recipe: \"Crafter: You +1\" ({cl.get('Bolt of Linen Cloth')})")

    # Filtre og sortering huskes efter logout/login, og login-linjen kommer kun første gang.
    ns.UI.ShowTab(ns.UI, "Roster")
    click_text("Lvl")
    saved = me.logout()
    again = Client(w, "Pepsi", "PRIEST", 34, profs=[TAIL, dict(ENCH)], talents=(5, 31, 15), saved=saved)
    w.clients[0] = again
    again.login()
    w.step(20)
    f = again.g.GuildCraftersDB.settings.filters
    check(f.crafting.usable is True and f.roster.sortKey == "level", "Flueben og sortering ligger i SavedVariables")
    again.slash("")
    again.ns.UI.ShowTab(again.ns.UI, "Crafting")
    checked = again.L.eval("""function()
        for _, f in ipairs(sim_allFrames) do
            if f.sim_kind == "CheckButton" and rawget(f, "label") and f.label.sim_text == "Usable items" then
                return f:GetChecked()
            end
        end
    end""")()
    check(checked is True, "\"Usable items\" er stadig slået til efter login")
    check(not any("loaded" in p or "installed" in p for p in again.prints),
          f"Login-linjen vises ikke igen ved næste login ({again.prints[:1]})")
    lua_errors(again, anna, bob)


def scenario_test_copy():
    print("\nScenarie 16: testudgaven (GuildCraftersTest) ved siden af den udgivne addon")

    def toc(name):
        return [l.strip() for l in open(os.path.join(ADDON, name), encoding="utf-8")]

    def head(lines, key):
        return next((l for l in lines if l.startswith(f"## {key}:")), None)

    def body(lines):
        return [l for l in lines if l and not l.startswith("#")]

    main, test = toc("GuildCrafters.toc"), toc("GuildCraftersTest.toc")
    check(body(main) == body(test), "GuildCraftersTest.toc lister de samme filer som GuildCrafters.toc")
    for key in ("Interface", "Version"):
        check(head(main, key) == head(test, key),
              f"Samme {key} i begge .toc-filer ({head(main, key)} / {head(test, key)})")
    check(head(test, "SavedVariables") == "## SavedVariables: GuildCraftersTestDB",
          f"Testudgaven gemmer i GuildCraftersTestDB ({head(test, 'SavedVariables')})")
    check(head(test, "X-Curse-Project-ID") is None, "Testudgaven har intet CurseForge-projekt-id")
    # Release notes (CHANGELOG.md, se .pkgmeta) skal være skrevet til den version, der udgives.
    notes = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").readline().strip()
    check(notes == f"# GuildCrafters {toc_version()}", f"CHANGELOG.md starter med den aktuelle version ({notes})")

    # Testudgaven alene: kører som normalt, synkroniserer med den udgivne og gemmer i sin egen global.
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15))
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41), addon="GuildCraftersTest")
    w.clients = [anna, bob]
    anna.login()
    bob.login()
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    w.step(60)
    check(bob.g.GuildCraftersTestDB is not None and bob.g.GuildCraftersDB is None,
          "Testudgaven bruger GuildCraftersTestDB og rører ikke GuildCraftersDB")
    check(bob.recipe_ids(anna.key) == {("i", 13510), ("i", 13446)}, "Testudgaven modtager Annas recipes")
    check(anna.recipe_ids(bob.key) == {("i", 2996), ("i", 2568)}, "Anna modtager testudgavens recipes")

    def titles(client):
        client.slash("")
        w.step(1)
        return client.L.eval("""function()
            local found = {}
            for _, f in ipairs(sim_allFrames) do
                if f.sim_text == "GuildCrafters" or tostring(f.sim_text):find("[TEST]", 1, true) then
                    found[#found + 1] = f.sim_text
                end
            end
            return table.concat(found, ";")
        end""")()

    check("[TEST]" in titles(bob), "Testudgavens vindue hedder \"GuildCrafters [TEST]\"")
    check("[TEST]" not in titles(anna), "Den udgivne addons vindue hedder bare \"GuildCrafters\"")
    lua_errors(anna, bob)
    check("Tailoring" in bob.logout(), "Testudgavens data kan gemmes ved logout")

    # Begge slået til: den udgivne er indlæst først, så testudgaven holder sig helt i ro.
    w = World()
    anna = Client(w, "Anna", "PRIEST", 60, profs=[ALCH], talents=(5, 31, 15))
    both = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41), addon="GuildCraftersTest",
                  also_loaded=("GuildCrafters",))
    w.clients = [anna, both]
    anna.login()
    both.login()
    anna.open_trade("Alchemy")
    both.open_trade("Tailoring")
    w.step(60)
    check(any("Not running" in p and "GuildCrafters is enabled too" in p for p in both.prints),
          f"Begge slået til: testudgaven siger, at den ikke kører ({both.prints[:1]})")
    check(both.g.SlashCmdList.GUILDCRAFTERS is None, "... og tager ikke /gc")
    check(both.g.GuildCraftersTestDB is None, "... og opretter ingen gemte data")
    check(not any(s[1] == "Bob" for s in w.sent), "... og sender ingen addon-beskeder")
    check(anna.cache(both.key) is None or not anna.recipe_ids(both.key),
          "Anna får ingen recipes fra den stille kopi")
    lua_errors(anna, both)


# ----------------------------------------------------------------------
# 0.15: stabilitet. Vennerne kører den udgivne 0.14 (OLD), mens 0.15 testes i samme guild.
# ----------------------------------------------------------------------

DAY = 86400


def _cache_profs(client, key):
    c = client.cache(key)
    return {k: v.rank for k, v in c.profs.items()} if c else {}


def _my_profs(client):
    return sorted(client.db.myChars[client.key].profs.keys())


def _has_icon(client, name):
    return "QuestionMark" not in client.ns.UI.ProfIcon(name)


def _crafters(client, kind, rid):
    ns = client.ns
    return [k.split("-")[0] for _, k in ns.Index.Crafters(ns.Index, kind, rid).items()]


def _rejoin(w, old, **kw):
    """Samme spiller logger ind igen som en ny klient (fx 0.15 efter 0.14) på den gamle plads i guilden."""
    new = _player(w, old.name, old.spec, **kw)
    w.clients[w.clients.index(old)] = new
    return new


def _leave(w, c):
    """Forlader guilden (og er offline): står ikke længere i rosteren."""
    if c.online:
        c.logout()
    c.guild = None
    w.push_roster()


def scenario_old_data():
    print("\nScenarie 17: 0.14-klienter i samme guild, og gemte data i 0.14-format")
    w = World()
    anna = _player(w, "Anna", [ALCH], source=OLD)
    bob = _player(w, "Bob", [TAIL], source=OLD)
    zed = _player(w, "Zed", [ENCH], source=OLD)
    for c in (anna, bob, zed):
        _join(w, c, 2)
    w.step(120)
    check(anna.g.sim_version == "0.14.0" and anna.ns.Sync.IsGone is None,
          f"Klienten fra tagget {OLD} kører den gamle kode (version {anna.g.sim_version})")
    check(not _missing([anna, bob, zed]), f"Tre 0.14-klienter synkroniserer som før ({_missing([anna, bob, zed])})")

    # Bob opdaterer til 0.15 med sine gemte data; Zed har forladt guilden i mellemtiden.
    old_v = bob.db.myChars[bob.key].v.recipes
    saved = bob.logout()
    _leave(w, zed)
    bob = _rejoin(w, bob, saved=saved)
    _join(w, bob, 90)
    me = bob.db.myChars[bob.key]
    check(old_v < 100 and me.v.recipes == old_v, f"Små versionstællere fra 0.14 bevares, når intet er ændret ({old_v} -> {me.v.recipes})")
    check(_my_profs(bob) == ["Tailoring"] and _knows(anna, bob), "Egne professions og recipes er uændrede, og Anna (0.14) kender dem stadig")
    check(_knows(bob, anna), "Cachen af Anna overlever opdateringen")
    c = bob.cache(zed.key)
    check(c is not None and "Zed" not in _crafters(bob, "e", 7418),
          "Zed (ikke længere i rosteren) er skjult i 0.15, men endnu ikke slettet")
    check("Zed" in _crafters(anna, "e", 7418), "... og vises stadig hos Anna på 0.14 (forventet)")

    # En ændring hos Bob får en version, der er højere end alt, 0.14 har set, og når frem.
    bob.g.sim_me.profs[1].recipes[3] = 14047
    bob.open_trade("Tailoring")
    w.step(60)
    check(me.v.recipes > 1_000_000_000, f"Ny version er et tidsstempel ({me.v.recipes})")
    check(("i", 14047) in anna.recipe_ids(bob.key), "0.14-klienten henter ændringen fra 0.15")
    anna.g.sim_me.profs[1].recipes[3] = 2996
    anna.open_trade("Alchemy")
    w.step(60)
    check(("i", 2996) in bob.recipe_ids(anna.key), "0.15-klienten henter en ændring fra 0.14")
    lua_errors(anna, bob)


def scenario_locale():
    print("\nScenarie 18: professions uafhængigt af klientens sprog")
    herb = {"name": "Herbalism", "rank": 150, "max": 225, "recipes": []}
    w = World()
    hans = _player(w, "Hans", [ALCH, ENCH, herb], locale="deDE")
    eve = _player(w, "Eve", [TAIL], source=OLD)                     # engelsk klient på 0.14
    _join(w, hans, 2)
    _join(w, eve, 120)
    check(_my_profs(hans) == ["Alchemy", "Enchanting", "Herbalism"],
          f"Tysk klient gemmer professions under engelske nøgler ({_my_profs(hans)})")
    seen = _cache_profs(eve, hans.key)
    check(seen == {"Alchemy": 300, "Enchanting": 100, "Herbalism": 150}, f"Engelsk 0.14-klient ser dem med rank ({seen})")
    check(all(_has_icon(eve, n) for n in seen), "... og med ikon")
    check(_knows(eve, hans) and _knows(hans, eve), "Recipes går begge veje")
    seen = _cache_profs(hans, eve.key)
    check(seen == {"Tailoring": 75} and _has_icon(hans, "Tailoring"), f"Den tyske klient ser den engelske med ikon ({seen})")
    lua_errors(hans, eve)

    # Tysk klient på 0.14: nøglerne er tyske. En engelsk 0.15-klient oversætter dem, den kender, og
    # sender dem uændret videre (relay), mens ejeren er offline.
    w = World()
    karl = _player(w, "Karl", [ALCH, herb], source=OLD, locale="deDE")
    amy = _player(w, "Amy", [TAIL])
    _join(w, karl, 2)
    _join(w, amy, 120)
    check(_my_profs(karl) == ["Alchemie", "Kräuterkunde"], f"0.14 på tysk gemmer tyske navne ({_my_profs(karl)})")
    seen = _cache_profs(amy, karl.key)
    check(seen == {"Alchemy": 300, "Herbalism": 150} and _knows(amy, karl),
          f"0.15 oversætter modtagne tyske navne og har recipes under dem ({seen})")
    saved = karl.logout()
    w.step(5)
    olaf = _player(w, "Olaf", [ENCH], source=OLD)
    _join(w, olaf, 120)
    seen = _cache_profs(olaf, karl.key)
    check(seen == {"Alchemie": 300, "Kräuterkunde": 150} and _knows(olaf, karl),
          f"Relay fra 0.15 giver ejerens egne navne videre til en 0.14-klient ({seen})")

    # Karl opdaterer til 0.15: hans egne nøgler migreres, og de andre får de engelske navne.
    karl = _rejoin(w, karl, saved=saved, locale="deDE")
    _join(w, karl, 120)
    check(_my_profs(karl) == ["Alchemy", "Herbalism"] and _knows(amy, karl),
          f"Egne tyske nøgler migreres til engelske, og recipes følger med ({_my_profs(karl)})")
    seen = _cache_profs(olaf, karl.key)
    check(seen == {"Alchemy": 300, "Herbalism": 150} and _knows(olaf, karl),
          f"0.14-klienten har nu de engelske navne og ingen dubletter ({seen})")
    check(_cache_profs(karl, amy.key) == {"Tailoring": 75}, "Cachen hos den opdaterede klient er intakt")
    lua_errors(karl, amy, olaf)

    # Et sprog, addonen ikke har en tabel for: opslaget via spellnavne finder alt undtagen Herbalism,
    # som så vises under klientens eget navn (som før 0.15).
    w = World()
    xavi = _player(w, "Xavi", [ALCH, herb], locale="xxXX")
    _join(w, xavi, 20)
    check(_my_profs(xavi) == ["Alchemy", "Herbalism~xx"], f"Ukendt sprog: spellnavne giver nøglen ({_my_profs(xavi)})")
    lua_errors(xavi)

    # Mainline: professionens ID giver nøglen, uanset navn.
    w = World()
    mia = _player(w, "Mia", [ALCH, ENCH, herb], locale="xxXX", flavor="mainline")
    ben = _player(w, "Ben", [TAIL], flavor="mainline")
    _join(w, mia, 2)
    _join(w, ben, 120)
    check(_my_profs(mia) == ["Alchemy", "Enchanting", "Herbalism"] and _knows(ben, mia),
          f"Mainline bruger professions-ID'er ({_my_profs(mia)})")
    lua_errors(mia, ben)


def scenario_versions():
    print("\nScenarie 19: versioner overlever tomme gemte data (geninstallation, ny pc, testudgaven)")
    w = World()
    anna = _player(w, "Anna", [ALCH], source=OLD)
    bob = _player(w, "Bob", [TAIL], source=OLD)
    _join(w, anna, 2)
    _join(w, bob, 60)
    # Anna har ændret meget gennem tiden: høje tællere, som Bob har i cachen.
    me = anna.db.myChars[anna.key]
    me.v.recipes, me.v.info = 57, 80
    anna.slash("role tank")
    w.step(60)
    check(bob.cache(anna.key).dataV.recipes == 57, "Bob (0.14) har Annas recipes i version 57")

    # Anna geninstallerer (ingen gemte data) og har lært en ny recipe siden.
    anna.logout()
    w.step(5)
    more = dict(ALCH, recipes=[13510, 13446, 2996])
    anna = _rejoin(w, anna)
    anna.spec = [more]
    anna.g.sim_me.profs[1].recipes[3] = 2996
    _join(w, anna, 90)
    v = anna.db.myChars[anna.key].v
    check(v.recipes > 57 and v.info > 81, f"Efter geninstallation er versionerne højere end de gamle ({v.recipes})")
    check(_knows(bob, anna), "Bob henter de nye data, selvom Annas tællere startede forfra")
    check(bob.cache(anna.key).addonVer == toc_version(), "... og ser hendes nye addon-version")
    check(_knows(anna, bob), "Anna har Bobs data igen")
    lua_errors(anna, bob)


def scenario_cleanup():
    print("\nScenarie 20: automatisk oprydning, kun lokalt")
    herb = {"name": "Herbalism", "rank": 150, "max": 225, "recipes": []}

    def gone_mark(client, key):
        c = client.cache(key)
        return c.gone if c else None

    # Et medlem forlader guilden; en 0.14-klient bliver ved med at annoncere og relaye det.
    w = World()
    old = _player(w, "Gammel", [ALCH], source=OLD)
    ny = _player(w, "Ny", [TAIL])
    zed = _player(w, "Zed", [ENCH], source=OLD)
    yan = _player(w, "Yan", [ALCH], source=OLD)
    for c in (old, ny, zed, yan):
        _join(w, c, 2)
    w.step(120)
    check(_knows(ny, zed) and "Zed" in _crafters(ny, "e", 7418), "Før: Ny kender Zeds recipes")
    _leave(w, zed)
    _leave(w, yan)
    w.step(5)
    check(not ny.ns.Sync.IsGone(ny.ns.Sync, zed.key) and "Zed" in _crafters(ny, "e", 7418),
          "Zed sendte en HELLO for lidt siden: han regnes stadig for medlem (rosteren kan være bagud)")
    w.step(1000)
    w.push_roster()
    check(ny.ns.Sync.IsGone(ny.ns.Sync, zed.key) and "Zed" not in _crafters(ny, "e", 7418),
          "Et kvarter efter hans sidste HELLO, og stadig ikke i rosteren: skjult")
    check(ny.cache(zed.key) is not None, "... men data slettes ikke endnu")
    first = gone_mark(ny, zed.key)
    check(first is not None, "Fraværet får et tidsstempel første gang, det ses med komplet roster")

    # En ny 0.15-klient logger ind: 0.14-klienten annoncerer Zed (INVR), men ingen 0.15 beder om ham.
    cara = _player(w, "Cara", [TAIL])
    _join(w, cara, 120)
    check(cara.cache(zed.key) is None and _knows(cara, old), "Ny 0.15-klient henter ikke den, der er gået, fra 0.14-relay")
    olga = _player(w, "Olga", [TAIL], source=OLD)
    _join(w, olga, 120)
    check(olga.cache(zed.key) is not None, "En 0.14-klient henter ham stadig fra en anden 0.14 (forventet)")
    sent_by_ny = len([m for m in w.sent if m[1] == "Ny"])

    # Yan kommer tilbage efter 3 dage: mærket fjernes, og intet er tabt.
    w.epoch += 3 * DAY
    yan.guild = GUILD
    w.step(300)
    w.push_roster()
    check(gone_mark(ny, yan.key) is None and "Yan" in _crafters(ny, "i", 13510), "Tilbage inden 7 dage: mærket fjernes, data er der stadig")
    check(gone_mark(ny, zed.key) == first and ny.cache(zed.key) is not None, "Zed er stadig kun mærket efter 3 dage")

    # Efter 7 dage slettes Zed lokalt, og han kommer ikke tilbage via 0.14-klienternes sync.
    w.epoch += 4 * DAY + 60
    w.step(300)
    w.push_roster()
    check(ny.cache(zed.key) is None, "Efter 7 dage er Zed slettet lokalt")
    dora = _player(w, "Dora", [TAIL], source=OLD)       # et login får 0.14-klienterne til at annoncere igen
    _join(w, dora, 120)
    check(ny.cache(zed.key) is None and cara.cache(zed.key) is None, "... og kommer ikke tilbage, selvom 0.14 stadig annoncerer ham")
    check(old.cache(zed.key) is not None, "0.14-klienten har ham stadig (der sendes ingen sletning)")
    lua_errors(old, ny, cara)

    # Login før rosteren er indlæst, og en roster, der kun viser online-medlemmer: ingen må skjules.
    saved = ny.logout()
    for mode in ("empty", "online", "online_total"):
        w.epoch += 8 * DAY
        ny = _rejoin(w, ny, saved=saved)
        ny.roster_mode = mode
        _join(w, ny, 30)
        w.step(300)
        w.push_roster()
        check(not ny.ns.Sync.RosterComplete(ny.ns.Sync), f"Roster \"{mode}\": regnes ikke for komplet")
        check(gone_mark(ny, yan.key) is None and "Yan" in _crafters(ny, "i", 13510),
              f"Roster \"{mode}\": offline medlem er hverken skjult eller mærket")
        ny.roster_mode = "full"
        ny.set_roster()
        check(ny.ns.Sync.RosterComplete(ny.ns.Sync) and "Yan" in _crafters(ny, "i", 13510),
              f"Roster \"{mode}\" -> fuld: komplet, og Yan er der stadig")
        lua_errors(ny)
        saved = ny.logout()

    # To ugers pause: A er stadig med (ikke set længe), B var mærket før pausen, C går i pausen.
    w = World()
    ny = _player(w, "Ny", [TAIL])
    a = _player(w, "Aase", [ALCH], source=OLD)
    b = _player(w, "Birk", [ENCH], source=OLD)
    c = _player(w, "Carl", [ALCH], source=OLD)
    for x in (ny, a, b, c):
        _join(w, x, 2)
    w.step(120)
    for x in (a, b, c):
        x.logout()
    _leave(w, b)
    w.step(1000)
    w.push_roster()
    check(gone_mark(ny, b.key) is not None, "Birk er mærket før pausen")
    saved = ny.logout()
    w.epoch += 14 * DAY
    c.guild = None
    ny = _rejoin(w, ny, saved=saved)
    _join(w, ny, 30)
    check(ny.cache(b.key) is not None, "Lige efter login ryddes der ikke op (rosteren skal falde til ro)")
    w.step(40)
    check(ny.cache(a.key) is not None and gone_mark(ny, a.key) is None and "Aase" in _crafters(ny, "i", 13510),
          "To ugers pause: et medlem, der stadig er med, røres ikke (selvom det er længe siden, det blev set)")
    check(ny.cache(b.key) is None, "Den, der var mærket før pausen, er slettet ved login")
    check(ny.cache(c.key) is not None and gone_mark(ny, c.key) is not None and "Carl" not in _crafters(ny, "i", 13510),
          "Den, der gik i pausen, er skjult og mærket, men ikke slettet")
    lua_errors(ny)

    # Droppet profession: kun når Skills-listen er komplet.
    w = World()
    jeg = _player(w, "Jeg", [TAIL, herb])
    ven = _player(w, "Ven", [ALCH], source=OLD)
    jeg.g.sim_skillsLoaded = False              # listen er tom lige efter login
    _join(w, jeg, 2)
    jeg.g.sim_skillsLoaded = True
    _join(w, ven, 60)
    check(_my_profs(jeg) == ["Herbalism", "Tailoring"], f"Tom Skills-liste lige efter login dropper intet ({_my_profs(jeg)})")
    jeg.g.sim_skillsCollapsed = True            # lukket overskrift skjuler professionerne
    jeg.g.sim_fire("SKILL_LINES_CHANGED")
    w.step(10)
    check(_my_profs(jeg) == ["Herbalism", "Tailoring"] and jeg.db.myChars[jeg.key].dropped is None,
          "Lukket overskrift i Skills: intet regnes for droppet")
    jeg.g.sim_skillsCollapsed = False
    jeg.L.execute("table.remove(sim_me.profs, 1)")      # Tailoring droppes
    jeg.g.sim_fire("SKILL_LINES_CHANGED")
    w.step(60)
    me = jeg.db.myChars[jeg.key]
    check(_my_profs(jeg) == ["Herbalism"] and me.dropped is not None and me.dropped.Tailoring is not None,
          "Droppet profession: skjult og mærket med det samme")
    check(any("Tailoring is no longer on this character" in p for p in jeg.prints), "... og det står i chatten")
    check(_cache_profs(ven, jeg.key) == {"Herbalism": 150} and not ven.recipe_ids(jeg.key),
          f"Vennen (0.14) ser den ikke længere ({_cache_profs(ven, jeg.key)})")
    # Lært igen inden 7 dage: recipes er der stadig uden et nyt scan.
    w.epoch += 3 * DAY
    jeg.L.execute("table.insert(sim_me.profs, 1, { name = 'Tailoring', rank = 75, max = 75, recipes = {} })")
    jeg.g.sim_fire("SKILL_LINES_CHANGED")
    w.step(60)
    check(_my_profs(jeg) == ["Herbalism", "Tailoring"] and me.dropped is None and _knows(ven, jeg),
          "Dukker den op igen inden 7 dage, er recipes der stadig, også hos vennen")
    jeg.L.execute("table.remove(sim_me.profs, 1)")
    jeg.g.sim_fire("SKILL_LINES_CHANGED")
    w.step(10)
    w.epoch += 7 * DAY + 60
    jeg.g.sim_fire("SKILL_LINES_CHANGED")
    check(me.dropped is None and _my_profs(jeg) == ["Herbalism"], "Efter 7 dage er den droppede profession slettet lokalt")
    jeg.slash("forget herbalism")
    check(_my_profs(jeg) == [], "/gc forget virker stadig")
    lua_errors(jeg, ven)


def scenario_combat():
    print("\nScenarie 21: sync holder pause i kamp")
    w = World()
    ejer = _player(w, "Ejer", [ALCH])
    ven = _player(w, "Ven", [TAIL], source=OLD)
    _join(w, ejer, 2)
    _join(w, ven, 90)
    check(not _missing([ejer, ven]), "Før kampen: begge er synkroniseret")
    ejer.ns.debugComm = True

    def sent_by(name, since):
        return [m for m in w.sent if m[1] == name and m[0] > since]

    # Ejer lærer en recipe; hans HELLO når lige ud, før han går i kamp. Vennens REQ kommer midt i kampen.
    ejer.g.sim_me.profs[1].recipes[3] = 2996
    ejer.spec[0]["recipes"] = [13510, 13446, 2996]
    ejer.open_trade("Alchemy")
    before = len(sent_by("Ejer", 0))
    while len(sent_by("Ejer", 0)) == before:
        w.step(0.1)
    ejer.combat(True)
    start = w.now
    status = ejer.ns.Sync.StatusText(ejer.ns.Sync)
    check(status == "Sync paused (in combat)", f"Statuslinjen siger, at sync holder pause ({status})")
    ven.g.sim_me.profs[1].recipes[3] = 14047       # vennen ændrer også noget imens
    ven.spec[0]["recipes"] = [2996, 2568, 14047]
    ven.open_trade("Tailoring")
    w.step(60)
    ejer.slash("sync")
    check("You are in combat" in ejer.prints[-1], f"/gc sync i kamp venter ({ejer.prints[-1]})")
    cara = _player(w, "Cara", [ENCH])              # en ny logger ind og spørger alle (HELLO med q)
    _join(w, cara, 0)
    w.step(240)
    check(any(m[1] == "Ven" for m in w.sent if m[0] > start) and not _knows(ven, ejer),
          "I kamp i 5 minutter: vennen har spurgt, men ikke fået svar")
    check(len(sent_by("Ejer", start)) == 0, f"Ejer sender intet i kamp ({len(sent_by('Ejer', start))} beskeder)")
    check(not _knows(ejer, ven), "... og behandler ikke det, han modtager")
    check(not any("did not come back" in p or "not getting through" in p for p in ejer.prints)
          and not ejer.ns.Comm.guildBlocked,
          "Ekkoet af hans egen besked blev set i kampen: reserve-transporten er ikke slået til")

    ejer.combat(False)
    w.step(20)
    check(_knows(ven, ejer), "Kort efter kampen har vennen den nye recipe (uden at vente på hjerteslaget)")
    check(_knows(ejer, ven) and _knows(ejer, cara), "... og ejer har hentet det, han gik glip af")
    check(_knows(cara, ejer), "Den nye, der spurgte under kampen, har fået svar")
    check(not ejer.ns.Comm.guildBlocked and ejer.ns.Sync.StatusText(ejer.ns.Sync) != "Sync paused (in combat)",
          "Pausen er slut, og reserve-transporten er stadig slået fra")
    lua_errors(ejer, ven, cara)

    # Rækkefølgen efter kampen. En HELLO, der blev køet i kampen, må ikke gå ud EFTER en nyere: alle
    # modtagere gemmer den seneste HELLO, de hører, så den forældede ville vinde.
    ejer.combat(True)
    ejer.slash("role tank")
    w.step(12)                                      # HELLO med TANK ligger nu i køen
    ejer.db.myChars[ejer.key].roleOverride = "HEALER"   # ændret igen (uden at planlægge endnu en HELLO)
    ejer.combat(False)
    ejer.ns.Sync.SendHello(ejer.ns.Sync, False)     # en ny HELLO lige efter kampen, før køen er sendt
    w.step(8)
    roles = (ven.cache(ejer.key).role, cara.cache(ejer.key).role)
    check(roles == ("HEALER", "HEALER"), f"Efter kampen vinder den nyeste HELLO, ikke den fra køen ({roles})")
    w.step(15)

    # Det samme den anden vej: mens de gemte beskeder behandles (én pr. 0,1 s), skal nye bag i køen.
    ejer.combat(True)
    ser = ejer.L.eval('(LibStub("AceSerializer-3.0"))')
    for i in range(150):
        text = ser.Serialize(ser, ejer.L.table_from({"t": "INVR", "p": 2, "l": ejer.L.table(), "x": i}))
        ejer.g.sim_deliver("GCRAFT", text, "GUILD", ven.key)
    ven.slash("role tank")
    w.step(15)                                      # vennens HELLO med TANK ligger sidst i køen
    ven.slash("role dps")
    ejer.combat(False)
    ven.ns.Sync.SendHello(ven.ns.Sync, False)       # hans nye HELLO kommer, mens køen tømmes
    w.step(40)
    check(ejer.cache(ven.key).role == "DPS",
          f"Beskeder modtaget, mens køen tømmes, behandles efter de gemte ({ejer.cache(ven.key).role})")
    lua_errors(ejer, ven, cara)

    # En fejl i én gemt besked må ikke stoppe resten af køen (hverken nu eller i næste kamp).
    ejer.L.eval("function(ns) ns.Comm:Handle('BOOM', function() error('boom') end) end")(ejer.ns)
    for role in ("healer", "tank"):
        ejer.combat(True)
        ejer.g.sim_deliver("GCRAFT", ser.Serialize(ser, ejer.L.table_from({"t": "BOOM", "p": 2})), "GUILD", ven.key)
        ven.slash("role " + role)
        w.step(15)
        ejer.combat(False)
        w.step(10)
    errs = [e for _, e in ejer.g.sim_errors.items()]
    check(len(errs) == 2 and all("boom" in e for e in errs) and ejer.cache(ven.key).role == "TANK",
          f"En fejl i en gemt besked stopper ikke køen ({len(errs)} fejl, rolle {ejer.cache(ven.key).role})")
    ejer.L.execute("sim_errors = {}")

    # Åbent vindue: det opdateres ikke af sig selv i kamp, men lige efter.
    ejer.slash("")
    ejer.ns.UI.ShowTab(ejer.ns.UI, "Crafting")
    w.step(3)
    L = ejer.L
    L.execute("""sim_refreshes = 0
        local frame = GuildCraftersCraftingSearch:GetParent()
        for _, f in ipairs(sim_allFrames) do
            if f.sim_parent == frame and f.sim_kind == "FontString" then
                local set = f.SetText
                rawset(f, "SetText", function(self, t) sim_refreshes = sim_refreshes + 1 return set(self, t) end)
            end
        end""")
    ejer.combat(True)
    ven.slash("role healer")
    w.step(30)
    check(L.eval("sim_refreshes") == 0, f"Vinduet opdateres ikke af sig selv i kamp ({L.eval('sim_refreshes')})")
    ejer.combat(False)
    w.step(10)
    check(L.eval("sim_refreshes") > 0 and ejer.cache(ven.key).role == "HEALER", "... men lige efter kampen")
    lua_errors(ejer, ven)

    # Mainline: klientens lockdown-funktioner må ikke styre pausen. Set i Retail 12.1.0: en af dem
    # svarer true uden for kamp; da de talte som "i kamp", stod sync stille for evigt, Crafting-fanen
    # var tom, og rundturen gav 8 fejl.
    w = World()
    mia = _player(w, "Mia", [ALCH], flavor="mainline")
    ben = _player(w, "Ben", [TAIL], flavor="mainline")
    mia.g.sim_lockdown = True               # fra start, som i Retail
    _join(w, mia, 2)
    _join(w, ben, 90)
    check(_knows(mia, ben) and _knows(ben, mia), "Mainline med lockdown-funktioner, der svarer true: sync kører")
    status = mia.ns.Sync.StatusText(mia.ns.Sync)
    check(not mia.ns.Comm.paused and "paused" not in status, f"... og statuslinjen siger ikke pause ({status})")
    mia.slash("role tank")
    w.step(20)
    check(ben.cache(mia.key).role == "TANK", "... og ændringer sendes med det samme")
    mia.slash("")                           # vinduet åbnes (indekset bygges), derefter kommer nye data
    mia.ns.UI.ShowTab(mia.ns.UI, "Crafting")
    w.step(3)
    mia.prints.clear()
    mia.slash("debug tour")
    w.step(70)
    report = mia.db.debugTour
    errors = [f"{e.step}: {e.msg}" for _, e in report.errors.items()] if report else ["ingen rapport"]
    check(not errors, "... og rundturen finder recipes i Crafting (0 fejl)" + (f" ({errors[0]})" if errors else ""))
    mia.slash("debug ping")
    w.step(6)
    line = next((p for p in mia.prints if "Lockdown:" in p), "")
    check("combat=false" in line and "InChatMessagingLockdown=true" in line and "sync paused=false" in line,
          f"/gc debug ping viser, hvad klienten svarer ({line})")
    mia.combat(True)                        # rigtig kamp pauser stadig
    check(mia.ns.Sync.StatusText(mia.ns.Sync) == "Sync paused (in combat)", "Rigtig kamp pauser stadig på Mainline")
    mia.combat(False)
    lua_errors(mia, ben)


def scenario_status():
    print("\nScenarie 22: /gc tooltip, /gc sync og statuslinjen")
    w = World()
    anna = _player(w, "Anna", [ALCH], source=OLD)
    bob = _player(w, "Bob", [TAIL])
    _join(w, anna, 2)
    _join(w, bob, 90)
    ns, L, g = bob.ns, bob.L, bob.g

    # /gc tooltip off: linjerne forsvinder fra spillets tooltips, men ikke fra addonens eget vindue.
    check(any("Crafted by" in l for l in bob.tooltip(13510)), "Standard: \"Crafted by\" på item-tooltips")
    bob.slash("tooltip off")
    check(not any("Crafted by" in l or "Guild has" in l for l in bob.tooltip(13510)), "/gc tooltip off fjerner linjerne")
    check(bob.db.settings.tooltip is False, "... og valget gemmes")
    bob.slash("")
    ns.UI.ShowTab(ns.UI, "Crafting")
    w.step(3)
    lines = L.eval("""function()
        GameTooltip.sim_lines = {}
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.keys and item.name == "Flask of the Titans" and f:IsVisible() and f.sim_scripts.OnEnter then
                f.sim_scripts.OnEnter(f)
                break
            end
        end
        return GameTooltip.sim_lines
    end""")()
    check(any("Crafted by" in l for _, l in lines.items()), "I addonens eget vindue står \"Crafted by\" der stadig")
    bob.slash("tooltip")
    check("are off" in bob.prints[-1] and "/gc tooltip on|off" in bob.prints[-1], f"/gc tooltip viser valget ({bob.prints[-1]})")
    bob.slash("tooltip on")
    check(any("Crafted by" in l for l in bob.tooltip(13510)), "/gc tooltip on slår dem til igen")

    # Statuslinjen til højre i fodlinjen.
    # Teksten, som den står i vinduet (opdateres af sig selv hvert 15. sekund og ved ændringer).
    def status_shown():
        return L.eval("""function()
            for _, f in ipairs(sim_allFrames) do
                local text = rawget(f, "text")
                if f.sim_kind == "Button" and f.sim_parent == GuildCraftersFrame and type(text) == "table"
                    and f:IsVisible() then
                    return text.sim_text
                end
            end
        end""")() or "(ingen statuslinje)"

    anna.slash("role tank")                 # en besked fra Anna: noget at høre fra hende lige nu
    w.step(20)
    check(status_shown() == "Synced just now · 1 with addon", f"Statuslinjen i vinduet ({status_shown()})")
    w.step(220)
    check(re.fullmatch(r"Synced [3-5] min ago · 1 with addon", status_shown()), f"... følger med tiden ({status_shown()})")
    tip = [l for _, l in ns.Sync.StatusLines(ns.Sync).items()]
    check(re.fullmatch(r"Last update: [3-5] min ago \(from Anna\)", tip[0])
          and tip[1:] == ["1 online with GuildCrafters, 1 known", "Type /gc sync to ask the guild now"],
          f"Tooltippen på statuslinjen ({tip})")

    # /gc sync: Bobs cache er forældet (som efter en tabt besked); et manuelt sync henter det med det samme.
    c = bob.cache(anna.key)
    c.dataV.recipes = 0
    c.profs.Alchemy["items"] = L.table()
    check(not _knows(bob, anna), "Før /gc sync mangler Bob Annas recipes")
    bob.prints.clear()
    bob.slash("sync")
    check(bob.prints[-1].endswith("Asking the guild for updates..."), f"/gc sync siger, at der spørges ({bob.prints[-1]})")
    check(status_shown() == "Syncing...", f"Statuslinjen: \"Syncing...\" ({status_shown()})")
    bob.slash("sync")
    check("Just asked. Try again in" in bob.prints[-1], f"To gange i træk: vent lidt ({bob.prints[-1]})")
    w.step(25)
    check(_knows(bob, anna), "Bob har Annas recipes igen")
    done = next((p for p in bob.prints if "Sync done" in p), "")
    check(done.endswith("Sync done: 1 online with the addon, 1 update."), f"Resultatet står i chatten ({done})")
    w.step(15)
    check(status_shown() == "Synced just now · 1 with addon", f"Bagefter: tilbage til normal ({status_shown()})")
    hellos = len([m for m in w.sent if m[1] == "Bob"])
    for _ in range(5):
        bob.slash("sync")
        w.step(1)
    check(len([m for m in w.sent if m[1] == "Bob"]) - hellos <= 1, "Gentagne /gc sync sender ikke en HELLO hver gang")

    w.step(30)
    anna.logout()
    w.step(5)
    check(status_shown() == "Nobody else online with the addon", f"Ingen andre online ({status_shown()})")
    bob.prints.clear()
    bob.slash("help")
    check(any("/gc sync" in p for p in bob.prints) and any("/gc tooltip on|off" in p for p in bob.prints),
          "/gc help nævner sync og tooltip")
    lua_errors(anna, bob)

    w = World()
    solo = Client(w, "Solo", "ROGUE", 12, guild=None, profs=[TAIL])
    w.clients = [solo]
    solo.login()
    solo.slash("")
    solo.slash("sync")
    check("not in a guild" in solo.prints[-1] and solo.ns.Sync.StatusText(solo.ns.Sync) == "",
          f"Uden guild: /gc sync siger det, og statuslinjen er tom ({solo.prints[-1]})")
    lua_errors(solo)


def scenario_review():
    print("\nScenarie 23: sikringer fundet i review af 0.15")
    herb = {"name": "Herbalism", "rank": 150, "max": 225, "recipes": []}

    # Alene online, og rosteren tæller kun online-medlemmer: det er ikke en komplet roster.
    w = World()
    ny = _player(w, "Ny", [TAIL])
    aase = _player(w, "Aase", [ALCH], source=OLD)
    _join(w, ny, 2)
    _join(w, aase, 90)
    saved = ny.logout()
    aase.logout()
    w.epoch += 8 * DAY
    for _ in range(2):                              # to logins med 8 dage imellem: intet må slettes
        ny = _rejoin(w, ny, saved=saved)
        ny.roster_mode = "online_total"
        _join(w, ny, 400)
        w.push_roster()
        c = ny.cache(aase.key)
        check(not ny.ns.Sync.RosterComplete(ny.ns.Sync) and c is not None and c.gone is None
              and "Aase" in _crafters(ny, "i", 13510), "Alene online i en roster, der kun tæller online: ingen skjules eller mærkes")
        saved = ny.logout()
        w.epoch += 8 * DAY
    lua_errors(ny)

    # Mangler over halvdelen af dem, vi kender, på én gang, er det rosteren, der er noget galt med.
    w = World()
    ny = _player(w, "Ny", [TAIL])
    others = [_player(w, n, [ALCH], source=OLD) for n in ("Ask", "Bo", "Cai", "Dan", "Eli")]
    _join(w, ny, 2)
    for o in others:
        _join(w, o, 2)
    w.step(120)
    for o in others[:3]:
        _leave(w, o)
    w.step(1000)
    w.push_roster()
    check(not ny.ns.Sync.RosterComplete(ny.ns.Sync) and ny.cache(others[0].key).gone is None
          and "Ask" in _crafters(ny, "i", 13510), "3 af 5 kendte mangler på én gang: der konkluderes intet")
    others[2].guild = GUILD                         # én af dem er der alligevel: nu mangler 2 af 5
    w.push_roster()
    check(ny.ns.Sync.RosterComplete(ny.ns.Sync) and "Ask" not in _crafters(ny, "i", 13510)
          and "Cai" in _crafters(ny, "i", 13510), "2 af 5 mangler: de to skjules som normalt")
    lua_errors(ny)

    # Nyt medlem, som klientens kopi af rosteren ikke har med endnu: hun sender på guild-kanalen, så
    # hun er med, og hendes data skal ikke afvises.
    w = World()
    ny = _player(w, "Ny", [TAIL])
    bo = _player(w, "Bo", [ENCH], source=OLD)
    _join(w, ny, 2)
    _join(w, bo, 60)
    ny.roster_skip = {"Kim"}
    kim = _player(w, "Kim", [ALCH])
    _join(w, kim, 120)
    check(ny.ns.Sync.RosterComplete(ny.ns.Sync) and _knows(ny, kim) and "Kim" in _crafters(ny, "i", 13510),
          "Nyt medlem, der mangler i rosteren, men sender HELLO: vises, og hendes recipes gemmes")
    lua_errors(ny, kim)

    # Info uden en profession, der havde recipes (fx en forældet HELLO): recipes hentes igen, når
    # professionen er der igen, i stedet for at stå tom.
    c = ny.cache(kim.key)
    ny.L.eval("""function(ns, key)
        ns.Data:ApplyPayload(key, "info", 1, { class = "MAGE", level = 60, profs = {} })
    end""")(ny.ns, kim.key)
    check(not _knows(ny, kim) and c.dataV.recipes == 0, "Info uden professionen: recipes regnes ikke længere for hentet")
    kim.ns.Sync.SendHello(kim.ns.Sync, False)
    w.step(20)
    check(_knows(ny, kim), "... og hentes igen ved hendes næste HELLO")

    # To navne for samme profession i én payload (ejeren har skiftet klientsprog): de lægges sammen.
    n = ny.L.eval("""function(ns, key)
        ns.Data:ApplyPayload(key, "recipes", 2000000000,
            { p = { Alchemy = { i = { 13510, 13446 }, e = {} }, Alchemie = { i = { 2996 }, e = {} } } })
        local n = 0
        for _ in pairs(ns.Data:GetChar(key).profs.Alchemy.items) do n = n + 1 end
        return n
    end""")(ny.ns, kim.key)
    check(n == 3, f"\"Alchemy\" og \"Alchemie\" i samme payload giver alle 3 recipes ({n})")
    lua_errors(ny, kim)

    # Mainline: en tom liste fra GetProfessions (ikke indlæst endnu) er ikke "alt er droppet".
    w = World()
    mia = _player(w, "Mia", [ALCH, herb], flavor="mainline")
    _join(w, mia, 20)
    mia.L.execute("sim_kept = sim_me.profs sim_me.profs = {}")
    mia.g.sim_fire("SKILL_LINES_CHANGED")
    w.step(5)
    check(_my_profs(mia) == ["Alchemy", "Herbalism"] and mia.db.myChars[mia.key].dropped is None,
          "Mainline: tom professionsliste dropper intet")
    mia.L.execute("sim_me.profs = sim_kept")
    lua_errors(mia)


def scenario_ux2():
    print("\nScenarie 24: UX-runde 0.16 - har/skal bruge, Mats som Crafting, mindre støj, ranks")
    # Tailoring med en ekstra (opdigtet) recipe, der også bruger Linen Cloth, så to items deler en mat.
    tail = {"name": "Tailoring", "rank": 75, "max": 75, "recipes": [2996, 2568, 14047],
            "reagents": {2996: [2589, 2], 2568: [2996, 2], 14047: [2589, 3]}}
    w = World()
    me = Client(w, "Pepsi", "PRIEST", 34, profs=[tail, dict(ENCH)], talents=(5, 31, 15),
                bags={0: [(2589, 4), (8925, 1)]})
    anna = Client(w, "Anna", "DRUID", 60, profs=[ALCH], talents=(5, 31, 15),
                  bags={0: [(13468, 3), (8925, 20), (10620, 5)]})
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41), bags={0: [(2589, 60)]})
    w.clients = [me, anna, bob]
    for c in (me, anna, bob):
        c.login()
    me.open_trade("Tailoring")
    me.open_craft("Enchanting")
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    anna.slash("mats on")
    bob.slash("mats on")
    w.step(200)
    ns, L, g = me.ns, me.L, me.g

    # --- Mindre støj: reagens-navne i tooltippen, ingen chat-linje pr. klik, Lvl-kolonnen ---
    me.slash("")
    ns.UI.ShowTab(ns.UI, "Crafting")
    hover = L.eval("""function(name)
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.keys and item.name == name and rawget(f, "crafters") and f:IsVisible() then
                f.sim_scripts.OnEnter(f)
                return true
            end
        end
    end""")
    tip = lambda: [_strip(l) for _, l in g.GameTooltip.sim_lines.items()]
    w.step(1.5)                                 # rækkerne er der; reagensernes navne er på vej fra serveren
    hover("Flask of the Titans")
    early = tip()
    check(any("Loading" in l for l in early), f"(forudsætning) lige efter åbning mangler reagens-navnene ({early[-6:-3]})")
    w.step(3)                                   # de kommer, mens tooltippen er fremme: den vises igen
    lines = tip()
    check(any("1x Black Lotus" in l for l in lines) and any("1x Crystal Vial" in l for l in lines)
          and not any("Loading" in l for l in lines),
          f"Tooltippen opdateres, når reagens-navnene kommer ({lines[-6:-3]})")
    hover("Bolt of Linen Cloth")                # navnene blev bestilt, da rækken blev vist
    lines = tip()
    check(any("2x Linen Cloth" in l for l in lines) and not any("Loading" in l for l in lines),
          f"Reagens-navne er klar ved første hover, ikke \"Loading...\" ({lines[-6:-3]})")

    me.prints.clear()
    plus = L.eval("""function(name)
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.keys and item.name == name and rawget(f, "crafters") and f:IsVisible() then
                f.add.sim_scripts.OnClick(f.add)
                return f.onList.sim_text
            end
        end
    end""")
    plus("Bolt of Linen Cloth")
    plus("Runecloth")
    entry, _ = ns.Data.CraftListFind(ns.Data, "i", 2996)
    check(entry is not None and entry.qty == 1 and not any("craft list" in p for p in me.prints),
          f"+ lægger på listen uden en linje i chatten ({me.prints})")
    # Zebra-striber: kun på recipe-rækker, og kun hver anden.
    wrong, striped = L.eval("""function()
        local wrong, striped = 0, 0
        for _, f in ipairs(sim_allFrames) do
            local stripe = rawget(f, "stripe")
            if stripe and f:IsVisible() then
                local want = rawget(f, "item") ~= nil and f.index % 2 == 0
                if stripe:IsShown() ~= want then wrong = wrong + 1 end
                if stripe:IsShown() then striped = striped + 1 end
            end
        end
        return wrong, striped
    end""")()
    check(wrong == 0 and striped > 0, f"Hver anden recipe-række har en stribe ({striped} striber, {wrong} forkerte)")
    w.step(1)
    on_list = L.eval("""function(name)
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.keys and item.name == name and rawget(f, "crafters") and f:IsVisible() then
                return f.onList.sim_text
            end
        end
    end""")
    check(_strip(on_list("Bolt of Linen Cloth")) == "x1", f"Rækken viser selv, at den står på listen ({on_list('Bolt of Linen Cloth')})")

    header_shown = L.eval("""function(label)
        for _, f in ipairs(sim_allFrames) do
            local text = rawget(f, "text")
            if type(text) == "table" and text.sim_text == label and rawget(f, "arrow") and f:IsVisible() then return true end
        end
        return false
    end""")
    click_cat = L.eval("""function(kind, name)
        for _, f in ipairs(sim_allFrames) do
            local e = rawget(f, "entry")
            if e and e.type == kind and (not name or e.name == name) and f:IsVisible() then
                f.sim_scripts.OnClick(f)
                return true
            end
        end
    end""")
    check(header_shown("Lvl"), "Alle recipes: Lvl-kolonnen vises (items med level)")
    click_cat("top", "Enchants")
    check(not header_shown("Lvl") and header_shown("Crafters"), "Kun enchants: Lvl-kolonnen er skjult")
    click_cat("all")
    check(header_shown("Lvl"), "... og kommer igen, når listen har items med level")

    # --- Craft List: har/skal bruge ---
    ns.UI.ShowTab(ns.UI, "Craft List")
    w.step(2)
    # Bolt of Linen Cloth er Ready og derfor foldet sammen: fold den ud, så dens mat også kan ses.
    L.execute("""for _, f in ipairs(sim_allFrames) do
        local item = rawget(f, "item")
        if item and item.entry and item.name == "Bolt of Linen Cloth" and f:IsVisible() then
            f.toggle.sim_scripts.OnClick(f.toggle) break
        end
    end""")
    mats = L.eval("""function()
        local out = {}
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and item.need and f:IsVisible() then
                table.insert(out, item.forName .. "|" .. f.have.sim_text)
            end
        end
        return out
    end""")
    rows = [r.split("|", 1) for _, r in mats().items()]
    plain = {name: _strip(text) for name, text in rows}
    raw = dict(rows)
    check(plain == {"Bolt of Linen Cloth": "4/2", "Runecloth": "4/3"}, f"Mats vises som har/skal bruge ({plain})")
    check("40ff40" in raw["Bolt of Linen Cloth"] and "ff6060" in raw["Runecloth"],
          "Grøn, når der er nok; rød, når resten er brugt af et item højere oppe")
    summary = L.eval("""function()
        for _, f in ipairs(sim_allFrames) do
            local t = rawget(f, "sim_text")
            if type(t) == "string" and t:find("ready", 1, true) and f.sim_kind == "FontString" and f:IsVisible() then return t end
        end
    end""")
    text = _strip(summary())
    check(text == "1 of 2 ready · still to get: 1 Linen Cloth", f"Toplinjen siger, hvad der mangler i alt ({text})")
    L.execute("""for _, f in ipairs(sim_allFrames) do
        local item = rawget(f, "item")
        if item and item.need and item.forName == "Runecloth" and f:IsVisible() then f.sim_scripts.OnEnter(f) break end
    end""")
    lines = tip()
    check("You have | 4" in lines and "Set aside for items above | 2" in lines,
          f"Tooltippen forklarer, hvorfor 4/3 er rød ({lines[2:6]})")
    ns.Data.CraftListSetQty(ns.Data, "i", 14047, 0)
    w.step(1)
    check(_strip(summary()) == "All 1 ready - you have every mat", f"Alt klar: toplinjen siger det ({_strip(summary())})")

    # --- Mats: én linje pr. mat som i Crafting, uden ens egen char ---
    ns.UI.ShowTab(ns.UI, "Mats")
    w.step(2)
    mats_rows = L.eval("""function()
        local out = {}
        for _, f in ipairs(sim_allFrames) do
            local item = rawget(f, "item")
            if item and rawget(f, "holders") and f:IsVisible() then
                table.insert(out, item.name .. "|" .. f.holders.sim_text)
            end
        end
        return out
    end""")

    def shown():
        return [tuple(_strip(r).split("|", 1)) for _, r in mats_rows().items()]
    check(shown() == [("Black Lotus", "Anna 3"), ("Crystal Vial", "Anna 20"), ("Linen Cloth", "Bob 60"),
                      ("Thorium Ore", "Anna 5")], f"Én linje pr. mat med korte navne, uden ens egne ({shown()})")
    L.execute("""for _, f in ipairs(sim_allFrames) do
        local text = rawget(f, "text")
        if type(text) == "table" and text.sim_text == "Who has it" and f:IsVisible() then f.sim_scripts.OnClick(f) break end
    end""")
    check([r[0] for r in shown()][:2] == ["Linen Cloth", "Crystal Vial"], f"Klik på \"Who has it\": mest først ({shown()})")
    L.execute("""for _, f in ipairs(sim_allFrames) do
        local item = rawget(f, "item")
        if item and rawget(f, "holders") and item.name == "Crystal Vial" and f:IsVisible() then f.sim_scripts.OnEnter(f) break end
    end""")
    lines = tip()
    check(any(l.startswith("Anna 20 (bags)") for l in lines) and "You have | 1" in lines,
          f"Tooltippen har tasker/bank og hvad man selv har ({lines})")
    anna.g.sim_fire("GUILDBANKFRAME_OPENED")        # guild banken står sidst på rækken
    w.step(20)
    thorium = dict(shown()).get("Thorium Ore")
    check(thorium == "Anna 5 · Guild bank 40", f"Guild banken står på samme linje ({thorium})")
    saved = me.logout()
    check('"amount"' in saved, "Sorteringen i Mats huskes")
    lua_errors(me, anna, bob)

    # --- Ranks (Mainline): samme recipe i flere ranks vises kun én gang ---
    w = World()
    mia = _player(w, "Mia", [ENCH], flavor="mainline")
    ben = _player(w, "Ben", [TAIL], flavor="mainline")
    _join(w, mia, 2)
    _join(w, ben, 90)
    check(ben.recipe_ids(mia.key) == {("e", 7418), ("e", 13646)}, "Uden ranks: begge enchants er med")
    mia.L.execute("sim_me.profs[1].ranks = { [7418] = 13646 }")     # 13646 er en højere rank af 7418
    mia.open_craft("Enchanting")
    w.step(60)
    mine = {i for i in mia.db.myChars[mia.key].profs.Enchanting.enchants.keys()}
    check(mine == {13646}, f"Kun den højeste rank, man har lært, er gemt ({mine})")
    check(ben.recipe_ids(mia.key) == {("e", 13646)}, "... og den lavere forsvinder også hos de andre")
    lua_errors(mia, ben)


def scenario_craft_chat():
    print("\nScenarie 25: !craft <item> i guild-chatten og som whisper")
    w = World()
    w.ghosts = [("Upn", 30, "WARRIOR", True)]      # spørger uden addon
    upn = f"Upn-{REALM}"
    anna = _player(w, "Anna", [ALCH])
    bob = _player(w, "Bob", [TAIL], flavor="mainline")
    cara = _player(w, "Cara", [ENCH])
    old = _player(w, "Olga", [], source="v0.15.0")  # den udgivne version kender ikke ANS
    for c in (anna, bob, cara, old):
        _join(w, c, 2)
    w.step(120)

    def ask(text, wait=15, target=None):
        start = len(w.chat_log)
        w.chat(upn, GUILD, text, "WHISPER" if target else "GUILD", target)
        w.step(wait)
        return [(who, kind, tgt, t) for _, who, kind, tgt, t in w.chat_log[start + 1:]]

    replies = ask("!craft titans")
    check(len(replies) == 1 and replies[0][0] == "Anna" and replies[0][1] == "GUILD",
          f"Én svarer i guild-chatten, den første efter navn ({replies})")
    check(replies and replies[0][3].endswith("[Flask of the Titans]|h|r: online Anna"),
          f"Svaret er linket og crafteren ({replies and replies[0][3]})")

    replies = ask("!craft titans")
    check(replies == [], f"Samme spørgsmål lige efter besvares ikke igen ({replies})")

    replies = ask("!CRAFT  Bracer")
    check(len(replies) == 1 and replies[0][3] == "2 matches: Enchant Bracer - Lesser Deflection, "
          "Enchant Bracer - Minor Health. Be more specific.", f"Flere recipes passer ({replies})")

    replies = ask("!craft dragonscale cloak")
    check([r[3] for r in replies] == ['Nobody with GuildCrafters can craft "dragonscale cloak".'],
          f"Ingen kan crafte det ({replies})")

    link = "|cffffffff|Hitem:2568::::::::|h[Brown Linen Vest]|h|r"
    replies = ask("!craft " + link)
    check([r[3] for r in replies] == [link + ": online Bob"], f"Et item-link i spørgsmålet ({replies})")

    replies = ask("!craft bolt of linen cloth")
    check([r[3] for r in replies] == ["|cffffffff|Hitem:2996::::::::|h[Bolt of Linen Cloth]|h|r: online Bob"],
          f"Hele navnet passer præcis ({replies})")

    for text in ("!craft", "!crafting titans", "can someone !craft titans", "craft titans"):
        check(ask(text, 10) == [], f"Ingen svar på {text!r}")

    anna.slash("answer off")
    replies = ask("!craft healing potion")
    check([(r[0], r[3]) for r in replies] == [("Bob", "|cffffffff|Hitem:13446::::::::|h[Major Healing Potion]|h|r: online Anna")],
          f"Med /gc answer off svarer den næste (Bob, Mainline) ({replies})")
    anna.slash("answer on")

    anna.combat(True)
    replies = ask("!craft minor health")
    check([r[0] for r in replies] == ["Bob"], f"Den første i rækken er i kamp: den næste svarer ({replies})")
    anna.combat(False)
    w.step(10)

    # Sikringer mod dobbelte svar: i en instance svarer man ikke selv, og et tabt ANS opdages i chatten.
    anna.g.sim_inInstance = True
    replies = ask("!craft lesser deflection")
    check([r[0] for r in replies] == ["Bob"], f"Den første i rækken er i en instance: den næste svarer ({replies})")
    anna.g.sim_inInstance = False
    anna.guild_muted = True                         # Annas ANS når ikke frem, men hendes chatlinje gør
    replies = ask("!craft vest")
    check([r[0] for r in replies] == ["Anna"],
          f"ANS gik tabt: de andre ser Annas svar i chatten og dropper deres eget ({replies})")
    anna.guild_muted = False
    w.step(30)
    start = len(w.chat_log)
    w.chat(upn, GUILD, "!craft titans", "GUILD")
    w.step(0.2)
    w.chat(bob.key, GUILD, "Flask of the Titans: online Bob", "GUILD")    # ligner et svar, men uden link
    w.chat(bob.key, GUILD, "[Brown Linen Vest]: online Bob", "GUILD")      # svar på noget andet
    w.step(15)
    check([r[1] for r in w.chat_log[start + 3:]] == ["Anna"],
          f"Et svar på et andet spørgsmål stopper ikke svaret ({w.chat_log[start + 3:]})")

    # Whisper: svaret kommer som whisper, kun til guild-medlemmer.
    replies = ask("!craft linen vest", 5, target=cara.key)
    check(replies == [("Cara", "WHISPER", "Upn", "|cffffffff|Hitem:2568::::::::|h[Brown Linen Vest]|h|r: online Bob")],
          f"Whisper giver svaret som whisper ({replies})")
    replies = ask("!craft", 5, target=cara.key)
    check([r[3] for r in replies] == ["Usage: !craft <item name or link>"], f"Tom whisper giver en hjælpelinje ({replies})")
    start = len(w.chat_log)
    w.chat(f"Stranger-{REALM}", None, "!craft titans", "WHISPER", cara.key)
    w.step(5)
    check(len(w.chat_log) == start + 1, "Whisper fra en uden for guilden besvares ikke")
    cara.combat(True)
    replies = ask("!craft deflection", 5, target=cara.key)
    check(replies == [], "Whisper i kamp venter ...")
    cara.combat(False)
    w.step(2)
    check(len(w.chat_log) and w.chat_log[-1][1] == "Cara" and "online Cara" in w.chat_log[-1][4],
          f"... og besvares efter kampen ({w.chat_log[-1]})")

    # Offline crafters står efter de online, og testfigurer kommer aldrig i chatten.
    anna.logout()
    w.step(30)
    bob.slash("debug fake 15")
    replies = ask("!craft titans")
    check([(r[0], r[3]) for r in replies] == [("Bob", "|cffffffff|Hitem:13510::::::::|h[Flask of the Titans]|h|r: offline Anna")],
          f"Offline crafter, svaret af den næste online ({replies})")
    check(all(len(t) <= 255 for _, _, _, _, t in w.chat_log), "Alle chatlinjer er højst 255 bytes")
    lua_errors(anna, bob, cara, old)


UI_HELPERS = r"""
sim_h = {}
-- Klik på en post i Crafting-fanens venstre kolonne (type = "profs", "all", ...).
function sim_h.category(kind)
    for _, f in ipairs(sim_allFrames) do
        local e = rawget(f, "entry")
        if e and e.type == kind and f:IsVisible() and f.sim_scripts.OnClick then
            f.sim_scripts.OnClick(f)
            return e.count
        end
    end
end
-- Synlige rækker i "By profession": "navn|crafters|best|online".
function sim_h.profRows()
    local out = {}
    for _, f in ipairs(sim_allFrames) do
        if rawget(f, "pcount") and f:IsVisible() and (rawget(f, "profRow") or rawget(f, "holder")) then
            table.insert(out, table.concat({ f.label.sim_text or "", f.pcount.sim_text or "",
                f.pbest.sim_text or "", f.ponline.sim_text or "" }, "|"))
        end
    end
    return table.concat(out, "\n")
end
function sim_h.clickProf(name, button)
    for _, f in ipairs(sim_allFrames) do
        local p = rawget(f, "profRow")
        if p and p.name == name and f:IsVisible() then f.sim_scripts.OnClick(f, button or "LeftButton") return true end
    end
end
function sim_h.clickHolder(key, button)
    sim_menu = nil
    for _, f in ipairs(sim_allFrames) do
        if rawget(f, "holder") == key and f:IsVisible() then f.sim_scripts.OnClick(f, button or "LeftButton") return true end
    end
end
-- Højreklik på en item-række (Crafting: rawget "crafters"; Craft List: rawget "toggle") -> menuens tekster.
function sim_h.menu(name, field)
    sim_menu = nil
    for _, f in ipairs(sim_allFrames) do
        local item = rawget(f, "item")
        if item and rawget(f, field) and f:IsVisible() and item.name == name then
            f.sim_scripts.OnClick(f, "RightButton")
            break
        end
    end
    local out = {}
    for _, info in ipairs(sim_menu or {}) do table.insert(out, info.text) end
    return table.concat(out, ";")
end
function sim_h.pick(text)
    for _, info in ipairs(sim_menu or {}) do
        if info.text == text and info.func then info.func() return true end
    end
end
-- Trackerens synlige rækker: "navn have/need".
function sim_h.tracker()
    local t = GuildCraftersTracker
    if not t or not t:IsShown() then return nil end
    local out = {}
    for _, f in ipairs(sim_allFrames) do
        if f.sim_parent == t and rawget(f, "count") and f:IsShown() then
            table.insert(out, (f.name.sim_text or "") .. " " .. (f.count.sim_text or ""))
        end
    end
    return table.concat(out, ";")
end
"""


def scenario_ux3():
    print("\nScenarie 26: UX-runde 0.17 - By profession, Post to guild chat, vinduets størrelse, tracker")
    w = World()
    me = Client(w, "Pepsi", "PRIEST", 34, profs=[dict(TAIL), dict(ENCH)], talents=(5, 31, 15),
                bags={0: [(8925, 1)]})
    anna = Client(w, "Anna", "DRUID", 60, profs=[ALCH], talents=(5, 31, 15))
    bob = Client(w, "Bob", "WARRIOR", 60, profs=[TAIL], talents=(5, 5, 41))
    w.clients = [me, anna, bob]
    for c in (me, anna, bob):
        c.login()
    me.open_trade("Tailoring")
    me.open_craft("Enchanting")
    anna.open_trade("Alchemy")
    bob.open_trade("Tailoring")
    w.step(200)
    ns, L, g = me.ns, me.L, me.g
    L.execute(UI_HELPERS)
    h = g.sim_h
    rows = lambda: [_strip(r) for r in (h.profRows() or "").split("\n") if r]

    # --- By profession ---
    me.slash("")
    ns.UI.ShowTab(ns.UI, "Crafting")
    w.step(2)
    count = h.category("profs")
    w.step(1)
    shown = rows()
    check(count == 3, f"\"By profession\" står i venstre kolonne med antal professions ({count})")
    check(shown[:3] == ["+ Tailoring|2|75|Bob, Pepsi", "+ Alchemy|1|300|Anna", "+ Enchanting|1|100|Pepsi"],
          f"Flest crafters først, med højeste skill og hvem der er online ({shown[:3]})")
    check("  Blacksmithing|0|-|nobody in the guild" in shown,
          f"Professions, ingen i guilden har, står der også ({[r for r in shown if '|0|' in r]})")
    footer = _strip(L.eval("""function()
        for _, f in ipairs(sim_allFrames) do
            local t = rawget(f, "sim_text")
            if type(t) == "string" and t:find("in the guild ·", 1, true) and f:IsVisible() then return t end
        end
    end""")())
    check(footer.startswith("3 professions in the guild · nobody has Blacksmithing"),
          f"Fodlinjen siger, hvad ingen i guilden har ({footer[:70]})")
    h.clickProf("Tailoring")
    w.step(0.5)
    shown = rows()
    i = shown.index("- Tailoring|2|75|Bob, Pepsi") if "- Tailoring|2|75|Bob, Pepsi" in shown else -1
    check(i >= 0 and shown[i + 1:i + 3] == ["Bob||75/75|online", "Pepsi||75/75|online"],
          f"Klik folder crafterne ud med skill og online-status ({shown[i:i + 3] if i >= 0 else shown[:3]})")
    h.clickHolder(bob.key, "RightButton")
    menu = ";".join(info.text for _, info in g.sim_menu.items()) if g.sim_menu else ""
    check("Show recipes" in menu and "Whisper Bob" in menu, f"Højreklik på en crafter giver en menu ({menu})")
    h.clickHolder(bob.key)
    w.step(0.5)
    footer = _strip(L.eval("""function()
        for _, f in ipairs(sim_allFrames) do
            local t = rawget(f, "sim_text")
            if type(t) == "string" and t:find("recipes · Bob", 1, true) and f:IsVisible() then return t end
        end
    end""")())
    check(footer.startswith("2 recipes · Bob: Tailoring 75"), f"Klik på en crafter viser deres recipes ({footer})")
    h.category("profs")
    g.GuildCraftersCraftingSearch.SetText(g.GuildCraftersCraftingSearch, "anna")
    w.step(0.5)
    shown = rows()
    check(shown == ["- Alchemy|1|300|Anna", "Anna||300/300|online"],
          f"Søgning på en person viser deres profession foldet ud ({shown})")
    g.GuildCraftersCraftingSearch.SetText(g.GuildCraftersCraftingSearch, "")
    h.category("all")
    w.step(0.5)

    # --- Post crafters to guild chat ---
    menu = h.menu("Flask of the Titans", "crafters")
    check("Post crafters to guild chat" in menu, f"Recipe-menuen i Crafting har \"Post crafters to guild chat\" ({menu})")
    start = len(w.chat_log)
    h.pick("Post crafters to guild chat")
    posted = [(who, kind, t) for _, who, kind, _, t in w.chat_log[start:]]
    check(posted == [("Pepsi", "GUILD", "|cffffffff|Hitem:13510::::::::|h[Flask of the Titans]|h|r: online Anna")],
          f"... og poster samme linje som !craft-svaret ({posted})")
    w.step(15)
    check(len(w.chat_log) == start + 1, "Ingen svarer på den postede linje")
    ns.Data.CraftListAdd(ns.Data, "i", 13510, 1)
    ns.UI.ShowTab(ns.UI, "Craft List")
    w.step(2)
    menu = h.menu("Flask of the Titans", "toggle")
    check("Post crafters to guild chat" in menu, f"... og det samme i Craft List ({menu})")

    # --- Vinduets størrelse ---
    frame = g.GuildCraftersFrame
    me.slash("scale 1.2")
    check(abs(frame.GetScale(frame) - 1.2) < 1e-9 and me.prints[-1].endswith("Window scale: 120 %"),
          f"/gc scale 1.2 ({frame.GetScale(frame)}, {me.prints[-1]})")
    g.sim_ctrl = True
    frame.sim_scripts.OnMouseWheel(frame, 1)
    check(abs(frame.GetScale(frame) - 1.3) < 1e-9, f"Ctrl+hjul op: 10 % større ({frame.GetScale(frame)})")
    for _ in range(10):
        frame.sim_scripts.OnMouseWheel(frame, 1)
    check(abs(frame.GetScale(frame) - 1.5) < 1e-9, f"Højst 150 % ({frame.GetScale(frame)})")
    g.sim_ctrl = False
    frame.sim_scripts.OnMouseWheel(frame, -1)
    check(abs(frame.GetScale(frame) - 1.5) < 1e-9, "Hjulet uden Ctrl ændrer ikke størrelsen")
    me.slash("scale 80")
    check(abs(frame.GetScale(frame) - 0.8) < 1e-9, f"/gc scale 80 = 80 % ({frame.GetScale(frame)})")
    me.slash("scale big")
    check("Use /gc scale" in me.prints[-1], f"Forkert tal giver en hjælpelinje ({me.prints[-1]})")
    me.slash("scale 1.1")

    # --- Tracker ---
    me.slash("tracker")
    w.step(1)
    t = _strip(h.tracker())
    check(t == "Black Lotus 0/1", f"Trackeren viser det, der mangler, have/need ({t})")
    check(abs(g.GuildCraftersTracker.GetScale(g.GuildCraftersTracker) - 1.1) < 1e-9,
          "Trackeren følger vinduets størrelse")
    me.ns.UI.Toggle(me.ns.UI)
    check(h.tracker() is not None and not frame.IsShown(frame), "Trackeren bliver stående, når vinduet lukkes")
    saved = me.logout()
    check("tracker = true" in saved or '"tracker"' in saved or "tracker=true" in saved.replace(" ", ""),
          "Trackeren huskes til næste login")
    new = Client(w, "Pepsi", "PRIEST", 34, profs=[dict(TAIL), dict(ENCH)], talents=(5, 31, 15),
                 bags={0: [(8925, 1)]}, saved=saved)
    w.clients[w.clients.index(me)] = new
    me = new
    me.login()
    w.step(20)
    L, g = me.L, me.g
    L.execute(UI_HELPERS)
    h = g.sim_h
    check(_strip(h.tracker()) == "Black Lotus 0/1", f"... og åbner igen efter login ({h.tracker()})")
    me.prints.clear()
    L.execute("sim_me.bags[0] = { { 8925, 1 }, { 13468, 1 } }")
    g.sim_fire("BAG_UPDATE_DELAYED")
    w.step(1)
    check(h.tracker() is None and any("all the mats" in p for p in me.prints),
          f"Når alt er samlet, lukker trackeren sig selv ({me.prints})")
    me.prints.clear()
    me.slash("tracker")
    check(h.tracker() is None and any("all the mats" in p for p in me.prints),
          "Er alt samlet, åbner /gc tracker ikke et tomt vindue")
    me.ns.Data.CraftListClear(me.ns.Data)
    me.slash("tracker")
    check(h.tracker() is None and "craft list is empty" in me.prints[-1], f"Tom liste: en linje i chatten ({me.prints[-1]})")
    lua_errors(me, anna, bob)


def scenario_not_found_filter():
    print("\nScenarie 27: 'No player named' skjules efter vores whispers, også på Mainline/Forever")
    for flavor in ("classic", "mainline"):
        w = World()
        # Jeg er den blokerede: Jeg sender sine beskeder som whispers (reserve-transporten).
        ven = _player(w, "Ven", [ENCH], flavor=flavor)
        _join(w, ven, 120)
        jeg = _player(w, "Jeg", [TAIL], muted=True, flavor=flavor)
        _join(w, jeg, 120)
        check(not _missing([jeg, ven]), f"{flavor}: whisper-reserven virker ({_missing([jeg, ven])})")
        # Ven forsvinder, før Jegs roster har opdaget det (som når nogen logger af lige før vores whisper).
        ven.online = False
        jeg.prints.clear()
        start = w.now
        w.step(1300)
        g = jeg.L.globals()
        msgs = [(m.text, m.shown) for _, m in sorted(g.sim_systemMessages.items())
                if "No player named 'Ven" in m.text]
        whispered = [s for s in w.sent if s[0] > start and s[1] == "Jeg" and s[2] == "WHISPER"]
        check(whispered and msgs, f"{flavor}: Jeg whispered Ven efter logout og fik fejlbeskeden "
                                  f"({len(whispered)} whispers, {len(msgs)} beskeder)")
        check(msgs and not any(shown for _, shown in msgs), f"{flavor}: fejlbeskeden er skjult ({msgs})")
        check(not any("No player named" in p for p in jeg.prints), f"{flavor}: intet i chatten ({jeg.prints})")
        # En fremmed fejlbesked (ingen whisper fra os) skal stadig vises.
        g.sim_systemMessage(NOT_FOUND % "Zed")
        check(any("No player named 'Zed'" in p for p in jeg.prints), f"{flavor}: fremmed fejlbesked vises")
        lua_errors(jeg)


def scenario_forever_names():
    print("\nScenarie 28: WoW Forever-navne (efternavn, tom realm)")
    # Begge ser hinanden som "Navn Efternavn"; recipes kommer kun frem, hvis ejeren genkender REQ for sig selv.
    for muted in (False, True):
        label = "whisper-reserve" if muted else "guild-kanal"
        w = World()
        anna = _player(w, "Anna", [TAIL], flavor="mainline", surname="Klunkesved", muted=muted)
        bob = _player(w, "Bob", [ENCH], flavor="mainline", surname="Svedig")
        _join(w, anna, 5)
        _join(w, bob, 120)
        check(anna.key == "Anna Klunkesved-", f"{label}: egen nøgle har efternavnet ({anna.key})")
        check(not _missing([anna, bob]), f"{label}: begge har den andens recipes ({_missing([anna, bob])})")
        check(anna.cache(anna.key) is None, f"{label}: eget ekko gemmes ikke som en anden spiller")
        check(anna.ns.Compat.ChatName(bob.key) == "Bob Svedig",
              f"{label}: whisper går til 'Bob Svedig' ({anna.ns.Compat.ChatName(bob.key)})")
        lua_errors(anna, bob)

    # Opdatering fra 0.17 (nøgle uden efternavn): egne data flyttes, det gamle ekko slettes.
    w = World()
    bob = _player(w, "Bob", [ENCH], flavor="mainline", surname="Svedig")
    _join(w, bob, 5)
    anna = _player(w, "Anna", [TAIL], flavor="mainline", surname="Klunkesved", source="v0.17.0")
    _join(w, anna, 120)
    old_db = anna.db
    check(old_db.myChars["Anna-"] is not None and anna.cache("Anna Klunkesved-") is not None,
          "0.17 gemte egne data under 'Anna-' og sit eget ekko som en anden")
    check(not bob.recipe_ids(anna.key), "0.17: Bob fik aldrig Annas recipes (fejlen fra spillet)")
    saved = anna.logout()
    anna = _rejoin(w, anna, flavor="mainline", surname="Klunkesved", saved=saved)
    anna.spec = []                       # åbner ingen professions: dataene skal komme fra de gemte
    _join(w, anna, 120)
    mine = anna.db.myChars
    check(mine["Anna-"] is None and mine["Anna Klunkesved-"] is not None, "egne data flyttet til den nye nøgle")
    check(anna.cache(anna.key) is None, "det gamle ekko er slettet")
    check(bob.recipe_ids(anna.key) == _recipes_of(TAIL), f"Bob har nu Annas recipes ({bob.recipe_ids(anna.key)})")
    lua_errors(anna, bob)


CRAFT_HELPERS = r"""
sim_c = {}
-- Craft List-rækker for items: "navn|3/20 crafted|status|bar" (bar = bredde, hvis den vises).
function sim_c.itemRows()
    local out = {}
    for _, f in ipairs(sim_allFrames) do
        local item = rawget(f, "item")
        if item and item.entry and rawget(f, "toggle") and f:IsVisible() then
            local bar = f.barFill:IsShown() and string.format("%.0f", f.barFill.sim_width or 0) or "-"
            table.insert(out, table.concat({ item.name, f.qty.sim_text or "", f.status.sim_text or "", bar }, "|"))
        end
    end
    return table.concat(out, "\n")
end
-- Mat-rækker: "navn have/need".
function sim_c.mats()
    local out = {}
    for _, f in ipairs(sim_allFrames) do
        local item = rawget(f, "item")
        if item and not item.entry and not item.note and rawget(f, "toggle") and f:IsVisible() then
            table.insert(out, item.name .. " " .. (f.have.sim_text or ""))
        end
    end
    return table.concat(out, ";")
end
-- Shift-klik på trackerens række for itemID id.
function sim_c.shiftTracker(id)
    for _, f in ipairs(sim_allFrames) do
        if f.sim_parent == GuildCraftersTracker and rawget(f, "id") == id and f:IsShown() then
            sim_shift = true
            f.sim_scripts.OnMouseUp(f, "LeftButton")
            sim_shift = false
            return true
        end
    end
end
"""


def scenario_craft_progress():
    print("\nScenarie 29: Craft List tæller det, man crafter (3/20), og trackerens shift-klik")
    w = World()
    me = Client(w, "Pepsi", "PRIEST", 34, profs=[dict(TAIL), dict(ENCH)], talents=(5, 31, 15),
                bags={0: [(2589, 30)]})
    w.clients = [me]
    me.login()
    me.open_trade("Tailoring")
    me.open_craft("Enchanting")
    w.step(5)
    ns, L, g = me.ns, me.L, me.g
    L.execute(UI_HELPERS)
    L.execute(CRAFT_HELPERS)
    c = g.sim_c
    item_link = lambda i: f"|cffffffff|Hitem:{i}::::::::|h[{ITEMS[i][0]}]|h|r"
    link = item_link(2996)

    ns.Data.CraftListAdd(ns.Data, "i", 2996, 20)
    me.slash("")
    ns.UI.ShowTab(ns.UI, "Craft List")
    w.step(2)
    rows = lambda: [_strip(r) for r in (c.itemRows() or "").split("\n") if r]
    check(rows() == ["Bolt of Linen Cloth|0/20 crafted|Missing 1 mat|-"], f"Ny post: 0/20 crafted ({rows()})")
    me.slash("tracker")
    w.step(1)
    check(_strip(g.sim_h.tracker()) == "Linen Cloth 30/40", f"Trackeren: 30/40 ({g.sim_h.tracker()})")

    def craft(n, used):
        L.execute(f"sim_me.bags[0][1][2] = sim_me.bags[0][1][2] - {used}")
        text = (f"You create: {link}x{n}." if n > 1 else f"You create: {link}.")
        g.sim_fire("CHAT_MSG_LOOT", text)
        g.sim_fire("BAG_UPDATE_DELAYED")
        w.step(1)

    craft(1, 2)
    craft(2, 4)
    g.sim_fire("CHAT_MSG_LOOT", "Anna creates: " + link + ".")     # en andens craft tæller ikke
    g.sim_fire("CHAT_MSG_LOOT", "You create: " + item_link(2568) + ".")  # ikke på listen
    w.step(1)
    r = rows()
    check(r and r[0].startswith("Bolt of Linen Cloth|3/20 crafted|Missing 1 mat|"),
          f"Tre craftet (1 + 2 i én besked): 3/20 ({r})")
    check(r and r[0].split("|")[3] != "-", f"Den grønne bjælke vises under rækken ({r})")
    check(_strip(g.sim_h.tracker()) == "Linen Cloth 24/34", f"Mats regnes kun for de 17, der mangler ({g.sim_h.tracker()})")
    check(_strip(c.mats()) == "Linen Cloth 24/34", f"Mat-rækken i Craft List: 24/34 ({c.mats()})")
    check(len(ns.db.craftList) == 1 and ns.db.craftList[1].done == 3, "Fremskridtet gemmes i craft-listen")

    # Trackerens shift-klik: auktionshuset (Mainline-søgefelt), Classic-søgefeltet, eller chatten.
    L.execute("""
        sim_ahText = nil
        AuctionHouseFrame = CreateFrame("Frame")
        AuctionHouseFrame.SearchBar = { SetSearchText = function(_, t) sim_ahText = t end }
        sim_chatOpen = false
    """)
    c.shiftTracker(2589)
    check(g.sim_ahText == "Linen Cloth", f"Shift-klik i trackeren søger i auktionshuset ({g.sim_ahText})")
    L.execute("AuctionHouseFrame:Hide() BrowseName = CreateFrame('EditBox')")
    c.shiftTracker(2589)
    check(g.BrowseName.sim_text == "Linen Cloth", f"... også i Classic-auktionshuset ({g.BrowseName.sim_text})")
    L.execute("sim_chatOpen = true sim_chatText = {} BrowseName:SetText('')")
    c.shiftTracker(2589)
    check(len(list(g.sim_chatText.values())) == 1 and g.BrowseName.sim_text == "",
          "Med åben chatboks linkes den i chatten i stedet")

    # Færdig: 20/20, "Done", en linje i chatten, og posten bliver stående.
    me.prints.clear()
    L.execute("sim_me.bags[0][1][2] = 40")
    g.sim_fire("BAG_UPDATE_DELAYED")
    craft(17, 34)
    r = rows()
    check(r == ["Bolt of Linen Cloth|20/20 crafted|Done|-"], f"20/20 crafted og Done ({r})")
    check(any("20/20 crafted. Done!" in p for p in me.prints), f"En linje i chatten, når den er færdig ({me.prints})")
    check(g.sim_h.tracker() is None and not any("all the mats" in p for p in me.prints),
          f"Trackeren lukker uden 'all the mats', når alt er craftet ({me.prints})")
    me.slash("tracker")
    check("Everything on your craft list is crafted" in me.prints[-1], f"/gc tracker, når alt er craftet ({me.prints[-1]})")
    check(c.mats() == "", f"Ingen mat-rækker under en færdig post ({c.mats()})")
    craft(1, 0)
    check(rows()[0].startswith("Bolt of Linen Cloth|20/20 crafted"), "Flere crafts end ønsket: bliver på 20/20")
    menu = g.sim_h.menu("Bolt of Linen Cloth", "toggle")
    check("Craft again (0/20)" in menu, f"Højreklik: Craft again ({menu})")
    g.sim_h.pick("Craft again (0/20)")
    w.step(1)
    check(rows()[0].startswith("Bolt of Linen Cloth|0/20 crafted"), f"Craft again starter forfra ({rows()})")

    # Enchants (intet item): tælles fra UNIT_SPELLCAST_SUCCEEDED.
    ns.Data.CraftListAdd(ns.Data, "e", 7418, 2)
    g.sim_fire("UNIT_SPELLCAST_SUCCEEDED", "player", "guid", 7418)
    g.sim_fire("UNIT_SPELLCAST_SUCCEEDED", "target", "guid", 7418)   # ikke os
    w.step(1)
    e = [x for _, x in ns.db.craftList.items() if x.kind == "e"]
    check(e and e[0].done == 1, f"Enchant tæller fra spell-cast ({e and e[0].done})")

    # Mindre antal end craftet: holdes på det nye antal.
    ns.Data.CraftListSetQty(ns.Data, "e", 7418, 1)
    check(e[0].done == 1 and ns.Data.CraftListLeft(e[0]) == 0, "Færre end craftet: færdig")
    saved = me.logout()
    check("done" in saved, "Fremskridtet gemmes til næste login")
    lua_errors(me)


def scenario_skin():
    print("\nScenarie 30: /gc skin modern - fladt, mørkt vindue på begge klient-familier")
    for flavor in ("classic", "mainline"):
        w = World()
        kw = {"flavor": "mainline", "spec_role": "HEALER"} if flavor == "mainline" else {"talents": (5, 31, 15)}
        me = Client(w, "Pepsi", "PRIEST", 34, profs=[dict(TAIL)], bags={0: [(2589, 30)]}, **kw)
        w.clients = [me]
        me.login()
        me.open_trade("Tailoring")
        w.step(5)
        ns, g = me.ns, me.g
        me.prints.clear()
        me.slash("skin")
        check(any("Look: classic" in p for p in me.prints), f"{flavor}: /gc skin viser det nuværende valg ({me.prints})")
        me.slash("skin modern")
        check(ns.db.settings.skin == "modern" and any("Open the window" in p for p in me.prints),
              f"{flavor}: /gc skin modern gemmes ({me.prints[-1:]})")
        me.slash("")
        for tab in ("Roster", "Crafting", "Craft List", "Mats"):
            ns.UI.ShowTab(ns.UI, tab)
        marks = [bool(g["GuildCraftersFrameTab%d" % i].selected.IsShown(g["GuildCraftersFrameTab%d" % i].selected))
                 for i in range(1, 5)]
        check(marks == [False, False, False, True], f"{flavor}: kun den valgte fane har guldstregen ({marks})")
        ns.UI.ShowTab(ns.UI, "Crafting")
        check(g.GuildCraftersFrameTab2.GetText(g.GuildCraftersFrameTab2) == "Crafting"
              and g.GuildCraftersFrame.TitleText is not None, f"{flavor}: faner og titel har tekst")
        me.slash("debug tour")
        w.step(70)
        report = g.GuildCraftersDB.debugTour
        errors = [f"{e.step}: {e.msg}" for _, e in report.errors.items()] if report else ["ingen rapport"]
        check(report is not None and len(list(report.steps.items())) == 20 and not errors,
              f"{flavor}: rundturen (20 trin) uden fejl i det moderne udseende" + (f" ({errors[0]})" if errors else ""))
        me.prints.clear()
        me.slash("skin classic")
        check(ns.db.settings.skin is None and any("/reload" in p for p in me.prints),
              f"{flavor}: /gc skin classic skifter tilbage efter /reload ({me.prints})")
        ns.UI.ShowTab(ns.UI, "Roster")
        tab1 = g.GuildCraftersFrameTab1
        check(bool(tab1.selected.IsShown(tab1.selected)), f"{flavor}: vinduet beholder sit udseende indtil /reload")
        lua_errors(me)


if __name__ == "__main__":
    scenario_sync()
    scenario_relay()
    scenario_alts()
    scenario_ui()
    scenario_protocol()
    scenario_storm()
    scenario_crafting()
    scenario_tour()
    scenario_blocked()
    scenario_blocked_more()
    scenario_loss()
    scenario_gathering()
    scenario_mainline()
    scenario_ux()
    scenario_test_copy()
    scenario_old_data()
    scenario_locale()
    scenario_versions()
    scenario_cleanup()
    scenario_combat()
    scenario_status()
    scenario_review()
    scenario_ux2()
    scenario_craft_chat()
    scenario_ux3()
    scenario_not_found_filter()
    scenario_forever_names()
    scenario_craft_progress()
    scenario_skin()
    print()
    if failures:
        print(f"{len(failures)} FEJL")
        sys.exit(1)
    print("Alle scenarier OK")
