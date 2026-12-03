<p align="center">
  <img src="docs/logo.png" alt="Logo PLMaker: wyświetlacz z kropek z napisem PL Maker" width="480">
</p>

# PLMaker

Wtyczka do dekoderów z Enigma2, która z jednego linku od dostawcy IPTV robi uporządkowane polskie
bukiety kanałów z programem TV i logo, a filmy i seriale pokazuje we własnej przeglądarce
z odtwarzaczem.

Polski | [English](README.en.md)

[![Najnowsze wydanie](https://img.shields.io/github/v/release/grabowski98/PLMaker?label=wydanie)](https://github.com/grabowski98/PLMaker/releases/latest)
[![CI](https://github.com/grabowski98/PLMaker/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/grabowski98/PLMaker/actions/workflows/ci.yml)
[![Licencja: GPL-2.0-or-later](https://img.shields.io/badge/licencja-GPL--2.0--or--later-blue)](LICENSE)
[![Enigma2: OpenATV 7.x](https://img.shields.io/badge/Enigma2-OpenATV%207.x-orange)](#wymagania)

> [!IMPORTANT]
> **PLMaker to narzędzie, a nie usługa IPTV.** Wtyczka nie zawiera i nie udostępnia żadnych kanałów,
> strumieni, list ani danych dostępowych. Porządkuje wyłącznie listę, którą masz już od swojego
> dostawcy. Używaj jej tylko z legalnymi źródłami, do których masz prawo.

> [!WARNING]
> **Projekt hobbystyczny, udostępniony w obecnym stanie (AS IS), bez żadnej gwarancji.** Używasz go
> na własne ryzyko. Przed każdą zmianą bukietów PLMaker sam robi kopię, ale własna kopia ustawień
> dekodera też nie zaszkodzi.

## Zrzuty ekranu

<table>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/menu-glowne.png"><img src="docs/screenshots/menu-glowne.png" alt="Menu główne PLMaker: lista funkcji i stan kanałów, filmów oraz konta" width="400"></a><br><sub>Menu główne: stan kanałów, filmów i konta</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/ustawienia.png"><img src="docs/screenshots/ustawienia.png" alt="Ustawienia: dostawca, bukiety, TVP3, program TV, aktualizacja, pilnowanie obrazu" width="400"></a><br><sub>Ustawienia</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/pilnowanie-obrazu.png"><img src="docs/screenshots/pilnowanie-obrazu.png" alt="Ustawienia pilnowania obrazu: próg zawieszenia, pierwsza próba, czas prób, wolne połączenie" width="400"></a><br><sub>Pilnowanie obrazu (watchdog)</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/wiecej-opcji.png"><img src="docs/screenshots/wiecej-opcji.png" alt="Więcej opcji: podgląd zmian, informacje i log, aktualizacja wtyczki, kreator, porządki" width="400"></a><br><sub>Więcej opcji</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/player-start.png"><img src="docs/screenshots/player-start.png" alt="PLMaker Player: kontynuuj oglądanie, szukaj, filmy, seriale, archiwum TV, ulubione, pobrane" width="400"></a><br><sub>PLMaker Player: ekran startowy</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/status-konta.png"><img src="docs/screenshots/status-konta.png" alt="Status konta: konto aktywne, połączenia, czas odpowiedzi serwera" width="400"></a><br><sub>Status konta</sub></td>
  </tr>
</table>

Zrzuty pochodzą z dekodera Zgemma H11.S z OpenATV 7.5.1. Adres dostawcy, daty i liczby z konta,
tytuły filmów, okładki i nazwy kategorii dostawcy są zasłonięte jednolitymi prostokątami.

## Dla kogo

Dla posiadaczy dekodera z Enigma2 (OpenATV), którzy mają abonament IPTV z polskimi kanałami
i chcą mieć je na liście kanałów jak zwykłe kanały satelitarne: po polsku, w sensownej kolejności,
z programem TV i logo, bez ręcznego edytowania plików. Wystarczy wkleić link od dostawcy; resztę
PLMaker robi sam i odświeża co noc.

## Co robi PLMaker

Wklejasz **jeden link** (M3U, `get.php` albo adres panelu Xtream z loginem i hasłem), a PLMaker:

- **buduje polskie bukiety** w układzie „jak u dostawcy” albo tematycznym (Ogólne, Informacyjne,
  Sport, Filmy, Dzieci…), bez duplikatów RAW/HD/UHD, pustych PPV i nagłówków `###`. Kanały ustawia
  według polskiej numeracji, dodaje regionalne TVP3 dla wybranych miast, własny bukiet ulubionych,
  osobny bukiet kanałów zagranicznych i czarną listę słów.
- **Podpina program TV (EPG)** przez EPGImport: najpierw polskie źródła, zapasowe tylko dla braków.
  Import działa codziennie w tle i po starcie dekodera.
- **Pobiera polskie picony** (logo kanałów): lepsze z dwóch, od dostawcy albo ze wzorcowej polskiej
  mapy. Nigdy nie nadpisuje cudzych plików.
- **PLMaker Player:** przeglądarka filmów i seriali z panelu Xtream z odtwarzaczem, który przewija
  (także skokami cyframi), wznawia, włącza następny odcinek, zmienia lektora i napisy, odtwarza
  archiwum TV (catch-up) i pobiera na dysk.
- **Pilnuje obrazu (watchdog):** gdy obraz kanału lub filmu stoi, PLMaker sam uruchamia go ponownie.
- **Pokazuje status konta:** datę ważności, liczbę połączeń i ostrzeżenie przed końcem abonamentu.
- **Aktualizuje się sam:** kanały co noc (domyślnie o 04:30, odkłada aktualizację, gdy ktoś ogląda),
  a wtyczkę z GitHub Releases, ze sprawdzeniem sumy SHA-256 i kopią ustawień przed instalacją.

## Wymagania

| Co | Uwagi |
|---|---|
| OpenATV 7.x z Pythonem 3 | testowane na OpenATV 7.5.1 (Python 3.12) na Zgemma H11.S; inne obrazy nie były sprawdzane |
| `enigma2-plugin-extensions-epgimport` | potrzebny do programu TV |
| `enigma2-plugin-systemplugins-serviceapp` | **zalecany**: typ usługi 5002 (exteplayer3); bez niego zostaje 4097 |
| `python3-requests`, `python3-pillow` | zalecane; Pillow zmniejsza picony |
| panel Xtream (link z loginem i hasłem) | potrzebny do PLMaker Player, archiwum TV i statusu konta; do samych bukietów wystarczy lista M3U |

Zalecane pakiety opkg zaproponuje sam (pole `Recommends`).

## Instalacja

### Jedną linijką

Wklej w konsoli dekodera jedną linijkę i naciśnij Enter:

```sh
wget -qO- https://raw.githubusercontent.com/grabowski98/PLMaker/main/install.sh | sh
```

Instalator po polsku tłumaczy każdy krok i o nic nie pyta bez potrzeby. Sprawdza dekoder (obraz,
Python 3, wolne miejsce, internet, datę), pobiera najnowsze wydanie z GitHuba i sprawdza jego sumę
SHA-256, doinstalowuje brakujące pakiety (o opcjonalne pyta), robi kopię `/etc/enigma2`,
`/etc/epgimport` i `/etc/tuxbox` (na HDD/USB, w ostateczności w `/tmp`), instaluje wtyczkę
i proponuje pełny restart dekodera. Nie aktualizuje systemu, nie usuwa pakietów i nie zmienia
kanałów. Log: `/tmp/plmaker-install.log`.

Opcje dopisuje się po `sh -s --`, np. `... | sh -s -- --dry-run`:

| Opcja | Co robi |
|---|---|
| `--dry-run` | tylko sprawdza dekoder i wydanie, niczego nie zmienia |
| `-y` | bez pytań (domyślne odpowiedzi, na końcu restart dekodera) |
| `--uninstall` | usuwa wtyczkę; ustawienia, bukiety i picony zostają |

W wersji 2.1 instalator przed pytaniem o restart prosi o link od dostawcy (wklejanego linku nie widać
na ekranie i nie trafia on do logu), a po restarcie PLMaker sam robi pierwszą aktualizację kanałów.
Bez pytania: `PLMAKER_LINK='http://…' sh install.sh -y`. Szczegóły:
[docs/eksperymentalne.md](docs/eksperymentalne.md#instalator-i-polecenie-plmaker).

Bez dostępu do GitHuba: `PLMAKER_IPK=/tmp/enigma2-plugin-extensions-plmaker_<wersja>_all.ipk sh install.sh`
(jeśli obok leży `SHA256SUMS`, suma zostanie sprawdzona).

**Jak otworzyć konsolę dekodera** (wystarczy jeden sposób):

- **OpenWebif w przeglądarce:** wpisz w przeglądarce na komputerze lub telefonie adres IP dekodera
  (np. `http://192.168.1.50`; adres znajdziesz w Menu → Ustawienia → Sieć), otwórz zakładkę
  **Terminal** i zaloguj się jako `root` (hasło dekodera; na wielu obrazach domyślnie puste).
- **SSH z komputera:** w Windows uruchom PuTTY (albo wpisz w PowerShell `ssh root@192.168.1.50`)
  i połącz się z adresem IP dekodera jako `root`. W PuTTY wkleja się prawym przyciskiem myszy.

### Polecenie `plmaker` (2.1)

Pakiet w wersji 2.1 instaluje polecenie `plmaker` w konsoli dekodera:

| Polecenie | Co robi |
|---|---|
| `plmaker link` | wklejasz link od dostawcy (niewidoczny), zapis jak w kreatorze; potem „Zaktualizować kanały teraz? [T/n]” |
| `plmaker update` | aktualizuje kanały w działającej Enigmie (postęp i wynik na ekranie TV) |
| `plmaker update media` | aktualizuje filmy i seriale |
| `plmaker status` | wersja, ostatnia aktualizacja, liczba kanałów, ważność konta (bez sieci i bez danych logowania) |
| `plmaker help` | pomoc |

`plmaker update` zostawia zlecenie w pliku `/tmp/plmaker.trigger`; wtyczka sprawdza go co 5 sekund
(działa także przy wyłączonych funkcjach eksperymentalnych).

### Z pliku .ipk (opkg)

1. Pobierz `enigma2-plugin-extensions-plmaker_<wersja>_all.ipk` z
   [Releases](https://github.com/grabowski98/PLMaker/releases/latest). Plik możesz sprawdzić sumą
   z `SHA256SUMS` z tego samego wydania.
2. Skopiuj plik do `/tmp` na dekoderze (FTP/SCP) albo pobierz go wprost na dekoderze:

   ```sh
   cd /tmp
   wget https://github.com/grabowski98/PLMaker/releases/latest/download/enigma2-plugin-extensions-plmaker_2.1.7_all.ipk
   ```

3. Zainstaluj i uruchom dekoder ponownie:

   ```sh
   opkg install /tmp/enigma2-plugin-extensions-plmaker_2.1.7_all.ipk
   reboot
   ```

   Używaj pełnego restartu dekodera. Sam restart GUI zostawia w pamięci stare moduły
   (na Zgemma H11.S potrafi też zawiesić dekoder).

### Klucze z pliku

Zamiast wpisywać pilotem, wgraj plik `/tmp/plmaker_klucze.txt` (albo na USB/HDD) z liniami `nazwa=wartość`:
`telegram_token`, `telegram_chat_id`, `ha_token`, `ha_webhook_url`, `tmdb_api_key`, `subs_api_key`,
`subs_username`, `subs_password`. Po otwarciu PLMaker klucze są wczytywane, a plik usuwany. To samo można
wpisać w panelu WWW („Klucze i długie linki”).

### Aktualizacja wtyczki

**PLMaker → Aktualizacja wtyczki.** PLMaker sprawdza najnowsze wydanie na GitHubie
(raz na dobę także sam), pokazuje listę zmian, pobiera `.ipk`, sprawdza sumę SHA-256 z `SHA256SUMS`,
robi kopię `/etc/enigma2` i `/etc/epgimport` (na HDD albo w `/tmp`), instaluje pakiet przez opkg
i proponuje pełny restart dekodera. Ten sam ekran zainstaluje też plik `.ipk` wgrany ręcznie do `/tmp`,
`/media/hdd` albo `/media/usb`. Wersje testowe (pre-release) pobiera tylko po włączeniu tej opcji.

## Pierwsze uruchomienie

1. **Wtyczki → PLMaker** (albo pozycja **PLMaker** w menu głównym). Za pierwszym razem otwiera się
   kreator.
2. Podaj link od dostawcy: M3U, `get.php?username=…&password=…` albo `http://host:port` i osobno
   login i hasło. Rodzaj źródła PLMaker rozpozna sam. Pilotem wpisuje się to źle, więc najwygodniej:
   - **plikiem przez FTP:** zapisz link w pliku tekstowym (jedna linijka) i wgraj go jako
     `/etc/enigma2/plmaker/playlists.txt` (FileZilla albo WinSCP, użytkownik `root`); kreator sam
     go znajdzie;
   - **pendrive'em:** plik `plmaker_link.txt` w głównym katalogu pendrive'a albo dysku;
   - **z innej wtyczki:** niebieski „Wczytaj z pliku” pobierze link z BouquetMakerXtream lub XStreamity.

   **Żółty: Test połączenia.**
3. Wybierz bukiety (kategorie dostawcy albo tematy) i miasta TVP3, a potem odpowiedz na trzy pytania
   (program TV, nocna aktualizacja, filmy i seriale).
4. Kreator zapyta, czy usunąć istniejące bukiety IPTV innych wtyczek. „Nie” dopisuje bukiety PLMaker
   poniżej obecnych.
5. **Aktualizuj kanały.** Przed zapisem zobaczysz podgląd zmian; **zielony: Zastosuj**.

## Ustawienia

**PLMaker → Ustawienia** (niebieski w menu głównym). Najważniejsze pozycje:

| Pozycja | Co ustawia |
|---|---|
| Dostawca | link do listy, login i hasło, test połączenia |
| Bukiety kanałów | które kategorie lub tematy trafią na listę kanałów |
| Wersje kanału | tylko najlepsza wersja (wg kolejności jakości) albo wszystkie |
| Kanały regionalne TVP3 | miasta, dla których dodać regionalne TVP3 |
| Program TV (EPG) | źródła programu, kolejność, godzina pobierania |
| Filmy i seriale w bukietach | tryb zgodności: filmy jako kanały w bukietach (domyślnie wyłączony) |
| Automatyczna aktualizacja | codzienna aktualizacja kanałów i odświeżanie filmów o wybranej godzinie |
| **Pilnowanie obrazu (watchdog)** | patrz niżej |
| Zaawansowane | odtwarzacz (5002/4097/5001), format strumienia, logo, pamięć podręczna, aktualizacja wtyczki; zmieniaj tylko, gdy wiesz, co robisz (niebieski przywraca domyślne) |

**Pilnowanie obrazu (watchdog)** w **Ustawienia → Pilnowanie obrazu**:

| Pozycja | Domyślnie | Co robi |
|---|---|---|
| Pilnowanie obrazu | Tak | gdy obraz kanału lub filmu stoi, PLMaker sam go wyłącza i włącza ponownie |
| Uznaj za zawieszony po (s) | 10 | ile sekund bez ruchu obrazu, zanim uzna go za zawieszony (2–120); przed pierwszym obrazem co najmniej 8 s |
| Pierwsza próba wznowienia po (s) | 10 | 0 = od razu, jak przy przełączeniu kanału (0–60) |
| Próbuj wznawiać przez (min) | 5 | po tym czasie PLMaker przestaje próbować (1–30) |
| Sprawdzaj wolne połączenie u dostawcy | Tak | przy koncie z 1 połączeniem przed próbą pyta dostawcę, czy zwolnił stare połączenie; czekanie nie zużywa prób |

Watchdog nie przeszkadza w przewijaniu filmów i archiwum. Po restarcie dekodera, gdy Enigma niczego
nie włączyła, kanał włącza się sam.

## PLMaker Player

**PLMaker → PLMaker Player** (także w menu głównym Enigmy). Działa z panelem Xtream; sama lista M3U
nie ma katalogu filmów.

- **Kontynuuj oglądanie:** przerwane filmy i odcinki; OK wznawia od miejsca przerwania.
- **Szukaj** (żółty): wyszukiwanie odporne na polskie znaki.
- **Filmy, Seriale:** kategorie (polskie na górze), sortowanie (zielony), filtr języka (niebieski),
  okładka i opis w szczegółach.
- **Archiwum TV:** audycje z kanałów, które mają archiwum u dostawcy.
- **Ulubione, Pobrane:** własne listy; pobieranie na HDD/USB z kolejką, wznawianiem i kontrolą miejsca.

W trakcie odtwarzania: przewijanie strzałkami i cyframi (0 = 10 s, 1–9 = minuty), wybór lektora
i napisów, następny odcinek, wznawianie. Filmy włączone z listy kanałów (tryb zgodności) też są
wznawiane.

## Funkcje eksperymentalne

W **Ustawienia → Zaawansowane → Funkcje eksperymentalne** są nowe funkcje w fazie testów:

- **przekaźnik strumienia z buforem:** mniej zacięć, połączenie z dostawcą wraca samo;
- **źródło zapasowe:** gdy kanał u głównego dostawcy nie wraca, włącza się ten sam kanał od zapasowego;
- **blokada rodzicielska:** PIN dla bukietów i kategorii 18+ oraz wybranych bukietów;
- **archiwum i nagrywanie z programu TV:** INFO na audycji, potem MENU;
- **nowe odcinki** ulubionych seriali i **napisy z OpenSubtitles** w trakcie filmu;
- **panel WWW na telefonie** (PIN z ekranu TV), także w **OpenWebif → Dodatki → PLMaker**;
- **powiadomienia** Telegram i Home Assistant, **aktualizacje przez menedżer pakietów** (opkg);
- **test prędkości serwera** w „Status konta”: czy dostawca wystarczy na Full HD i 4K.

**Każda jest domyślnie wyłączona**; bez nich PLMaker działa dokładnie jak wydanie stabilne. Klucze,
tokeny i hasła są w plikach z prawami 0600, nie w `/etc/enigma2/settings`. Archiwum i nagrywanie
z menu audycji działają po restarcie dekodera.

<table>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/funkcje-eksperymentalne.png"><img src="docs/screenshots/eksperymentalne/funkcje-eksperymentalne.png" alt="Ekran Funkcje eksperymentalne: przekaźnik strumienia, źródło zapasowe, blokada rodzicielska" width="400"></a><br><sub>Funkcje eksperymentalne</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/epg-archiwum-menu.png"><img src="docs/screenshots/eksperymentalne/epg-archiwum-menu.png" alt="Menu audycji w programie TV z pozycjami PLMaker: nagraj audycję, nagrania, odtwórz z archiwum" width="400"></a><br><sub>Program TV: archiwum i nagrywanie</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/panel-www-ustawienia.png"><img src="docs/screenshots/eksperymentalne/panel-www-ustawienia.png" alt="Ustawienia panelu WWW na telefonie; adres i PIN zasłonięte" width="400"></a><br><sub>Panel WWW: ustawienia</sub></td>
    <td align="center" valign="top" width="50%"><a href="docs/screenshots/eksperymentalne/panel-www-telefon.png"><img src="docs/screenshots/eksperymentalne/panel-www-telefon.png" alt="Panel WWW na telefonie: logowanie PIN-em" width="200"></a><br><sub>Panel WWW na telefonie</sub></td>
  </tr>
</table>

Opis każdej funkcji, jak ją włączyć i sprawdzić oraz znane ograniczenia:
[docs/eksperymentalne.md](docs/eksperymentalne.md).

## Bezpieczeństwo i prywatność

- PLMaker **nigdy nie czyta ani nie zmienia `lamedb`** i nie rusza kanałów satelitarnych,
  kablowych ani naziemnych.
- Zapisuje tylko własne pliki `userbouquet.plmaker_*` i własne wpisy w `bouquets.tv`. Cudze wpisy
  zostają bajt w bajt; gdyby zapis miał zgubić choć jeden cudzy bukiet, PLMaker go przerywa.
- Bukiety DVB może usunąć wyłącznie opcja **„Usuń wszystkie bukiety…”**, gdy wybierzesz zakres
  „także satelitarne/kablowe/naziemne” i potwierdzisz go drugi raz.
- **Kopie zapasowe:** przed każdą zmianą bukietów lub plików EPG powstaje kopia w
  `/etc/enigma2/plmaker/backup/<data>/`; przywrócisz ją w **Kopie zapasowe**. Przed instalacją
  i aktualizacją pakietu powstaje kopia ustawień PLMaker (5 ostatnich), a aktualizator robi też kopię
  `/etc/enigma2` i `/etc/epgimport`.
- Link, login i hasło są tylko w `/etc/enigma2/plmaker/sources.json` (prawa 0600). Log
  (`/tmp/plmaker.log`), ekrany i wyświetlacz dekodera pokazują je wyłącznie zamaskowane.
- Adresy strumieni z loginem są też w plikach bukietów (`userbouquet.plmaker_*.tv`, 0600); tak działa
  każda lista IPTV w Enigma2. **Nie udostępniaj tych plików ani pełnego logu Enigmy.**

Jak zgłosić problem z bezpieczeństwem: [SECURITY.md](SECURITY.md).

## FAQ

**Czy PLMaker daje dostęp do kanałów?**
Nie. To tylko narzędzie do porządkowania listy, którą masz od swojego dostawcy. Bez linku od
dostawcy nic nie zrobi.

**Czy usunie moje kanały satelitarne?**
Nie. Zobacz [Bezpieczeństwo i prywatność](#bezpieczeństwo-i-prywatność).

**Czarny ekran albo brak obrazu.**
Zmień odtwarzacz (5002 ↔ 4097) w **Ustawienia → Zaawansowane** i zaktualizuj kanały. 5002 wymaga
ServiceApp i exteplayer3. Kanały PPV nadają tylko w trakcie wydarzeń.

**Obraz się zawiesza.**
Sprawdź **Ustawienia → Pilnowanie obrazu**. Przy koncie z 1 połączeniem zostaw włączone „Sprawdzaj
wolne połączenie u dostawcy”, a pierwszą próbę ustaw na kilka sekund.

**Brak programu TV.**
Sprawdź w EPGImport, czy źródła „PLMaker - …” są zaznaczone, i uruchom import ręcznie. Dopasowanie
trwa po imporcie kilka minut.

**PLMaker Player jest niedostępny.**
Działa tylko z panelem Xtream (link z loginem i hasłem). Sama lista M3U nie ma katalogu filmów.

**Coś poszło nie tak. Gdzie jest log?**
`/tmp/plmaker.log`, także w **Więcej opcji → Informacje i log**. Dane dostępowe są w nim maskowane,
ale przed wysłaniem komukolwiek przejrzyj go jeszcze raz (zob. [SECURITY.md](SECURITY.md)).

**Jak odinstalować?**
Najpierw **Więcej opcji → Usuń bukiety PLMaker…** (bukiety, EPG i opcjonalnie picony), potem
`opkg remove enigma2-plugin-extensions-plmaker`.

**Czy działa na OpenPLi i innych obrazach?**
Nie było testowane. Zgłoszenia z innych obrazów są mile widziane (z logiem, bez linków).

## Informacja prawna

PLMaker jest wyłącznie narzędziem do porządkowania list IPTV na własnym dekoderze. Nie zawiera,
nie udostępnia, nie sprzedaje i nie poleca żadnych kanałów, list, dostawców ani danych dostępowych.
Za to, skąd pochodzi lista i czy masz prawo z niej korzystać, odpowiada użytkownik. Zgłoszenia
z prośbą o listy, kanały lub źródła będą zamykane.

Nazwy kanałów, logo i programy TV należą do ich właścicieli. Enigma2, OpenATV, Zgemma, EPGImport,
ServiceApp, BouquetMakerXtream i XStreamity to nazwy ich autorów; użyto ich wyłącznie do opisu
zgodności. Projekt nie jest powiązany z żadnym z nich ani przez nie wspierany.

## Współpraca i dokumentacja

- [CONTRIBUTING.md](CONTRIBUTING.md): testy (`python -m pytest tests -q`), budowanie pakietu
  (`python packaging/build_ipk.py`), zasady.
- [CHANGELOG.md](CHANGELOG.md): historia zmian; [ROADMAP.md](ROADMAP.md): plany.
- [SECURITY.md](SECURITY.md): zgłaszanie problemów z bezpieczeństwem.

To projekt hobbystyczny. Pytania i pull requesty są mile widziane, ale nie ma obietnicy odpowiedzi
ani poprawki w określonym czasie.

## Podziękowania i źródła danych

- **Kolejność kanałów** wzorowana na liście **Bzyk83**. Wtyczka zawiera tylko pochodną listę
  kolejności (`data/order_pl.json`), bez plików Bzyk83. Numery naziemne (LCN) zebrane z publicznych
  tabel (Wikipedia, davbol.com, dipol.com.pl).
- **Picony:** [tv-logo/tv-logos](https://github.com/tv-logo/tv-logos) (główne) oraz
  [oe-alliance/PiconUpdater](https://github.com/oe-alliance/PiconUpdater) i
  [picons/picons](https://github.com/picons/picons) (zapasowe). Pakiet nie zawiera żadnych obrazów
  logo; dekoder pobiera je sam, do prywatnego użytku. Logo są znakami towarowymi ich właścicieli.
- **Program TV:** iptv-epg.org, epgshare01.online, open-epg.com i (tylko po ręcznym włączeniu)
  epg.ovh; dane należą do ich autorów, import przez wtyczkę EPGImport.

## Licencja

PLMaker jest wolnym oprogramowaniem na licencji **GNU GPL w wersji 2 albo (według Twojego wyboru)
dowolnej późniejszej** (`GPL-2.0-or-later`). Pełny tekst GPL-2.0: [LICENSE](LICENSE).

© 2026 Grabowski98
