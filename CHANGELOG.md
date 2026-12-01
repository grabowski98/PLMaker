# Changelog

Wszystkie istotne zmiany w projekcie. Format wg [Keep a Changelog](https://keepachangelog.com/pl/1.1.0/),
numeracja wersji wg [Semantic Versioning](https://semver.org/lang/pl/).

Sekcja danej wersji (od nagłówka `## [x.y.z]` do następnego) trafia automatycznie do opisu wydania
na GitHubie, a wtyczka pokazuje ją na dekoderze w oknie „Aktualizacja wtyczki”. Dlatego wpisy są
krótkie, po polsku i bez linków.

## [2.1.6] - 2026-12-01

### Poprawione

- „Pobierz na dysk” pokazuje okno z potwierdzeniem i podpowiedzią, gdzie widać postęp.
- Konto z 1 połączeniem: na czas pobierania kanał TV w tle się zatrzymuje (wcześniej pilnowanie obrazu
  wznawiało kanał i dostawca zrywał pobieranie).
- Wyjście z Playera w trakcie pobierania pyta: zostawić pobieranie czy włączyć kanał (i przerwać pobieranie).

## [2.1.5] - 2026-12-01

### Poprawione

- Szybsze wyszukiwanie w PLMaker Player: katalog filmów i seriali ładuje się w tle zaraz po wejściu
  do Playera, a tytuły są przygotowane raz – kolejne wyszukiwania są natychmiastowe.
- Przy pierwszym wyszukiwaniu widać, ile MB katalogu już pobrano.

## [2.1.4] - 2026-12-01

### Poprawione

- PLMaker Player: w wynikach wyszukiwania i na listach filmów i seriali po prawej jest pełny opis pozycji
  (pobierany po zatrzymaniu się na niej, po polsku z TMDB, gdy jest klucz).

## [2.1.3] - 2026-12-01

### Dodane

- Polskie opisy filmów i seriali w PLMaker Player z TMDB: wpisz darmowy klucz API z themoviedb.org
  w Ustawienia → Zaawansowane → Funkcje eksperymentalne → „Polskie opisy filmów (klucz TMDB)”.
  Bez klucza albo bez polskiego tłumaczenia zostaje opis od dostawcy.

## [2.1.2] - 2026-12-01

### Poprawione

- Aktualizacja dużej listy pokazuje postęp pobierania (ile MB pobrano), także przy programie TV.
- „Pobierz program TV teraz” otwiera okno z postępem: źródło, liczba zapisanych audycji, pozostałe źródła.

## [2.1.1] - 2026-12-01

### Zmienione

- „Dopisuj jakość do nazwy” domyślnie wyłączone: kanały mają czyste nazwy, np. „TVN24” zamiast „TVN24 HD”.

### Poprawione

- Po zmianie dostawcy (inny serwer w linku) lista bukietów nie pokazuje już kategorii starego dostawcy
  jako „brak u dostawcy” – wybór kategorii zaczyna się od nowa.

## [2.1.0] - 2026-12-01

Funkcje w fazie testów. Każda jest domyślnie wyłączona i bez niej PLMaker działa jak dotąd.
Włączysz je w Ustawienia → Zaawansowane → Funkcje eksperymentalne (jeden przełącznik na funkcję).

### Dodane

- Przekaźnik strumienia z buforem w dekoderze: mniej zacięć, połączenie z dostawcą wraca samo.
- Źródło zapasowe: gdy kanał u głównego dostawcy nie wraca, włącza się ten sam kanał od zapasowego.
- Blokada rodzicielska: PIN dla bukietów i kategorii 18+ oraz wybranych bukietów, opcjonalnie
  przez kontrolę rodzicielską Enigmy.
- Archiwum i nagrywanie z programu TV: INFO na audycji, potem MENU.
- Powiadomienia o nowych odcinkach ulubionych seriali i lista „Nowe odcinki” w PLMaker Player.
- Napisy z OpenSubtitles w trakcie filmu (MENU).
- Panel WWW na telefonie (PIN z TV) z API dla Home Assistant.
- Powiadomienia Telegram i Home Assistant: koniec konta, nieudana aktualizacja, obraz nie wraca.
- Aktualizacje wtyczki przez menedżer pakietów (własne źródło opkg).
- Test prędkości serwera w „Status konta”: 10 s obrazu kanału albo filmu, wynik w Mbit/s i ocena,
  czy wystarczy na SD, HD, Full HD i 4K; opcjonalna podpowiedź o VPN przy wolnym serwerze.

### Zmienione

- Nowe odcinki sprawdzane także po ręcznym „Aktualizuj filmy i seriale”.
- Wersja kompilacji eksperymentalnej z tyldą (2.1.0~exp1); aktualizator nie proponuje już „nowszej” 2.0.1.

### Naprawione

- Przekaźnik: szybkie przełączanie kanałów nie zostawia już osieroconego połączenia do dostawcy.
- Panel WWW: zmiana PIN-u nie wyłącza panelu, po wyłączeniu otwarte strony przestają działać,
  start bez Twisted nie blokuje dekodera zapytaniem DNS.
- Nagrywanie: czeka na zamontowany dysk (nie zapisuje na flash), pełny dysk kończy nagranie błędem,
  przy koncie na 1 połączenie czeka na przełączenie kanału; wyłączone wpisy w menu EPG nic nie robią.
- Pilnowanie obrazu: przy progu 2–7 s kanał ma 8 s na start (bez pętli restartów).
- Napisy: wygasłe logowanie OpenSubtitles odnawia się samo; ochrona przed zbyt dużym plikiem.
- Odinstalowanie usuwa też wpis źródła pakietów PLMaker.
- Po teście na dekoderze (H11.S): archiwum i nagrywanie z EPG działają też na kanale oglądanym przez
  przekaźnik; archiwum bierze wersję kanału, która ma archiwum u dostawcy; nagrywanie Enigmy, które nie
  rusza, przechodzi na zapis PLMaker; nowa lista „Nagrania PLMaker” (anulowanie, usuwanie); „Usuń PIN”;
  „Adult Swim” to nie 18+; przekaźnik trzyma zapas w buforze, zamyka połączenie w czuwaniu i loguje
  wznowienie; po restarcie włącza się ostatni kanał; pilnowanie obrazu czeka na wolne połączenie bez
  zużywania prób i podaje nazwę kanału.
- Przekaźnik po wybudzeniu z czuwania sam włącza kanał od nowa (gdy trzeba, czeka na wolne połączenie) – obraz w kilkanaście sekund zamiast po prawie 2 minutach.
- Nagrywanie oglądanego kanału przy koncie z 1 połączeniem idzie z bufora przekaźnika (jedno połączenie); zmiana kanału w trakcie nagrywania pyta o zgodę.
- Przekaźnik trzyma w buforze zapas ok. 2,4 s (przy „Bufor przed startem” = 4 s) zamiast ok. 1 s.

### Bezpieczeństwo

- Klucze API, tokeny, hasła i PIN-y są tylko w chronionych plikach (0600), nigdy w ustawieniach Enigmy.
- Blokadę rodzicielską wyłączysz i zmienisz tylko po PIN-ie; „Szukaj” w Playerze ukrywa zablokowane
  kategorie; kolejne blokady po błędnych PIN-ach są coraz dłuższe.


## [2.0.1] - 2026-12-01

### Dodane

- Link od dostawcy z pliku: `/etc/enigma2/plmaker/playlists.txt` (wgrany przez FTP); kreator sprawdza
  wszystkie miejsca, także pendrive i inne wtyczki.
- Ustawienia → Pilnowanie obrazu: watchdog z ustawianą pierwszą próbą (0–60 s, 0 = od razu)
  i sprawdzaniem wolnego połączenia u dostawcy przy koncie z 1 połączeniem.
- Kopia ustawień PLMaker przed każdą instalacją i aktualizacją pakietu (5 ostatnich, także przy
  ręcznym opkg) w `/etc/enigma2/plmaker/backup/`.

### Zmienione

- Menu główne w nowej kolejności: Aktualizuj kanały, Aktualizuj filmy i seriale, Bukiety kanałów,
  PLMaker Player, Status konta, Więcej opcji, Kopie zapasowe, Ustawienia.
- README: instalacja linku plikiem przez FTP, bez sekcji o wtyczce PolIPTV i wzmianki o AJPanel.
- Wydanie stabilne bez panelu WWW i innych funkcji eksperymentalnych.

### Naprawione

- PLMaker Player: okładka i opis filmu w „Kontynuuj oglądanie”.
- Watchdog nie przeszkadza już w przewijaniu filmów i archiwum.
- Przewijanie w archiwum TV.

## [2.0.0] - 2026-11-30

Pierwsze publiczne wydanie. Wersje 1.x były używane tylko prywatnie.

### Dodane

- PLMaker Player: przeglądarka filmów i seriali z panelu Xtream (kategorie, wyszukiwanie odporne na
  znaczniki PL, filtr języka, okładka i opis w szczegółach) z odtwarzaczem z przewijaniem (także
  skok cyframi: 0 = 10 s, 1–9 = minuty), wznawianiem, następnym odcinkiem, wyborem lektora i napisów.
- Archiwum TV (catch-up) dla kanałów z archiwum u dostawcy.
- Pobieranie filmów i odcinków na HDD/USB z kolejką, wznawianiem i kontrolą miejsca.
- Watchdog: zamrożony obraz kanału lub filmu jest uruchamiany ponownie.
- Wznawianie filmów włączonych z listy kanałów.
- Status konta: data ważności, połączenia, ostrzeżenie przed końcem abonamentu.
- Aktualizacja wtyczki z GitHub Releases: sprawdzanie raz na dobę, SHA-256, kopia `/etc/enigma2`
  i `/etc/epgimport` przed instalacją, instalacja także z pliku .ipk na dysku.
- Polska kolejność kanałów (wzorowana na liście Bzyk83, numeracja naziemna) i opcjonalny bukiet
  „Wszystkie kanały”.
- Wzorcowe polskie picony: lepsze z dwóch – od dostawcy albo z mapy tv-logos / PiconUpdater.
- Dodatkowe, domyślnie wyłączone źródła programu TV; program TV codziennie w tle i po starcie.
- Kanały zagraniczne w osobnym bukiecie, bukiet „Wydarzenia na żywo” (PPV), czarna lista słów,
  odtwarzacz (5002/4097/5001) dla każdego bukietu, program TV i logo z innego kanału.
- Kolejność jakości (FHD/HD/UHD/RAW/SD) i test strumieni w tle.
- „Porządki: inne bukiety IPTV” i „Usuń wszystkie bukiety…” – zawsze z podglądem i kopią.
- Wpis w menu głównym Enigmy, nowe logo.

### Zmienione

- Domyślnie włączone: przedrostek „IPTV” w nazwach bukietów, nocna aktualizacja kanałów (04:30,
  odkładana, gdy ktoś ogląda), program TV codziennie o 05:00, ten sam kanał w każdym bukiecie
  (w układzie „jak u dostawcy”).
- Filmy i seriale w bukietach tylko jako tryb zgodności (domyślnie wyłączone).
- Menu główne uproszczone: rzadziej używane pozycje w „Więcej opcji”.
- Lista miast TVP3 z danych dostawcy; lista kategorii pokazuje zawsze wszystkie kategorie.
- Prostsze opisy w ustawieniach filmów i seriali; licznik „Kanały w wybranych kategoriach”.
- Prawa autorskie: Grabowski98.

### Naprawione

- Przy instalacji i aktualizacji usuwane są stare pliki `.pyc` i `__pycache__`.
- Nazwy bukietów bez osieroconych separatorów („OGÓLNOTEMATYCZNE /”).
- Teksty na listach nie są już ucinane.

## [1.1.2] - wersja wewnętrzna

Zmiany 1.1.2 weszły do wydania 2.0.0 (osobno nie były wydane).

## [1.1.1] - wersja wewnętrzna

### Naprawione

- Poprawki po pierwszym użyciu na dekoderze.

## [1.1.0] - wersja wewnętrzna

### Zmienione

- Nowa nazwa: PLMaker (Playlist Maker), pakiet `enigma2-plugin-extensions-plmaker`, log
  `/tmp/plmaker.log`. Automatyczna migracja instalacji PolIPTV 1.0.x.
- Licencja: GPL-2.0-or-later.
- Nowy interfejs: układ bukietów „jak u dostawcy” albo tematyczny, listy z kratkami, ręczne EPG,
  kreator pierwszego uruchomienia, eksport i import ustawień.

### Naprawione

- Import ustawień zapisuje konfigurację w wątku GUI.
- EXIT przerywa test połączenia i pobieranie kategorii; EXIT działa także bez keymapy wtyczki.
- Wyświetlacz dekodera (LCD/VFD) nie pokazuje linku, loginu ani hasła.

## [1.0.1] - wersja wewnętrzna (PolIPTV)

### Dodane

- Przycinanie nazw kanałów (znaki z początku i końca, własne prefiksy).
- Domyślny bukiet ulubionych z popularnymi kanałami.
- Czytelniejszy podgląd zmian; ikona wtyczki.

### Zmienione

- „TVN 24” i „TVN24” to ten sam kanał (EPG, aliasy, duplikaty).

## [1.0.0] - wersja wewnętrzna (PolIPTV)

- Pierwsza wersja: polskie bukiety z jednej listy IPTV, VOD i seriale w bukietach, EPG przez
  EPGImport, picony, auto-aktualizacja, kopie zapasowe.

[2.1.6]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.6
[2.1.5]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.5
[2.1.4]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.4
[2.1.3]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.3
[2.1.2]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.2
[2.1.1]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.1
[2.1.0]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.0
