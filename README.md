# GuildCrafters

Guild-addon til WoW Classic-clients (TBC Anniversary / Classic Era / WoW Forever). Den viser, hvem der
er i guilden, hvilken rolle de spiller, og hvem der kan crafte hvad. Al data deles via addon-beskeder
i guilden, så der er ingen server.

## Installation

1. Installér [GuildCrafters fra CurseForge](https://www.curseforge.com/wow/addons/guildcrafters), fx med
   CurseForge-appen. Eller hent zip'en fra [Releases](https://github.com/dofinator/GuildCrafters/releases)
   og pak den ud i `World of Warcraft\_anniversary_\Interface\AddOns\`.
2. Genstart spillet. GuildCrafters skal stå på AddOns-listen.
3. Åbn hvert af dine profession-vinduer én gang, så addonen kender dine opskrifter.

## Brug

| | |
|---|---|
| `/gc` eller minimap-knappen | Åbn vinduet (Roster, Crafting, Craft List, Mats) |
| `/gc flask` | Søg direkte i Crafting. Shift-klik et item efter `/gc ` for at søge på dets navn |
| Crafting | Bygget som auktionshuset: kategorier til venstre, kolonner (Name, Lvl, Crafters) du kan sortere ved klik, og søgning på navn eller stats ("stamina", "fire res"). Shift-klik et item i taskerne for at søge på det. `+` tilføjer til din liste. Højreklik: whisper en crafter. Ctrl-klik: prøv det på. Shift-klik: link i chatten |
| Craft List | Dine ønsker, hver med crafter og mats: hvad du skal bruge, hvad du selv har, og hvem i guilden der har resten. "Ready" når du har det hele. Det, du crafter, tælles med ("3/20 crafted"), og mats regnes kun for resten. "Tracker" åbner et lille vindue med det, du stadig mangler |
| By profession | I Crafting: hver profession med antal crafters, højeste skill og hvem der er online, også dem ingen i guilden har |
| Tooltip | Hold musen over et item: "Crafted by ..." og "Guild has: ..." |
| `/gc mats on` | Del dine crafting-mats med guilden (fra som standard) |
| `!craft <item>` | Skriv det i guild-chatten (eller whisper det til en med addonen), så svarer addonen med, hvem der kan crafte det. Virker også med et shift-klikket item |
| `/gc answer on\|off` | Slå automatiske svar på `!craft` fra eller til for dig selv (til som standard; andre svarer stadig) |
| `/gc tooltip on\|off` | Slå "Crafted by" og "Guild has" på item-tooltips til eller fra |
| `/gc scale 1.2` | Gør vinduet større eller mindre (Ctrl + musehjul over vinduet virker også) |
| `/gc skin modern\|classic` | Fladt, mørkt vindue eller Blizzards eget udseende (standard). Er vinduet allerede åbnet, kræver det `/reload` |
| `/gc tracker` | Det lille vindue med de mats, din craft-liste mangler. Shift-klik på en mat søger efter den i auktionshuset |
| `/gc sync` | Bed guilden om nye data nu. Statuslinjen nederst til højre i vinduet viser, hvornår der sidst kom noget |
| `/gc role tank\|healer\|dps\|auto` | Ret din rolle, hvis gættet er forkert |
| `/gc main <navn>` | Vælg hvilken af dine chars, der er din main |
| `/gc forget <profession>` | Fjern en profession, du har droppet (sker også af sig selv efter 7 dage) |
| `/gc help` | Alle kommandoer |

Se [SPEC.md](SPEC.md) for design og protokol.

## Udvikling

```
pip install lupa
python tools/sim/sim.py
```

Simulatoren kører addonen i flere falske WoW-klienter og tjekker sync, relay, mats, alts og UI, også
sammen med den udgivne 0.14 (hentes med git fra tagget `v0.14.0`, så tags skal være hentet).
`python tools/sim/loadtest.py` måler én klient i en guild med 600 medlemmer.

### Testudgave i spillet

Den udgivne addon installeres fra CurseForge i `AddOns\GuildCrafters`. Koden i repoet køres ved siden
af som **GuildCraftersTest**: et link fra spillets AddOns-mappe til `GuildCrafters/` i repoet, som
indlæses via `GuildCraftersTest.toc`.

```
mklink /J "C:\Program Files (x86)\World of Warcraft\_anniversary_\Interface\AddOns\GuildCraftersTest" "<repo>\GuildCrafters"
```

- Slå kun én af de to til på AddOns-listen. Er begge slået til, kører den udgivne, og testudgaven
  skriver i chatten, at den ikke kører.
- Ændringer i repoet er live efter `/reload`. Vinduet hedder "GuildCrafters [TEST]".
- Testudgaven gemmer sine data for sig (`SavedVariables\GuildCraftersTest.lua`).
- `GuildCraftersTest.toc` skal liste de samme filer og samme `Interface`/`Version` som
  `GuildCrafters.toc`; simulatoren fejler, hvis de to løber fra hinanden. Den kommer ikke med i pakken
  til CurseForge.
