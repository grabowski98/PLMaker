# Experimental features (version 2.1, coming soon)

[Polski](eksperymentalne.md) | English

> [!NOTE]
> These features are being tested (since version 2.1.0). Each of them is off by default. This description may still
> change. The plugin's user interface is in Polish only; menu names are given in Polish with the
> English meaning next to them.

All of them are under **Ustawienia → Zaawansowane → Funkcje eksperymentalne** (Settings → Advanced →
Experimental features). Each has one switch and **is off by default**. With everything off, PLMaker
works like the stable release: no threads, ports or timers start, and the experimental modules are not
even loaded. The tests `tests/test_exp_lifecycle.py` and `tests/test_exp_integration.py` check this.

API keys, tokens, passwords and PINs go into files with mode 0600 (`/etc/enigma2/plmaker/extras.json`,
`sources_backup.json`, `state.json`), never into `/etc/enigma2/settings` or the log. Changes take
effect as soon as you save (green). The exception is the entries in the programme menu: catch-up and
recording appear after a restart of the receiver.

After a test installation, please send `/tmp/plmaker.log`. The credentials in it are masked, but read
it again before you send it (see [SECURITY.md](../SECURITY.md)).

## Screenshots

<table>
  <tr>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/funkcje-eksperymentalne.png"><img src="screenshots/eksperymentalne/funkcje-eksperymentalne.png" alt="Experimental features screen: stream relay, backup provider, parental lock" width="400"></a><br><sub>Settings → Advanced → Experimental features</sub></td>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/panel-www-ustawienia.png"><img src="screenshots/eksperymentalne/panel-www-ustawienia.png" alt="Web panel settings; address and PIN covered" width="400"></a><br><sub>Web panel: settings (address and PIN covered)</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/epg-archiwum-menu.png"><img src="screenshots/eksperymentalne/epg-archiwum-menu.png" alt="Programme menu in the TV guide with PLMaker entries: record programme, recordings, play from archive" width="400"></a><br><sub>TV guide: INFO, then MENU</sub></td>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/panel-www-telefon.png"><img src="screenshots/eksperymentalne/panel-www-telefon.png" alt="Web panel on a phone: PIN login" width="220"></a><br><sub>Web panel on a phone: login</sub></td>
  </tr>
</table>

## Features

| Feature | What it does | How to check it | Known limits |
|---|---|---|---|
| **Stream relay** | Live channels go through a local buffer at `127.0.0.1:8765` (24 MB by default, playback starts after 4 s). When the connection drops, the relay reconnects by itself, and meanwhile the player gets data from the buffer. | Switch it on and change to an IPTV channel; the log shows „Przekaźnik [token]: start kanału”. Unplug the internet for a moment: the picture should come back without restarting the channel. | Live channels only (not movies). If the port is taken, a message appears and the relay does not run. It gives up after `relay_give_up_s` (90 s). |
| **Backup provider** | When a channel at the main provider does not come back after N watchdog retries (2 by default), it plays the same channel from a second provider. After 10 min it tries to go back to the main one. | Enter the backup link, switch it on and update the channels (this builds a channel map). Block the main provider's server on your router. | Channels are matched by name. A channel with no counterpart at the backup provider does not switch. |
| **Parental lock** | 18+ bouquets and categories, and bouquets you choose, need a 4-digit PIN (only a hash is stored). Unlocking lasts 1 h or until standby. Switching the lock off and changing the list also need the PIN. After 5 wrong PINs it locks for 5, 10, 20… min. | Set a PIN and open an 18+ category in the Player. In „Szukaj” (Search), movies from locked categories are hidden. | TV channels are protected by Enigma's own parental control (the option „Użyj kontroli rodzicielskiej Enigmy” plus parental control switched on in Enigma); without it the channel list does not ask for a PIN. „Kontynuuj”, „Ulubione” and „Nowe odcinki” show what someone already watched or added after entering the PIN. |
| **Catch-up from the TV guide** | On a past programme: INFO, then MENU, then „PLMaker: odtwórz z archiwum” (play from archive; the provider's catch-up). | Restart the receiver after switching it on. Pick a channel with an archive and a programme from an hour ago. | Xtream panels and channels with `tv_archive` only. Until the restart the entry stays in the menu even when switched off (it then says „Funkcja jest wyłączona”). |
| **Recording IPTV channels** | INFO on a programme, then MENU, then „PLMaker: nagraj audycję” (record programme). 2 min margin before and 5 min after. It records with an Enigma timer or with PLMaker's own writer (`.ts` + `.meta`); the „Nagrania PLMaker” list lets you cancel and delete. | Restart the receiver after switching it on. Schedule a short programme and check the file in the recordings folder. | Account with 1 connection: recording waits until you switch to the recorded channel. If the disk is not mounted, it waits and does not write to flash. A full disk ends the recording with an error. |
| **New episodes** | Once a day, after the movie and series refresh (nightly or by hand), it checks your favourite series. It shows a message and a „Nowe odcinki ›” row on the Player start screen (OK plays, MENU removes from the list). | Add a series to favourites and wait for the refresh. The first check only remembers the current state. | Checked at most once every 20 h. Watched episodes disappear from the list. |
| **OpenSubtitles subtitles** | During a movie, MENU, then „Napisy z OpenSubtitles…”. Downloads an `.srt` file and converts it to UTF-8. | Enter a free API key (opensubtitles.com: account, then „API consumers”), optionally a login for a higher limit. | OpenSubtitles daily download limit (higher with an account). Without a key the feature only tells you where to enter it. |
| **Web panel** | A page for your phone on the local network (`http://receiver-IP:8780`, a 6-digit PIN shown on the TV). Shows the status, changes the source, starts an update and a test. Offers `/api/status?token=…` for Home Assistant. It can also appear in **OpenWebif → Dodatki (Extras) → PLMaker** (`http://receiver-IP/plmaker`, after a receiver restart, also through your HTTPS proxy to OpenWebif); the separate port can then be switched off. | Switch it on, read the address and PIN under „Adres i PIN panelu ›”, log in from your phone. | Private (LAN) addresses only. Limit of 5 wrong PINs per address. Changing the PIN logs phones out. No HTTPS (home network only). |
| **Notifications** | Telegram (bot token and chat ID) or a Home Assistant webhook: account ends in N days, an update failed, the picture does not come back. | Enter the token and chat ID, then use „Wyślij test powiadomień” (send a test notification) in the web panel. | Rate-limited so the chat is not flooded. Without internet the notification is lost. |
| **Updates through the package manager** | Adds `/etc/opkg/plmaker-feed.conf` (a feed on GitHub Pages). New versions show up in „Aktualizacja oprogramowania” (Software update). | Switch it on, then `opkg update` and `opkg list-upgradable`. | The project maintainer has to publish the feed first (see [feed.en.md](feed.en.md)). Only stable releases go into the feed. |
| **Server speed test** | In „Status konta” (Account status), the entry „Test prędkości serwera”: 10 s of a movie from „Kontynuuj” (not a live channel – the server sends it only at picture pace). The result in Mbit/s is compared with what is needed: SD 2.5, HD 5, Full HD 8, 4K 25 Mbit/s. Optionally a hint about a VPN (for example on the router) when the server is not fast enough for Full HD. | Switch it on, open Account status and choose the test. The IPTV channel you are watching stops for 10 s and comes back by itself. | Measures one stream at one moment, and the result also depends on your own connection. A channel watched through the relay: the relay frees its connection right away for the test. |

## Installer and the `plmaker` command

In version 2.1, before the restart question, the installer asks: **„Wklej link od dostawcy (M3U,
get.php albo http://host:port) – Enter = pomiń”** (paste the provider link; Enter skips). The pasted
link is not shown on screen (like a password) and is not logged; for a bare panel address
`http://host:port` it also asks for the username and password. The link is stored only in
`/etc/enigma2/plmaker/sources.json` (mode 0600), and after the restart PLMaker **runs the first
channel update by itself** (without asking about removing other bouquets; new bouquets go below the
existing ones) and shows a short message. Without questions: `PLMAKER_LINK='http://…' sh install.sh -y`
(for `http://host:port` also `PLMAKER_USER` and `PLMAKER_PASS`); with `-y` and without this variable
the installer skips the link.

The package also installs the `plmaker` command in the receiver's console:

| Command | What it does |
|---|---|
| `plmaker link` | paste the provider link (hidden), saved as in the wizard; then „Zaktualizować kanały teraz? [T/n]” (update the channels now?) |
| `plmaker update` | updates the channels in the running Enigma (progress and result on the TV) |
| `plmaker update media` | updates movies and series |
| `plmaker status` | version, last update, number of channels, account expiry (no network, no credentials) |
| `plmaker help` | help |

`plmaker update` leaves a request in the file `/tmp/plmaker.trigger`; the plugin checks it every
5 seconds (this works with all experimental features off too).

## For testers

- Tests: `python -m pytest tests -q`. The experimental features are covered by `tests/test_exp_*.py`,
  and the fixes from the 2.1 audit by `tests/test_audit_2_1.py`.
- Package: `python packaging/build_ipk.py`, the file goes to `packaging/dist/`.
