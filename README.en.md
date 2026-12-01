<p align="center">
  <img src="docs/logo.png" alt="PLMaker logo: a dot-matrix display reading PL Maker" width="480">
</p>

# PLMaker

A plugin for Enigma2 receivers that turns one link from your IPTV provider into tidy Polish channel
bouquets with a TV guide and channel logos, and shows movies and series in its own browser with
a player.

[Polski](README.md) | English

[![Latest release](https://img.shields.io/github/v/release/grabowski98/PLMaker?label=release)](https://github.com/grabowski98/PLMaker/releases/latest)
[![CI](https://github.com/grabowski98/PLMaker/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/grabowski98/PLMaker/actions/workflows/ci.yml)
[![License: GPL-2.0-or-later](https://img.shields.io/badge/license-GPL--2.0--or--later-blue)](LICENSE)
[![Enigma2: OpenATV 7.x](https://img.shields.io/badge/Enigma2-OpenATV%207.x-orange)](#requirements)

> [!NOTE]
> The plugin's user interface is in Polish only. Menu names below are given in Polish, with the
> English meaning next to them. The Polish [README.md](README.md) is the reference text.

> [!IMPORTANT]
> **PLMaker is a tool, not an IPTV service.** The plugin contains and provides no channels, streams,
> playlists or credentials. It only organises the list you already have from your own provider. Use
> it only with legal sources you are entitled to.

> [!WARNING]
> **Hobby project, provided AS IS, without any warranty.** You use it at your own risk. PLMaker backs
> up the bouquets before every change, but your own backup of the receiver settings does no harm.

## Screenshots

<table>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/menu-glowne.png"><img src="docs/screenshots/menu-glowne.png" alt="PLMaker main menu: list of functions and the state of channels, movies and the account" width="400"></a><br><sub>Main menu: channels, movies and account at a glance</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/ustawienia.png"><img src="docs/screenshots/ustawienia.png" alt="Settings: provider, bouquets, TVP3, TV guide, automatic update, picture watchdog" width="400"></a><br><sub>Settings</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/pilnowanie-obrazu.png"><img src="docs/screenshots/pilnowanie-obrazu.png" alt="Watchdog settings: freeze threshold, first retry, retry time, free connection check" width="400"></a><br><sub>Picture watchdog</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/wiecej-opcji.png"><img src="docs/screenshots/wiecej-opcji.png" alt="More options: preview changes, info and log, plugin update, wizard, clean-up" width="400"></a><br><sub>More options</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/player-start.png"><img src="docs/screenshots/player-start.png" alt="PLMaker Player: continue watching, search, movies, series, TV archive, favourites, downloads" width="400"></a><br><sub>PLMaker Player: start screen</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/status-konta.png"><img src="docs/screenshots/status-konta.png" alt="Account status: account active, connections, server response time" width="400"></a><br><sub>Account status</sub></td>
  </tr>
</table>

The screenshots come from a Zgemma H11.S receiver with OpenATV 7.5.1. The provider address, the
account dates and numbers, movie titles, posters and the provider's category names are covered with
solid boxes.

## Who it is for

Owners of an Enigma2 receiver (OpenATV) with an IPTV subscription that includes Polish channels, who
want those channels in the channel list like ordinary satellite channels: in Polish, in a sensible
order, with a TV guide and logos, without editing files by hand. You paste the link from your
provider once; PLMaker does the rest and refreshes it every night.

## What PLMaker does

Paste **one link** (M3U, `get.php`, or an Xtream panel address with username and password) and PLMaker:

- **builds Polish bouquets**, either as the provider's categories or by theme (general, news, sport,
  movies, kids…), without RAW/HD/UHD duplicates, empty PPV entries or `###` headers. It orders the
  channels by Polish channel numbering, adds regional TVP3 for chosen cities, a favourites bouquet,
  a separate bouquet for foreign channels and a word blacklist.
- **Adds the TV guide (EPG)** through EPGImport: Polish sources first, fallback sources only for the
  gaps. The import runs daily in the background and after the receiver starts.
- **Fetches Polish picons** (channel logos): the better of the provider's logo and the one from
  a reference Polish map. It never overwrites files it did not create.
- **PLMaker Player:** a movie and series browser for Xtream panels with a player that seeks (also
  with number keys), resumes, plays the next episode, switches the audio track and subtitles, plays
  the TV archive (catch-up) and downloads to disk.
- **Watches the picture (watchdog):** when a channel or a movie freezes, PLMaker restarts it.
- **Shows the account status:** expiry date, number of connections and a warning before the
  subscription ends.
- **Updates itself:** the channels every night (at 04:30 by default, postponed while someone is
  watching), and the plugin from GitHub Releases, with a SHA-256 check and a settings backup before
  the installation.

## Requirements

| What | Notes |
|---|---|
| OpenATV 7.x with Python 3 | tested on OpenATV 7.5.1 (Python 3.12) on a Zgemma H11.S; other images are untested |
| `enigma2-plugin-extensions-epgimport` | needed for the TV guide |
| `enigma2-plugin-systemplugins-serviceapp` | **recommended**: service type 5002 (exteplayer3); without it, 4097 is used |
| `python3-requests`, `python3-pillow` | recommended; Pillow scales the picons down |
| an Xtream panel (link with username and password) | needed for PLMaker Player, the TV archive and the account status; a plain M3U list is enough for the bouquets |

opkg offers the recommended packages by itself (the `Recommends` field).

## Installation

### One line

Paste this single line into the receiver's console and press Enter:

```sh
wget -qO- https://raw.githubusercontent.com/grabowski98/PLMaker/main/install.sh | sh
```

The installer explains every step in Polish and asks nothing it does not need. It checks the
receiver (image, Python 3, free space, internet, date), downloads the latest release from GitHub and
checks its SHA-256 sum, installs missing packages (asks before the optional ones), backs up
`/etc/enigma2`, `/etc/epgimport` and `/etc/tuxbox` (to HDD/USB, as a last resort to `/tmp`),
installs the plugin and offers a full restart of the receiver. It does not upgrade the system,
remove packages or change channels. Log: `/tmp/plmaker-install.log`.

Options go after `sh -s --`, for example `... | sh -s -- --dry-run`:

| Option | What it does |
|---|---|
| `--dry-run` | only checks the receiver and the release, changes nothing |
| `-y` | no questions (default answers, restarts the receiver at the end) |
| `--uninstall` | removes the plugin; settings, bouquets and picons stay |

In version 2.1, before the restart question, the installer asks for the provider link (the pasted
link is not shown on screen and is not logged), and after the restart PLMaker runs the first channel
update by itself. Without questions: `PLMAKER_LINK='http://…' sh install.sh -y`. Details:
[docs/eksperymentalne.en.md](docs/eksperymentalne.en.md#installer-and-the-plmaker-command).

Without access to GitHub: `PLMAKER_IPK=/tmp/enigma2-plugin-extensions-plmaker_<version>_all.ipk sh install.sh`
(if a `SHA256SUMS` file lies next to it, the sum is checked).

**How to open the receiver's console** (one way is enough):

- **OpenWebif in a browser:** type the receiver's IP address into a browser on your computer or
  phone (for example `http://192.168.1.50`; you find the address in Menu → Setup → Network), open the
  **Terminal** tab and log in as `root` (the receiver's password; empty by default on many images).
- **SSH from a computer:** on Windows start PuTTY (or type `ssh root@192.168.1.50` in PowerShell) and
  connect to the receiver's IP address as `root`. In PuTTY, a right click pastes.

### The `plmaker` command (2.1)

The 2.1 package installs the `plmaker` command in the receiver's console:

| Command | What it does |
|---|---|
| `plmaker link` | paste the provider link (hidden), saved as in the wizard; then „Zaktualizować kanały teraz? [T/n]” (update the channels now?) |
| `plmaker update` | updates the channels in the running Enigma (progress and result on the TV) |
| `plmaker update media` | updates movies and series |
| `plmaker status` | version, last update, number of channels, account expiry (no network, no credentials) |
| `plmaker help` | help |

`plmaker update` leaves a request in the file `/tmp/plmaker.trigger`; the plugin checks it every
5 seconds (this works with all experimental features off too).

### From an .ipk file (opkg)

1. Download `enigma2-plugin-extensions-plmaker_<version>_all.ipk` from
   [Releases](https://github.com/grabowski98/PLMaker/releases/latest). You can check the file
   against `SHA256SUMS` from the same release.
2. Copy the file to `/tmp` on the receiver (FTP/SCP) or download it on the receiver itself:

   ```sh
   cd /tmp
   wget https://github.com/grabowski98/PLMaker/releases/latest/download/enigma2-plugin-extensions-plmaker_2.1.2_all.ipk
   ```

3. Install it and restart the receiver:

   ```sh
   opkg install /tmp/enigma2-plugin-extensions-plmaker_2.1.2_all.ipk
   reboot
   ```

   Always do a full restart of the receiver. A GUI restart alone keeps the old modules in memory
   (and can freeze a Zgemma H11.S).

### Updating the plugin

**PLMaker → Więcej opcji (More options) → Aktualizacja wtyczki (Plugin update).** PLMaker checks the
latest release on GitHub (also once a day by itself), shows the list of changes, downloads the
`.ipk`, checks the SHA-256 sum from `SHA256SUMS`, backs up `/etc/enigma2` and `/etc/epgimport` (to
HDD or `/tmp`), installs the package with opkg and offers a full restart of the receiver. The same
screen also installs an `.ipk` file copied by hand to `/tmp`, `/media/hdd` or `/media/usb`. Test
versions (pre-releases) are offered only when that option is on.

## First start

1. **Plugins → PLMaker** (or the **PLMaker** entry in the main menu). The first time, a wizard opens.
2. Enter the link from your provider: M3U, `get.php?username=…&password=…`, or `http://host:port`
   with the username and password separately. PLMaker detects the type of source by itself. Typing
   with the remote is painful, so the easiest ways are:
   - **a file over FTP:** save the link in a text file (one line) and upload it as
     `/etc/enigma2/plmaker/playlists.txt` (FileZilla or WinSCP, user `root`); the wizard finds it by
     itself;
   - **a USB stick:** a file `plmaker_link.txt` in the top folder of a USB stick or disk;
   - **from another plugin:** blue „Wczytaj z pliku” (Load from file) takes the link from
     BouquetMakerXtream or XStreamity.

   **Yellow: connection test.**
3. Choose the bouquets (the provider's categories or themes) and the TVP3 cities, then answer three
   questions (TV guide, nightly update, movies and series).
4. The wizard asks whether to remove the existing IPTV bouquets of other plugins. „Nie” (No) adds the
   PLMaker bouquets below the existing ones.
5. **Aktualizuj kanały (Update channels).** Before anything is saved you see a preview of the
   changes; **green: Zastosuj (Apply)**.

## Settings

**PLMaker → Ustawienia (Settings)** (blue in the main menu). The main entries:

| Entry | What it sets |
|---|---|
| Dostawca (Provider) | link to the list, username and password, connection test |
| Bukiety kanałów (Channel bouquets) | which categories or themes go into the channel list |
| Wersje kanału (Channel versions) | only the best version (by quality order) or all of them |
| Kanały regionalne TVP3 (Regional TVP3) | cities for which regional TVP3 is added |
| Program TV (EPG) | guide sources, their order, download time |
| Filmy i seriale w bukietach (Movies and series in bouquets) | compatibility mode: movies as channels in bouquets (off by default) |
| Automatyczna aktualizacja (Automatic update) | daily channel update and movie refresh at a chosen time |
| **Pilnowanie obrazu (Picture watchdog)** | see below |
| Zaawansowane (Advanced) | player (5002/4097/5001), stream format, logos, cache, plugin updates; change only if you know what you are doing (blue restores the defaults) |

**Picture watchdog** under **Ustawienia → Pilnowanie obrazu**:

| Entry | Default | What it does |
|---|---|---|
| Pilnowanie obrazu (Picture watchdog) | Yes | when a channel or a movie freezes, PLMaker stops it and starts it again |
| Uznaj za zawieszony po (s) (Frozen after, s) | 10 | seconds without a moving picture before it counts as frozen (2–120); at least 8 s before the first picture |
| Pierwsza próba wznowienia po (s) (First retry after, s) | 10 | 0 = at once, like a channel switch (0–60) |
| Próbuj wznawiać przez (min) (Keep retrying for, min) | 5 | after this time PLMaker stops trying (1–30) |
| Sprawdzaj wolne połączenie u dostawcy (Check for a free connection) | Yes | for an account with 1 connection, asks the provider before each retry whether the old connection is free; waiting does not use up retries |

The watchdog does not get in the way of seeking in movies and the archive. After a receiver restart,
when Enigma has started nothing, a channel starts by itself.

## PLMaker Player

**PLMaker → PLMaker Player** (also in the Enigma main menu). It works with an Xtream panel; a plain
M3U list has no movie catalogue.

- **Kontynuuj oglądanie (Continue watching):** interrupted movies and episodes; OK resumes where you
  stopped.
- **Szukaj (Search)** (yellow): search that ignores Polish diacritics.
- **Filmy, Seriale (Movies, Series):** categories (Polish ones at the top), sorting (green), language
  filter (blue), poster and description in the details.
- **Archiwum TV (TV archive):** programmes from channels that have an archive at the provider.
- **Ulubione, Pobrane (Favourites, Downloads):** your own lists; downloads to HDD/USB with a queue,
  resuming and a free-space check.

While playing: seek with the arrows and the number keys (0 = 10 s, 1–9 = minutes), choose the audio
track and subtitles, next episode, resume. Movies started from the channel list (compatibility mode)
are resumed too.

## Experimental features

**Ustawienia → Zaawansowane → Funkcje eksperymentalne** (Settings → Advanced → Experimental features)
holds new features that are still being tested:

- **a buffering stream relay:** fewer stalls, the connection to the provider comes back by itself;
- **a backup provider:** when a channel at the main provider does not come back, the same channel
  starts from the backup one;
- **parental lock:** a PIN for 18+ bouquets and categories and for bouquets you choose;
- **catch-up and recording from the TV guide:** INFO on a programme, then MENU;
- **new episodes** of favourite series and **OpenSubtitles subtitles** during a movie;
- **a web panel for your phone** (PIN shown on the TV), also under **OpenWebif → Dodatki (Extras) → PLMaker**;
- **notifications** through Telegram and Home Assistant, **updates through the package manager** (opkg);
- **a server speed test** in „Status konta” (Account status): is the provider fast enough for Full HD
  and 4K.

**Every one is off by default**; without them PLMaker works exactly like the stable release. Keys,
tokens and passwords are kept in files with mode 0600, not in `/etc/enigma2/settings`. Catch-up and
recording from the programme menu work after a restart of the receiver.

<table>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/funkcje-eksperymentalne.png"><img src="docs/screenshots/eksperymentalne/funkcje-eksperymentalne.png" alt="Experimental features screen: stream relay, backup provider, parental lock" width="400"></a><br><sub>Experimental features</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/epg-archiwum-menu.png"><img src="docs/screenshots/eksperymentalne/epg-archiwum-menu.png" alt="Programme menu in the TV guide with PLMaker entries: record programme, recordings, play from archive" width="400"></a><br><sub>TV guide: catch-up and recording</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/panel-www-ustawienia.png"><img src="docs/screenshots/eksperymentalne/panel-www-ustawienia.png" alt="Web panel settings; address and PIN covered" width="400"></a><br><sub>Web panel: settings</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/panel-www-telefon.png"><img src="docs/screenshots/eksperymentalne/panel-www-telefon.png" alt="Web panel on a phone: PIN login" width="200"></a><br><sub>Web panel on a phone</sub></td>
  </tr>
</table>

What each feature does, how to switch it on and check it, and the known limits:
[docs/eksperymentalne.en.md](docs/eksperymentalne.en.md).

## Safety and privacy

- PLMaker **never reads or changes `lamedb`** and does not touch satellite, cable or terrestrial
  channels.
- It writes only its own `userbouquet.plmaker_*` files and its own lines in `bouquets.tv`. Other
  lines stay byte for byte; if a write would lose even one bouquet that is not its own, PLMaker
  aborts it.
- DVB bouquets can be removed only by **„Usuń wszystkie bukiety…” (Remove all bouquets…)**, when you
  choose the scope that includes satellite, cable and terrestrial and confirm it a second time.
- **Backups:** before every change to the bouquets or EPG files a copy is saved to
  `/etc/enigma2/plmaker/backup/<date>/`; restore it under **Kopie zapasowe (Backups)**. Before the
  package is installed or updated, the PLMaker settings are backed up (the last 5), and the updater
  also backs up `/etc/enigma2` and `/etc/epgimport`.
- The link, username and password are stored only in `/etc/enigma2/plmaker/sources.json` (mode
  0600). The log (`/tmp/plmaker.log`), the screens and the receiver's front display show them only
  masked.
- Stream addresses with the username are also in the bouquet files (`userbouquet.plmaker_*.tv`,
  0600); every IPTV list in Enigma2 works this way. **Do not share these files or the full Enigma
  log.**

How to report a security problem: [SECURITY.md](SECURITY.md).

## FAQ

**Does PLMaker give me access to channels?**
No. It is only a tool that organises the list you have from your provider. Without a link from your
provider it does nothing.

**Will it remove my satellite channels?**
No. See [Safety and privacy](#safety-and-privacy).

**Black screen or no picture.**
Switch the player (5002 ↔ 4097) under **Ustawienia → Zaawansowane** and update the channels. 5002
needs ServiceApp and exteplayer3. PPV channels broadcast only during events.

**The picture freezes.**
Check **Ustawienia → Pilnowanie obrazu**. For an account with 1 connection keep „Sprawdzaj wolne
połączenie u dostawcy” on and set the first retry to a few seconds.

**No TV guide.**
Check in EPGImport that the „PLMaker - …” sources are ticked and run the import by hand. Matching
takes a few minutes after the import.

**PLMaker Player is not available.**
It works only with an Xtream panel (a link with username and password). A plain M3U list has no
movie catalogue.

**Something went wrong. Where is the log?**
`/tmp/plmaker.log`, also under **Więcej opcji → Informacje i log (Info and log)**. The credentials
in it are masked, but read it again before you send it to anyone (see [SECURITY.md](SECURITY.md)).

**How do I uninstall it?**
First **Więcej opcji → Usuń bukiety PLMaker… (Remove PLMaker bouquets…)** (bouquets, EPG and
optionally picons), then `opkg remove enigma2-plugin-extensions-plmaker`.

**Does it work on OpenPLi and other images?**
It has not been tested. Reports from other images are welcome (with a log, without links).

## Legal note

PLMaker is only a tool for organising IPTV lists on your own receiver. It does not contain, provide,
sell or recommend any channels, lists, providers or credentials. Where the list comes from and
whether you are entitled to use it is the user's responsibility. Requests for lists, channels or
sources will be closed.

Channel names, logos and TV programmes belong to their owners. Enigma2, OpenATV, Zgemma, EPGImport,
ServiceApp, BouquetMakerXtream and XStreamity are names of their authors and are used only to
describe compatibility. This project is not affiliated with or endorsed by any of them.

## Contributing and documentation

- [CONTRIBUTING.md](CONTRIBUTING.md): tests (`python -m pytest tests -q`), building the package
  (`python packaging/build_ipk.py`), rules. It is in Polish, with an English summary at the top.
- [CHANGELOG.md](CHANGELOG.md): history of changes; [ROADMAP.md](ROADMAP.md): plans (both in Polish).
- [SECURITY.md](SECURITY.md): reporting security problems.

This is a hobby project. Questions and pull requests are welcome, in Polish or English, but there is
no promise of an answer or a fix within any time.

## Credits and data sources

- **Channel order** modelled on the **Bzyk83** list. The plugin contains only a derived order list
  (`data/order_pl.json`), no Bzyk83 files. Terrestrial channel numbers (LCN) collected from public
  tables (Wikipedia, davbol.com, dipol.com.pl).
- **Picons:** [tv-logo/tv-logos](https://github.com/tv-logo/tv-logos) (main) and
  [oe-alliance/PiconUpdater](https://github.com/oe-alliance/PiconUpdater) and
  [picons/picons](https://github.com/picons/picons) (fallback). The package contains no logo images;
  the receiver downloads them itself, for private use. Logos are trademarks of their owners.
- **TV guide:** iptv-epg.org, epgshare01.online, open-epg.com and (only when switched on by hand)
  epg.ovh; the data belongs to their authors and is imported by the EPGImport plugin.

## License

PLMaker is free software under the **GNU GPL version 2 or (at your option) any later version**
(`GPL-2.0-or-later`). Full GPL-2.0 text: [LICENSE](LICENSE).

© 2026 Grabowski98
