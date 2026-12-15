# GuildCrafters – SPEC v0.9

> **Status:** v0.18.0 (overblik: Craft List med har/skal bruge, Mats i samme stil som Crafting, mindre støj;
> se §7). v0.15.0 (stabilitet: sproguafhængige professioner, automatisk oprydning, pause i kamp, `/gc sync`
> og statuslinje; se §4, §5 og §7). Alle faser + Crafting-fane med kategorier, stats-søgning, reagents-sync
> og Craft List.
> Testet i simulatoren (`tools/sim`, 23 scenarier / ca. 365 tjek, også sammen med udgivne 0.14-klienter).
> UI og sync er set i TBC Anniversary; det nye i 0.15 er endnu kun set i simulatoren.

En guild-addon, der giver et fælles overblik over **hvem er hvem**, og **hvem kan crafte hvad**.
Den laves til ca. 10 spillere i samme guild. Der er ingen ekstern server. Al data deles via addon-beskeder
over GUILD.


> **Klienter (fra v0.13.0):** Samme kode kører på Classic-klienterne (TBC Anniversary 2.5.6, Classic Era)
> og på Mainline-klienten (retail 12.x og WoW Forever, interface 16001). `Compat.lua` vælger udgave med
> `Compat.IS_MAINLINE`. Forever udkommer 2026-11-04 og bruger retails API med Midnights
> addon-begrænsninger; se CLAUDE.md for de undersøgte fakta og hvad der ikke er testet i en rigtig klient.

## 1. Mål og scope

| # | Feature | v1 |
|---|---------|----|
| 1 | Roster: class, spec, rolle, level, professions og online-status | ✔ |
| 2 | Crafter-opslag: søg fx "Flask" og se hvem, der kan crafte det | ✔ |
| 3 | Tooltip: "Crafted by: X, Y" | ✔ |
| 4 | Mats-deling: hvem har hvilke crafting-mats | ✔ (opt-in) |

**Out of scope:** ekstern server/web, cross-guild-sync, crafting-ordrer og auktionspriser.

## 2. Målclient

- **Endeligt mål:** WoW Forever. Den er ikke udkommet endnu, og API'et er ukendt.
- **Udvikling og test:** TBC Anniversary 2.5.6 (`## Interface: 20506`). Classic Era 1.15.9 (`11509`)
  understøttes sekundært.
- Begge er moderne Blizzard-clients med Lua 5.1, `C_ChatInfo`, `HookScript` og `C_Timer`.
- **Al kode, der afhænger af version, ligger i `Compat.lua`.** Andre filer kalder aldrig direkte
  et API, der er "måske-findes".

**Kendte forskelle**

| | TBC 2.5.x | Era 1.15.x |
|---|---|---|
| Jewelcrafting | ja | nej |
| Guild bank | ja | nej |
| Enchanting | Craft- eller TradeSkill-API (verificeres) | Craft-API (`GetNumCrafts`) |

Addonen lytter på både `TRADE_SKILL_SHOW`/`TRADE_SKILL_UPDATE` og `CRAFT_SHOW`/`CRAFT_UPDATE`.
Om guild bank og Jewelcrafting findes, afgøres ved runtime (feature-detect) og ikke ud fra versionsnummeret.

**Forbudt (kun retail):** `C_TradeSkillUI`, `GetSpecialization*`, `C_ClassTalents`, `C_Traits`,
`C_Club`, `C_TooltipInfo`/`TooltipDataProcessor` og `Settings`-API'et. Kun hvis det er feature-detected i Compat.

## 3. Filstruktur

```
GuildCrafters/
  GuildCrafters.toc
  Libs/            LibStub, CallbackHandler-1.0, AceComm-3.0 (+ChatThrottleLib), AceSerializer-3.0,
                   LibDataBroker-1.1, LibDBIcon-1.0
  Compat.lua       API-shims og feature-detect (alt versionsafhængigt)
  Core.lua         namespace, events, interne beskeder (On/Fire), /gc
  Data.lua         DB-model, versioner, payloads (byg/anvend), guild-cache
  Scanner.lua      scan af TradeSkill og Craft
  Roles.lua        gæt på spec og rolle, manuel override
  Comm.lua         prefix, serialisering, send/modtag, protokolversion, debug-log
  Sync.lua         HELLO/INVR/REQ/DATA/GBANK, jitter, relay, online-status
  Mats.lua         scan af tasker, bank og guild bank, opt-in
  Index.lua        opslag: hvem crafter hvad, hvem har hvilke mats
  Answer.lua       svar på "!craft <item>" i guild-chatten og whispers (fra v0.16)
  Tooltip.lua      "Crafted by" og "Guild has"
  UI/Frame.lua     vindue, faner, fælles hjælpere (ikoner, farver)
  UI/List.lua      liste med to linjer pr. række, søgefelt, whisper-menu
  UI/Roster.lua  UI/Search.lua  UI/Mats.lua
  UI/Launchers.lua minimap-knap og knap i guild-vinduet
  Debug.lua        /gc debug dump|fake|clear|comm|hello|ping
tools/sim/         simulator med flere klienter (se afsnit 12)
```

## 4. Datamodel (SavedVariables `GuildCraftersDB`, account-wide)

```lua
GuildCraftersDB = {
  schema = 1,
  settings = { minimap = {}, shareMats = false },
  myChars = { ["Bob-Realm"] = <char-record> },  -- egne chars (ejer-data, kilde til sync)
  guilds = {
    ["Realm/GuildNavn"] = {
      chars = {                                  -- cache af andres chars
        ["Bob-Realm"] = {
          class = "WARRIOR", level = 70,
          specTab = 3, role = "TANK", roleOverride = nil,
          main = "Bob-Realm",
          profs = {
            ["Blacksmithing"] = {
              rank = 375, max = 375, scanned = 1727870000,
              items = { [23563] = true },        -- created itemID
              enchants = {},                     -- enchant-spellID
            },
          },
          mats = { bags = { [23445] = 40 }, bank = { [23445] = 120 } },
          v = { info = 4, recipes = 12, mats = 3 }, -- tæller, bumpes ved ændring
          seen = 1727870000,                       -- sidst set (servertid)
          addonVer = "0.1.0",
        },
      },
      guildBank = { scanTime = 1727870000, tabs = { [1] = { [23445] = 200 } } },
    },
  },
}
```

- **Nøgler:** Recipes gemmes som *created itemID* (fra `GetTradeSkillItemLink`). Enchants gemmes som
  *spellID* fra `enchant:NNNN`-linket. Navne gemmes aldrig, de resolves lokalt. Dermed er data uafhængige
  af clientens sprog.
- **Char-nøgler:** "Navn-Realm", som afsendernavnet i addon-beskeder (`Compat.FullName`). WoW Forever har
  regionale navne: realm-navnet er "", og hver char har et efternavn, så nøglen er "Navn Efternavn-"
  (`UnitName("player")` giver navn og efternavn hver for sig; `Compat.PlayerName` sætter dem sammen, når
  `RegionalUniqueNamesEnabled()` er sand). Whispers går til "Navn Efternavn". Til og med 0.17.0 manglede
  efternavnet i egen nøgle, og nøgler med tom realm blev afvist; egne data flyttes ved login
  (`Data:MigratePlayerKey`). 0.17.0-klienter smider REQ/DATA for Forever-nøgler væk, så alle skal opdatere.
- **Professionsnøgler (fra v0.15.0):** Nøglen i `profs` er altid det engelske navn ("Alchemy"), uanset
  klientens sprog (`Compat.ProfessionKey`). Før var det navnet på klientens sprog, så en tysk klient
  sendte "Alchimie", som de andre hverken havde ikon eller filter til. Det engelske navn er valgt, fordi
  det så hverken kræver protokolændring eller migrering for enUS-klienter og 0.14.
  - Mainline: professionens ID (skill line) slås op i en fast tabel.
  - Classic-klienterne giver kun navne: det omvendte opslag bygges af navnene på professionernes spells
    på klientens sprog. Herbalism har ingen spell med sit eget navn ("Herb Gathering") og kommer fra en
    fast tabel over kendte navne på de andre sprog. Tabellen er skrevet efter hukommelsen og ikke
    tjekket i klienterne; et navn, der ikke kendes, bruges, som det er (som før 0.15).
  - Egne chars med nøgler på klientens sprog migreres ved login (versionerne bumpes). Navne modtaget
    fra ikke-engelske 0.14-klienter oversættes, hvis de kendes; det oprindelige navn huskes (`raw`) og
    bruges, når data sendes videre som relay, så en relay giver det samme som ejeren i samme version.
  - Kendt hul: enchants deles op efter slot ud fra det engelske spellnavn ("Enchant Bracer - ..."), så
    på andre sprog havner de under "Other".
- **Versioner:** Hver char har et tal pr. datatype. Det bumpes kun, når indholdet faktisk er
  ændret (sammenlign med forrige scan). Fra v0.15.0 er en ny version `max(gammel + 1, servertid)`
  (`Data.Bump`). Før startede tælleren på 0, så efter en geninstallation, på en ny pc eller i
  testudgaven sendte man fx recipes v2, mens de andre havde v57 i cachen og aldrig hentede de nye data.
  For 0.14 er det stadig bare et tal, og gamle små tællere bliver stående, til noget ændrer sig.
  - Samme char i to sæt gemte data (testudgaven og den udgivne, eller to pc'er): den kopi, der sidst
    ændrede noget, har den højeste version og vinder hos de andre. Den anden kopi slår først igennem
    ved sin næste ændring (et scan uden nyt bumper ikke). Ens egne data overskrives aldrig af andres.
    Konsekvens: har den ene kopi færre data (fx testudgaven, hvor kun én profession har været åbnet),
    viser de andre den kopis data, også efter at man er tilbage på den anden, indtil den ændrer noget
    (ny recipe, eller `/gc forget <profession>` og åbn vinduet igen). Åbn derfor alle professions i
    testudgaven, før den bruges på en rigtig guild-char. En rettelse (ejerens egen `HELLO` vinder
    uanset versionens størrelse) kræver, at modtagerne er på 0.15, og er ikke bygget.
- **Scan er additivt:** Et filtreret vindue eller lukkede kategorier må aldrig fjerne recipes, og
  recipes kan ikke aflæres. Lukkede kategorier foldes ud én gang pr. åbning. Rank opdateres også fra
  Skills-fanen (`SKILL_LINES_CHANGED`).
  - Eneste undtagelse (fra v0.16.0, kun Mainline): samme recipe kan findes i flere ranks, hver med sit
    eget ID og samme navn. Kun den højeste rank, man har lært, gemmes (`nextRecipeID` fra
    `C_TradeSkillUI.GetRecipeInfo`), og de lavere fjernes fra det, der allerede er gemt. Har klienten
    ikke feltet, er alt som før. To spillere med hver sin rank af samme recipe står stadig på to linjer.
- **Oprydning (fra v0.15.0), kun lokalt:** Der sendes aldrig en sletning. En slette-markør ville
  kunne slette data hos andre ved en fejl, og 0.14-klienter kender den ikke. 0.14-klienter bliver
  derfor ved med at vise og annoncere det, en 0.15-klient har ryddet op i; det er forventet.
  - *Forladt guilden:* Ved hver `GUILD_ROSTER_UPDATE` læses, hvem der står i rosteren. Rosteren regnes
    kun for **komplet**, når den er indlæst, ens egen char er med, og der kunne læses lige så mange
    navne, som `GetNumGuildMembers` siger, der er. Er "Show Offline Members" slået fra, kræves der
    desuden mindst ét offline medlem blandt de læste (det er uvist, om klienten så kun giver
    online-medlemmerne). Er rosteren ikke komplet, konkluderes der aldrig, at nogen mangler.
  - Sikringer, fordi sletning ikke kan fortrydes, og rosterens opførsel ikke er set i alle klienter:
    mangler over halvdelen af mindst fem kendte chars på én gang, regnes rosteren for ufuldstændig;
    en char, der har sendt en `HELLO` inden for de sidste 15 minutter, er med, uanset hvad rosteren
    siger (et nyt medlem, før klientens kopi af rosteren er opdateret); og der ryddes tidligst op
    60 sek. efter login.
  - Chars, der ikke står i en komplet roster (`Sync:IsGone`), skjules straks i Index (også egne alts,
    undtagen den aktuelle char), og `INVR`/`DATA`/`REQ` om dem ignoreres.
  - Første gang fraværet ses med komplet roster, får char'en et tidsstempel (`gone`). 7 dage efter
    slettes den fra cachen. Der tælles fra første observation og ikke fra "sidst set", så to ugers
    ferie ikke sletter nogen, der stadig er med. Kommer char'en tilbage inden da (står i rosteren eller
    sender en `HELLO`), fjernes mærket, og intet er tabt. Egne alts slettes aldrig; de holder bare op
    med at høre til guilden (`guild = nil`), til de logger ind i den igen.
  - *Droppet profession:* En profession, der mangler i Skills-listen, flyttes fra `profs` til
    `dropped` med tidsstempel. Så er den straks ude af alle payloads (de andre ser den forsvinde) og
    slettes lokalt efter 7 dage. Dukker den op igen (i Skills-listen eller ved at dens vindue åbnes),
    lægges den tilbage med sine recipes. Det sker kun, når Skills-listen er komplet (Classic: ingen
    lukkede overskrifter; Mainline: `GetProfessions`), tidligst 8 sek. efter login, og kun for de
    professioner, addonen kender. `/gc forget <profession>` findes stadig.
- **Alts:** `myChars` er account-wide, så hver client kender sine egne chars. Kun `main` sendes i `HELLO`, og modtageren udleder alts derfra. `main` sættes med `/gc main <navn>` eller via højreklik i rosteren.
  Standard er den char med højest level. En alt bliver først kendt, når den har været logget ind med addonen.

## 5. Protokol

- Prefix: `GCRAFT`, registreres via `C_ChatInfo.RegisterAddonMessagePrefix`.
- Kanal: alt sendes over `GUILD`, så alle opdaterer deres cache, når de hører en `DATA` eller `GBANK`.
- Transport: AceComm (chunking ud over 255 bytes) + AceSerializer. Throttling via ChatThrottleLib:
  `HELLO`/`REQ` sendes med `NORMAL`, `DATA`/`INVR`/`GBANK` med `BULK`.
- Datatyper (`k`): `info` (class, level, spec, rolle, main, professions med rank, `ms` = deler mats),
  `recipes` (`{ p = {profession = {i = itemIDs, e = enchantIDs}}, g = {["i123"] = {made, id, antal, ...}} }`)
  og `mats` (`{b = tasker, k = bank, t = tid}`). Reagents (`g`) er spildata og gemmes i én fælles
  tabel (`db.reagents`). Nye reagents bumper `recipes`-versionen, så de når ud.
- Alle beskeder: `{ p = 2, t = "<type>", ... }`, hvor `p` er protokollens major-version. Version 2 kom
  med reagents i recipes-payloaden. Klienter med `p = 1` ignorerer beskederne og får besked om at opdatere.

**Regler for ændringer af protokollen** (fra v0.15.0; 0.14 er ude hos brugerne og skal kunne snakke med alt nyt)
- **Bump ikke `Comm.PROTO`** uden en plan for overgangen: en 0.14-klient dropper alle beskeder med
  `p > 2` og viser kun "A newer version exists".
- **Læg ikke nye felter i info-payloaden.** En 0.14-klient, der relayer, genopbygger info fra de
  felter, den kender (`Data:BuildPayload`), og sender den videre under samme versionsnummer. Nye
  felter forsvinder altså undervejs, og modtageren kan ikke se, at noget mangler.
- **Nye data pr. char skal i en ny datatype** (`k`). 0.14 ignorerer ukendte typer i `REQ` og en
  fjerde plads i `INVR`-listerne, så en ny type er usynlig for gamle klienter. (Der er ikke bygget
  nogen ny type i 0.15; reglen står her til 0.16.)
- **Ingen slette-markør og ingen ny beskedtype** til oprydning: al oprydning er lokal (se §4).

| Type | Indhold | Hvornår |
|---|---|---|
| `HELLO` | info-payload, `v{info,recipes,mats}`, `gb` (vores guild bank-tid), `q` ("svar venligst") | Ved login med `q` (5–15 s jitter), 5 s efter ændringer, og 1–5 s efter en fremmed `HELLO` med `q`. Flere ønsker samles til én besked, og der går mindst 10 s mellem to `HELLO` |
| `INVR` | `l = {char = {infoV, recipesV, matsV}}` for offline chars, vi har data om | 2–8 s efter en `HELLO` med `q`. Chars, som en anden allerede har annonceret i samme eller nyere version, udelades |
| `REQ` | `c` (char), `k` (type), `h` (version vi har) | 0,5–3 s efter at en `HELLO`/`INVR` viser en nyere version. Droppes, hvis en anden har bedt om det samme |
| `DATA` | `c`, `k`, `v`, `d` (payload) | Som svar på `REQ`: ejeren efter 0,2–1 s, egne alts efter 0,5–1,5 s, relay (kun for offline chars) efter 2–6 s |
| `GBANK` | `s` (scan-tid), `d` (faner) | 5 s efter et ændret guild bank-scan, og når en `HELLO` viser, at afsenderen har en ældre guild bank |
| `ANS` | `a` (spørgsmålet: afsender + tekst med små bogstaver) | Fra v0.16, `ALERT`: lige før vi svarer på "!craft" i guild-chatten, så de andre dropper deres svar (se §8a). Ældre klienter ignorerer den |

**Regler**
- **Login-storm:** Alle forsinkelser er tilfældige (jitter). Der er højst én aktiv `REQ` pr.
  (char, type), med timeout på 30 s. Målt i simulatoren: 10 spillere logger ind inden for 30 s, og alle
  har alles data efter 2 min. Det giver 50 beskeder / ca. 7 KB i alt og højst 7 beskeder pr. spiller.
- **Mats-throttling:** Taskeændringer vises lokalt med det samme, men der annonceres højst én ny
  mats-version pr. 90 s. (5 s blev prøvet i første test med en ven og fravalgt som overkill.)
- **Relay (offline-spillere):** Når en `REQ` drejer sig om en char, der er offline, svarer den, der har
  cachen, efter en tilfældig forsinkelse på 2–6 s. De andre lader være at svare, hvis de ser en `DATA`
  med samme eller nyere version. Ejeren svarer altid selv, hvis vedkommende er online.
- **Reserve-transport (whisper), fra v0.11.1:** I første test med en ven svarede API'et "Success" på hans
  guild-beskeder, men serveren leverede dem aldrig (heller ikke retur til ham selv), mens whisper virkede.
  Derfor holder hver klient øje med, om dens egne guild-beskeder kommer retur inden for 8 s. Første gang
  de udebliver, sendes HELLO igen; anden gang slås reserven til: alt sendes stadig på GUILD, men også som
  WHISPER til de online guild-medlemmer, der har addonen (hørt fra i denne session eller i cachen).
  Første gang spørges alle online medlemmer (højst 40), så addon-brugerne bliver fundet. Whispers
  accepteres kun fra medlemmer af ens egen guild. Når en spiller sender via whisper, spørger hver
  modtager selv med `REQ` (en andens `REQ` dækker ikke, fordi svaret ikke kan ses på GUILD). Kommer en
  guild-besked retur igen, slås reserven fra.
- **Tabte beskeder (fra v0.12.0):** Serveren kan tabe addon-beskeder uden fejl. Derfor:
  - *Genforsøg:* Den, der har bedt om data (eller set en andens `REQ`), husker hvilken version der
    mangler, og spørger igen efter 30 s, hvis den ikke er kommet (højst 4 gange; næste `HELLO`
    starter forfra).
  - *Hjerteslag:* Hver klient sender en `HELLO` uden ændringer ca. hvert 10. minut. Modtagerne
    sammenligner versioner og beder om det, de mangler (også guild banken).
  - *Ny kontakt:* Er reserve-transporten slået til, og man hører fra en addon-bruger første gang,
    sender man straks sin `HELLO` til vedkommende. Rundspørgen til alle online sker højst én gang
    pr. session.
  - Simuleret med 10–50 % tilfældigt tab, 8 spillere (én blokeret): alle er synkroniseret efter 15 min.
    En times stilstand giver 6 beskeder pr. spiller.
- **Pause i kamp (fra v0.15.0):** Mens spilleren er i kamp (`InCombatLockdown`), sendes og behandles
  intet. Der pauses i kamp, ikke i hele instances.
  - Mainline har også `C_ChatInfo.InChatMessagingLockdown` og `AreOutgoingAddonChatMessagesRestricted`.
    De styrer **ikke** pausen: i Retail 12.1.0 svarer `AreOutgoingAddonChatMessagesRestricted` true
    uden for kamp, selvom guild-beskeder går igennem (set med `/gc debug ping` 2026-10-13), så sync
    stod stille for evigt, og Crafting-fanen var tom. `InChatMessagingLockdown` svarede false, men er
    ikke set under en encounter. Er addon-beskeder spærret under en
    encounter eller M+, fejler afsendelsen, og genforsøg og hjerteslag retter op bagefter.
    `/gc debug ping` viser, hvad funktionerne svarer.
  - *Ud:* Beskeder, der skulle sendes, køes og sendes 1–4 s efter kampen (tilfældigt, fordi hele
    raidet forlader kampen samtidig). En nyere besked af samme slags erstatter den ældre i køen.
  - *Ind:* Andres beskeder gemmes som rå tekst og behandles efter kampen, én pr. 0,1 s. En `REQ`
    droppes aldrig: den, der spørger, giver op efter et par minutter, men får svaret, når kampen er
    slut. Loft på 1 MB; de ældste, der ikke er `REQ`, ryger først (hjerteslaget retter op).
  - *Ekkoet* af ens egne guild-beskeder (reserve-transporten) tjekkes med det samme på afsenderen,
    før noget pakkes ud; ellers ville reserven slå til ved en fejl efter en lang kamp.
  - *Rækkefølge:* Så længe en af køerne ikke er tom, går også nye beskeder gennem køen, både ud og
    ind. Ellers blev en nyere besked sendt eller behandlet før en ældre fra kampen, og den ældre
    (forældet rolle, level eller professions) vandt hos modtagerne. En fejl i én gemt besked stopper
    ikke resten af køen.
  - Lokalt: indekset genopbygges ikke i kamp (det forældede bruges), og det åbne vindue opdateres
    ikke af sig selv, men lige efter kampen. Det, man selv klikker på, virker som normalt.
  - Baggrund: belastningstesten (`tools/sim/loadtest.py`, 600 medlemmer). Med 200 addon-brugere var
    en opdatering af Crafting-fanen det eneste, der nåede ca. 200 ms; en stor `DATA` koster 2–8 ms at
    pakke ud, alt andet under 1 ms.
- **Hjerteslag uden ændringer** (samme info-version, addon-version og main) gemmes ikke igen og
  udløser ingen opdatering af indeks eller vindue (fra v0.15.0).
- **Info uden en profession, der havde recipes** (fra v0.15.0): recipes-versionen for den char
  nulstilles, så recipes hentes igen. Før stod professionen tom, hvis den kom tilbage i en senere
  info, indtil ejeren lærte noget nyt.
- **Manuel sync (fra v0.15.0):** `/gc sync` sender en `HELLO` med `q` med det samme, dog højst hvert
  10. sekund, og ikke i kamp. Efter 20 s står resultatet i chatten ("Sync done: 7 online with the
  addon, 3 updates.").
- **Kendt svaghed (målt, ikke rettet):** En `DATA` eller `INVR` over ca. 4 KB kan ikke nå frem inden
  for de 2–8 sekunders forsinkelse, som de andre relays venter, før de selv svarer. I en guild med
  mange addon-brugere svarer flere relays derfor med hver sin kopi. Det koster båndbredde, ikke
  korrekthed, og kræver en ændring af protokollen (fx et lille "jeg svarer" først).
- **Versionstolerance:** Ukendte felter ignoreres. Hvis `p` er større end vores egen version, ignoreres
  beskeden, og brugeren ser én gang beskeden "Der findes en nyere version af GuildCrafters".
- **Validering:** Typer og størrelser tjekkes (højst 2000 ID'er pr. liste), og forkert formateret data
  droppes stille. Data om egne chars fra andre ignoreres altid, fordi man selv er kilden.

## 6. Spec og rolle

- Spec er det talent-tab (index 1–3, *ikke* det lokaliserede navn), der har flest point
  (`GetTalentTabInfo`). Returværdierne varierer mellem clients, så parsingen ligger i Compat.
- Rollen findes i en tabel over class og tab. Fx: Warrior 3 = TANK, Priest 1/2 = HEALER,
  Paladin 1 = HEALER, Paladin 2 = TANK, Druid 3 = HEALER, Shaman 3 = HEALER.
  Tvetydige tilfælde (feral, ret/prot-hybrid) sættes til DPS.
- Manuel override via UI eller `/gc role tank|healer|dps|auto` gemmes pr. char.

## 7. UI

**Sprog:** Al tekst i spillet er på engelsk (vindue, tooltips, chat-beskeder og hjælp).

**Stil:** Blizzard-native. Vinduet bygger på `BasicFrameTemplateWithInset` (fallback `BasicFrameTemplate`)
med spillets egne knapper, skrifttyper og scrollbars. Der er ingen egen grafik.

**Opbygning:** Ét vindue (740×480) med faner nederst: **Roster | Crafting | Craft List | Mats**.
- Fanerne har samme bredde.
- Afstanden afhænger af templaten: `PanelTabButtonTemplate` har +3, mens den gamle
  `CharacterFrameTabButtonTemplate` overlapper med -16.
- Hver fane har en fodlinje nederst med antal, "Not in a guild" og lignende.
- **Statuslinje (fra v0.15.0, valgt af brugeren ud fra tre mockups):** Til højre i fodlinjen, på alle
  faner, står altid én kort tekst: "Synced 2 min ago · 7 with addon" (hvornår vi sidst hørte fra en
  anden med addonen, og hvor mange af dem der er online). Den skifter kun, når der sker noget:
  "Syncing...", "Sync paused (in combat)", "Sending directly (guild channel blocked)", "Nobody else
  online with the addon" og "Not synced yet · N with addon". Tooltippen har resten: "Last update: 2 min
  ago (from Anna)", "7 online with GuildCrafters, 23 known" og "Type /gc sync to ask the guild now".
  Fodlinjens egen tekst må derfor kun fylde den venstre del; Craft Lists forklaring og Mats-fanens
  tekst blev forkortet af samme grund.

**Opførsel:**
- Vinduet kan flyttes, og positionen huskes.
- **Størrelse (fra v0.17.0, valgt af brugeren ud fra mockups):** `/gc scale 1.2` (0.8–1.5; "120" betyder
  120 %; uden tal tilbage til 100 %) eller Ctrl+musehjul over vinduet i trin på 10 %. Uden Ctrl gør hjulet
  det, det plejer (listerne scroller). Gemt i `settings.scale`; trackeren følger med. Positionen regnes om,
  så vinduet ikke hopper.
- **Udseende (fra v0.19.0, valgt af brugeren ud fra mockups):** `/gc skin modern` giver et fladt, mørkt
  vindue med egne faner og knapper; `/gc skin classic` (standard) bruger Blizzards templates. Gemt i
  `settings.skin`. Vinduet beholder det udseende, det blev bygget med, indtil `/reload`. Søgefelt,
  flueben, luk-knap og scrollbar er Blizzards i begge. Nye knapper og rækker laves med
  `UI.CreateButton` og `UI.RowHighlight` (UI/Frame.lua), så de følger med.
- Crafting: hver anden recipe-række er lidt lysere, og "+" er et guldtegn uden ramme (begge udseender).
- ESC lukker det (`UISpecialFrames`).
- Den sidst valgte fane huskes.

**Adgang:** `/gc`, minimap-knap (LibDBIcon, kan slås fra) og en knap i guild-vinduet.
- `/gc <tekst>` (alt, der ikke er en kommando) åbner Crafting med søgningen udfyldt: `/gc flask`. Et
  shift-klikket item (`/gc [Flask of the Titans]`) bliver til sit navn.
- Login-linjen i chatten ("v0.14.0 loaded ...") vises kun første gang og efter en opdatering.

**Huskede valg:** Fanernes flueben og sortering gemmes i `db.settings.filters` (`UI.Saved`): Roster
(Online only, filter, sortering), Crafting (Usable items, Online crafters only, sortering) og Mats
(Only my craft list). Søgetekst og valgt kategori huskes ikke.

**Roster:**
- Hver række har:
  - online-prik
  - navn i class-farve, og for alts "(alt of Bob)"
  - rolle-ikon
  - level
  - profession-ikoner med rank
- Medlemmer uden addonen er grå.
- Rækkefølge: online først, derefter dem med addonen (i en guild med flere hundrede medlemmer drukner
  de ellers), derefter den valgte kolonne. Klik på et kolonnenavn sorterer; en pil viser den aktive
  kolonne og retningen.
- Toppen har søgefelt (med x og Esc-ryd som de andre faner), filter (rolle/profession) og "Online
  only". Søgningen dækker navn, main, class, rolle og professions ("alch", "priest", "tank"); flere ord
  skal alle passe.
- Højreklik giver kun det, der giver mening for rækken: Whisper (ikke på en selv), Invite (kun online,
  ikke en selv), Show recipes (åbner Crafting med personen valgt under "By crafter"), og på ens egen
  række Set role med "(current)" ud for det nuværende valg. "Set as main" vises på ens andre chars.
  Venstreklik gør ingenting (en direkte whisper på venstreklik var irriterende).
- Tooltippen viser for offline medlemmer "Last online: 3 days ago" og guild-noten, hvis der er en.

**Crafting** (som auktionshuset; brugeren bad i v0.14 om, at fanen ligner AH mest muligt, og valgte
layoutet ud fra mockups: én linje pr. recipe, filterlinje med "Usable items" og Reset):
```
+------------------------------------------------------------------------+
| [Search name or stats...  x] [ ] Usable items [ ] Online crafters only [Reset]
| Open Enchanting once, so the guild can see your recipes.   (kun når relevant)
|-------------------+----------------------------------------------------|
| All recipes   52  | Name ^                    Lvl  Crafters            |
| - Consumables 18  | [i] Flask of the Titans    50  Anna, Kim        [+]|
|     Flasks     4  | [i] Flask of Supreme Pow.  50  Anna          x2 [+]|
|     Potions   12  | [i] Major Healing Potion   45  Anna, Bob +2     [+]|
| + Armor       20  |                                                    |
| + By crafter   6  |                                                    |
+-------------------+----------------------------------------------------+
| 4 of 52 recipes · Consumables > Flasks                                 |
```
- Kolonner: **Name** (quality-farve), **Lvl** (required level; tom for enchants og ting uden krav, og
  hele kolonnen skjules, når intet på listen har et level, fra v0.16.0) og
  **Crafters** (korte navne, online i grøn og først, højst to og derefter "+N"; alle står i tooltippen
  og højreklik-menuen). Klik på en overskrift sorterer, klik igen vender; pilen viser den aktive.
  Crafters-sorteringen sætter det, en anden online kan lave nu, øverst. Ca. 18 rækker ad gangen.
- "x2" i grøn foran `[+]` betyder, at recipen står på ens craft-liste (tooltippen siger det også).
- **Usable items** (som i AH): kun det, ens level kan bruge. **Reset** rydder søgning, flueben og valgt
  kategori/person; sorteringen bliver.
- **By profession (fra v0.17.0, valgt af brugeren ud fra mockups):** punkt i venstre kolonne lige over
  "By crafter". Til højre én række pr. profession med kolonnerne **Profession | Crafters | Best | Online**
  (sorterbare; standard flest crafters først). Også professions, ingen i guilden har ("nobody in the
  guild"), så man kan se hullerne; fodlinjen nævner dem. Klik folder crafterne ud (online først, så
  højeste skill) med "300/300" og online/offline; klik på en crafter viser deres recipes, højreklik giver
  "Show recipes" og "Whisper". Søgefeltet matcher profession- eller personnavn (et træf på en person
  folder professionen ud), og "Online crafters only" tæller kun dem, der er online. Gathering-professions
  er med, selvom de ikke har recipes.
- **Post crafters to guild chat (fra v0.17.0):** i højreklik-menuen på en recipe her og på et item i
  Craft List. Poster samme linje som svaret på "!craft" (§8a).
- Shift-klik på et item i taskerne eller et link i chatten, mens chatboksen er lukket, sætter itemets
  navn i søgefeltet (som i AH). Det samme gælder Mats-fanens søgefelt. Efter-hook på
  `ChatEdit_InsertLink` (`Compat.HookLinkInsert`); spillet åbner selv "split stack" for stakke, og det
  vindue lukkes igen.
- Har man en crafting-profession, hvis vindue aldrig har været åbnet på denne char, står der en gul
  linje under filterlinjen (og én gang i chatten ca. 8 sek. efter login): uden et scan er der ingen
  recipes at dele, og intet andet fortalte en det. Listen rykker en linje ned, mens hintet vises.
- Kategorier bestemmes af item class/subclass, som er sproguafhængige:
  - Consumables: Flasks, Potions, Elixirs, Food & Drink, Bandages
  - Armor: Cloth, Leather, Mail, Plate, Cloaks, Shields
  - Weapons, Gems, Bags, Trade Goods og Ammo
  - Enchants deles op efter slot ud fra navnet: "Enchant **Bracer** - ...".
  - "By crafter" (online først) viser alt, hvad én person kan lave, i **profession-visning** (valgt af
    brugeren ud fra tre mockups): højre side grupperes pr. profession med rank ("TAILORING 287/375",
    primære først, så Cooking/First Aid) og derunder kategorier (underkategori for
    Consumables/Enchants som "Flasks", ellers hovedkategori som "Armor"), med de samme rækker og
    kolonner som ellers (uden Crafters, da alle rækker har samme crafter). Overskrifter folder ind/ud
    ved klik. Rosterens højreklik "Show recipes" åbner samme visning.
- Søgefeltet søger i navn og hele tooltip-teksten (stats, effekter, slot og type). Teksten læses med et
  skjult tooltip og caches. Flere ord skal alle passe, fx "flask tit" eller "fire res".
- Når man holder musen over en række, ser man den fulde item-tooltip med "Crafted by" og reagents.
  Reagents vises med "you have N" i grøn eller rød.
- Klik på items (Crafting, Craft List og Mats) som i resten af spillet: **højreklik** giver en menu med
  "Add to craft list" og "Whisper X", **shift-klik** linker itemet i chatten, og **ctrl-klik** viser det
  på ens egen char i dressing room. Et almindeligt venstreklik gør ingenting (en menu på venstreklik var
  irriterende i praksis).
- "Whisper X" åbner en whisper med færdig tekst, som man kan rette, før man trykker Enter:
  - Crafting: "Hi! Could you craft [Flask of the Titans] for me?" (enchants: "Could you do [...]").
  - Craft List, item: "Hi! Could you craft 2x [...] for me? I have the mats." (sidste del kun hvis Ready).
  - Craft List, mat: "Hi! Could you spare 4x [Linen Cloth]? I need it for Bolt of Linen Cloth." (antal =
    det, man mangler).
  - Mats: "Hi! Do you have any [Thorium Ore] to spare?"
- `[+]` lægger itemet på craft-listen; shift-klik lægger 5 på. Står recipen allerede på listen, har
  højreklik-menuen også "Remove from craft list". Der kommer ingen linje i chatten (fra v0.16.0);
  rækken viser selv "x2".
- Reagensernes navne bestilles, når rækkerne vises, og tooltippen vises igen, når de kommer, så der
  ikke står "Loading..." (fra v0.16.0).
- Whisper-menuerne (alle faner) foreslår ikke ens egne chars (fra v0.16.0).
- Søgefelterne (alle faner) har et lille "x", og Esc rydder søgningen.
- Mens item-navne hentes fra serveren (kold cache), står der "Loading recipes..." og ikke "Nothing here".

**Craft List** (personlig, account-wide i `db.craftList`):
- Grupperet pr. item (valgt af brugeren efter test i spillet, hvor én samlet mats-liste var uoverskuelig):
  hver item-række (lys baggrund) har antal, `[-] [+] [x]` og status til højre: "Ready" (grøn),
  "Missing N mats" (rød) eller "Reagents unknown". Lige under står itemets mats i kolonnerne
  **Have / Guild has**.
- Have skrives som i spillets eget profession-vindue (fra v0.16.0, valgt af brugeren ud fra en
  før/efter-skitse): "2/5" = man har 2, og itemet skal bruge 5. Skal bruge = antal × ceil(qty / made).
  Man har = den aktuelle chars tasker og bank (`GetItemCount`) plus egne alts fra seneste scan.
  Bruger flere items samme mat, fordeles beholdningen ovenfra og ned, så den ikke tælles to gange:
  det afgør Ready/Missing og farven (grøn = nok, rød = mangler), mens tallet altid er alt, man har.
  Derfor kan "6/5" stå i rød; tooltippen siger så "Set aside for items above".
- Toplinjen lægger behovet sammen på tværs af listen: "1 of 3 ready · still to get: 12 Veiled Crystal"
  (højst to mats, resten som "+N more").
- Guild has: op til tre andre (og guild banken) med antal, resten som "+N". Mangler man en mat, som
  ingen har, men som nogen kan crafte (fx Bolt of Linen Cloth til en vest), står der "Bob can craft it"
  eller "You can craft it", og højreklik giver "Add 4x to craft list" og whisper til crafteren. Ellers
  "Nobody in the guild".
- Item-rækken viser crafteren i samme kolonne: "Crafter: Anna +1" ("You", hvis man selv kan; ét navn
  og "+N", så rækken ikke bliver overlæsset; "No crafter in the guild", hvis ingen kan længere).
  Rækkefølge: en selv, derefter en af ens egne alts, derefter den første (online først). Kun det korte
  navn, uden "(alt of X)"; det fulde navn står i tooltippen og menuen.
- Øverst: "2 of 3 ready - 3 mats missing". Hover på et item viser tooltip med "Crafted by"; højreklik giver
  whisper til en crafter. Højreklik på en mat giver "Ask for X" til dem, der har den (online først).
- Items, der er Ready, er foldet sammen til én linje, så det, man mangler, står tydeligt. `+`/`-`-knappen
  foran itemet folder ud/ind (huskes resten af sessionen).
- `[-] [+]` ændrer antal med 1, shift-klik med 5 (shift-minus går ikke under 1). "Clear list" spørger først.
- **Fremskridt (fra v0.18.0, valgt af brugeren ud fra mockups, mulighed A):** item-rækken viser "3/20
  crafted" foran knapperne (grå ved 0, gul undervejs, grøn når færdig) og en tynd grøn bjælke nederst i
  rækken. `entry.done` tæller det, man selv crafter, efter det kom på listen: items fra loot-chatten
  ("You create: [item]x2.", `LOOT_ITEM_CREATED_SELF(_MULTIPLE)`), enchants fra `UNIT_SPELLCAST_SUCCEEDED`
  (spell-ID = nøglen). Mats regnes kun for resten (`Data.CraftListLeft`), også i toplinjen og trackeren.
  Færdige poster bliver stående som "Done" (grøn, uden mat-rækker) med én linje i chatten,
  "[item]: 20/20 crafted. Done!"; højreklik "Craft again (0/20)" nulstiller. Flere crafts end ønsket
  tæller ikke over antallet; et lavere antal end craftet gør posten færdig.
- **Tracker (fra v0.17.0, valgt af brugeren ud fra mockups):** knappen "Tracker" (og `/gc tracker`) åbner
  et lille vindue i tooltip-stil, "Still to get", med de mats, listen mangler i alt, have/need ("0/1" med
  rødt). Højst 10 rækker + "+N more". Kan flyttes (`settings.trackerPos`), bliver stående, når
  hovedvinduet lukkes, og åbner igen ved login (`settings.tracker`). Når alt er samlet, lukker det sig
  selv med én linje i chatten (ingen linje, når alt er craftet). Opdateres ved taskeændringer, data fra
  guilden og item-navne. Fra v0.18.0: shift-klik på en række sætter navnet i auktionshusets søgefelt
  (`Compat.AuctionSearch`: `AuctionHouseFrame.SearchBar` på Mainline, `BrowseName` i Classic), eller
  linker det i chatten, hvis chatboksen er åben. Det gælder alle vores shift-klik (`Compat.InsertLink`).

**Mats** (fra v0.16.0 i samme stil som Crafting, valgt af brugeren ud fra en før/efter-skitse):
- Én linje pr. mat med kolonnerne **Name** og **Who has it**: "Garrosh 129, Uther 3 +1 · Guild bank 200"
  (korte navne, online i grøn, højst fire og derefter "+N"). Klik på en overskrift sorterer; "Who has
  it" sorterer efter, hvor meget der er i alt (mest først), uden at tallet vises. Sorteringen huskes.
- Den char, man selv spiller, er ikke med (det står i taskerne); ens alts er. Samme regel som
  "Guild has" i item-tooltips.
- Tooltippen har resten: fulde navne, tasker/bank, hvornår hver kilde sidst er opdateret, og hvad man
  selv har.
- "Share my mats" slår deling til og fra.
- "Only my craft list" viser kun de mats, ens craft-liste skal bruge.

## 8. Tooltip

- `Compat.HookItemTooltip` bruger `TooltipDataProcessor`, hvis det findes, og ellers
  `OnTooltipSetItem`. Den tilføjer "Crafted by: X, Y (+n)" på craftede items (højst fire navne).
  Online-navne står i grøn og offline-navne i grå.
- `/gc tooltip on|off` (fra v0.15.0, gemt i `settings.tooltip`) slår linjerne fra på spillets
  item-tooltips. I addonens eget vindue vises de stadig.
- På mats vises "Guild has: X 40, Guild bank 200" ud fra delte mats, ens alts og guild bank. Den char,
  man selv spiller, er ikke med (det står allerede i taskerne).
- **Kendt begrænsning:** Recipe-, pattern- og formula-items kan ikke mappes til deres produkt via API'et.
  Det løses med en lille statisk tabel senere, eller udelades.

## 8a. "!craft <item>" i chatten (fra v0.16)

Ønsket af en spiller på CurseForge. Format valgt af brugeren ud fra mockups (én linje, online før
offline):

```
[Guild] Upn: !craft titans
[Guild] Pepsi: [Flask of the Titans]: online Anna, Bob - offline Carl, Dave +2
[Guild] Pepsi: 3 matches: Flask of the Titans, Flask of Supreme Power, Flask of Pure Death. Be more specific.
[Guild] Pepsi: Nobody with GuildCrafters can craft "dragonscale cloak".
```

- Linjen skal starte med `!craft` (store/små bogstaver er ligegyldige). Et item- eller enchant-link
  slås op på ID og genbruges i svaret; tekst matcher recipe-navne (præcist navn først, ellers alle ord).
  Højst 5 navne + "+N", højst 3 navne ved flere træf, aldrig over 255 bytes. Testfigurer fra
  `/gc debug fake` kommer aldrig med.
- **Kun én svarer:** alle online addon-brugere i guilden sorteres efter navn; hver venter
  1 s + 1,5 s pr. plads foran sig (+ op til 0,5 s jitter). Den, der svarer, sender `ANS` før chatlinjen,
  og de andre dropper deres svar. Er den første i kamp, i en instance (dungeon, raid, battleground,
  arena: guild-addon-beskeder kommer ikke altid frem der) eller har slået svar fra, svarer den næste.
  Ser man en andens svar på samme spørgsmål i guild-chatten, dropper man også sit eget (sikring for et
  tabt `ANS`). To svar er "det samme", når de handler om samme recipe (item-/enchant-ID eller navn foran
  ": online"/": offline"), eller når "N matches"/"Nobody"-linjen er ens; navnene må gerne være
  forskellige, fordi hver klient ser sin egen online-status.
  Samme spørgsmål fra samme spiller besvares kun én gang inden for 15 s.
- **Whisper:** "!craft <item>" som whisper til en med addonen giver svaret som whisper, kun til
  guild-medlemmer. Kommer den i kamp, svares der efter kampen.
- `/gc answer on|off` (gemt i `settings.answer`, til som standard): fra = man svarer aldrig selv.
- Chatlinjen sendes med `Compat.SendChat` (`C_ChatInfo.SendChatMessage` på Retail, ellers
  `SendChatMessage`), i `pcall`. Om Mainline/Forever tillader addons at sende i guild-chatten, er
  ikke set i spillet endnu.

## 9. Mats-deling

- Kun crafting-mats tæller med: `GetItemInfo` classID Trade Goods (7) eller Reagent (5), og i TBC
  også Gems (3).
- **Tasker:** scannes ved `BAG_UPDATE_DELAYED` (debounced).
- **Bank:** scannes ved `BANKFRAME_OPENED`/`PLAYERBANKSLOTS_CHANGED` og caches.
- **Guild bank (kun TBC):** scannes ved `GUILDBANKFRAME_OPENED`/`GUILDBANKBAGSLOTS_CHANGED` for de
  faner, man kan se. Data deles altid, fordi de tilhører guilden.
- **Egne mats er opt-in og slået fra som standard.** Er delingen slået fra, sendes `mats` slet ikke.

## 10. Risici

1. **WoW Forevers API er ukendt.** Vi isolerer i Compat og tester ved launch.
2. **Disconnect ved for mange addon-beskeder.** Vi bruger ChatThrottleLib, jitter, deltaer via
   versioner og BULK-prioritet.
3. **`GetItemInfo` returnerer nil, når items ikke er cachet.** Al visning skal kunne klare async-load.
4. **Datamængden for mats** kan blive stor. Vi sender kun mats og kun ved versionsændringer.
5. **Enchanting-API'et kan variere** mellem clients. Derfor lytter vi på begge event-sæt.
6. **Blandede addon-versioner i guilden.** Vi bruger protokol-major, ignorerer ukendte felter og
   advarer om nye versioner.
7. **Relay-data kan være forældede eller forkerte.** Ejerens egne data vinder altid, når ejeren er online.

## 11. Build-rækkefølge

1. Scan egne professions (TradeSkill + Craft) og vis dem lokalt (`/gc debug dump`).
2. Libs + Comm + `HELLO` + roster-fane (inkl. medlemmer uden addon) + alt-kobling + rolle.
3. `REQ`/`DATA` recipe-sync, relay og søg-fane.
4. Tooltip-hook.
5. Mats: tasker, bank og guild bank, opt-in og mats-fane.

## 12. Test

- **Loopback:** Man modtager sine egne GUILD-addon-beskeder, så hele pipelinen kan testes alene.
- **`/gc debug fake N`:** laver N syntetiske guildmedlemmer med tilfældige data til test af UI og
  søgning. `/gc debug clear` fjerner dem igen.
- **`/gc debug dump`** viser DB-indhold, og **`/gc debug comm`** logger beskeder ind og ud.
- **Multi-client:** En guildven kører en dev-build. Testscenarier:
  - begge logger ind
  - den ene lærer en ny recipe
  - den ene logger ud, og en tredje henter data via relay
- **Simulator:** `python tools/sim/sim.py` (kræver `pip install lupa`) kører den rigtige addon-kode,
  inkl. AceComm/ChatThrottleLib, i flere Lua 5.1-runtimes. De kører mod en falsk WoW-API
  (`tools/sim/wowmock.lua`) og et fælles netværk. Scenarier:
  - sync af recipes, roller og guild bank
  - mats-deling til og fra
  - relay til en ny spiller, mens ejeren er offline
  - alts
  - UI-røgtest
  - klient uden guild
  - fremmede eller ødelagte beskeder
  - login-storm med 10 spillere
  - fra v0.15.0: udgivne 0.14-klienter i samme guild (kilden hentes med git fra tagget `v0.14.0`),
    gemte data i 0.14-format, tysk og ukendt klientsprog, tomme gemte data over for høje versioner,
    oprydning (forladt medlem med en 0.14-klient, der bliver ved med at relaye; login før rosteren er
    indlæst; roster kun med online-medlemmer; lukket overskrift i Skills; to ugers pause), kamp og
    encounter-lockdown (også rækkefølgen af beskeder lige efter kampen), `/gc tooltip`, `/gc sync`,
    statuslinjen og sikringerne omkring oprydning (scenarie 23)
  - fra v0.16.0: "!craft" i guild-chatten og som whisper, kun én svarer, også med en 0.15-klient i
    guilden (scenarie 25)
  - fra v0.17.0: By profession, Post crafters to guild chat, `/gc scale` + Ctrl+hjul og trackeren
    (scenarie 26)
  - fra v0.19.0: `/gc skin modern` på begge klient-familier, med hele rundturen (scenarie 30)
  - `python tools/sim/loadtest.py` måler én klient i en guild med 600 medlemmer (10 eller 200 med
    addonen): roster, søgning, tooltip, store payloads og login. Kører ikke i CI.
  
  Kør den efter hver ændring i sync-logikken.
- `/console scriptErrors 1` er slået til under udvikling.
