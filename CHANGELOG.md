# Changelog

Wszystkie istotne zmiany w projekcie. Format wg [Keep a Changelog](https://keepachangelog.com/pl/1.1.0/),
numeracja wersji wg [Semantic Versioning](https://semver.org/lang/pl/).

Sekcja danej wersji (od nagłówka `## [x.y.z]` do następnego) trafia automatycznie do opisu wydania
na GitHubie, a wtyczka pokazuje ją na dekoderze w oknie „Aktualizacja wtyczki”. Dlatego wpisy są
krótkie, po polsku i bez linków.

## [2.2.0] - 2026-12-03

### Dodane

- „Aktualizacja wtyczki” w menu głównym.
- Stan konta na dole menu głównego: zielony (aktywne) albo czerwony (wygasłe).
- Klucze i długie linki (Telegram, Home Assistant, TMDB, napisy) z panelu WWW albo z pliku `plmaker_klucze.txt`.
- Player: pozycje usunięte u dostawcy znikają z „Kontynuuj” i „Ostatnio oglądane” (po „Aktualizuj filmy i seriale”),
  a w Ulubionych są oznaczone „niedostępne” (OK pyta o usunięcie).
- Player: „Wyczyść całą listę…” pod MENU.
- Ostrzeżenia i błędy (także treść okien z błędem) zapisują się w `/etc/enigma2/plmaker/errors.log`.
- Log zapisuje działania menu głównego trwające ponad 200 ms.

### Zmienione

- Wygasłe konto: przed pobieraniem i przed odtwarzaniem wtyczka pyta dostawcę na świeżo; gdy konto dalej jest
  wygasłe, pokazuje komunikat zamiast prób. Pilnowanie obrazu też informuje o wygasłym koncie.
- Film, który w ogóle nie rusza, nie jest ponawiany w kółko.
- Szybsze menu: mniej odczytów z dysku, część wtyczki ładuje się w tle po starcie, katalog wyszukiwania nie ładuje
  się sam po wejściu w Player.

### Poprawione

- Okno aktualizacji nie zostaje na „Instalowanie pakietu (opkg)…” na openATV – po instalacji pojawia się pytanie
  o restart.

## [2.1.7] - 2026-12-02

### Poprawione

- Nowa instalacja przez install.sh z linkiem nie jest już traktowana jak aktualizacja z 1.0 (bez układu
  tematycznego, Ulubionych i wszystkich TVP3, o które nikt nie prosił).
- Wybór „codziennie o godzinie” w odświeżaniu filmów i seriali nie wraca po restarcie do „co 12 h”.
- Aktualizacja wtyczki i instalator nie dociągają pakietów „zalecanych” przez obraz (np. epgimport-rytec
  ze starego feedu OpenATV 7.3) – ich błąd pobierania zgłaszał nieudaną aktualizację.
- Gdy menedżer pakietów zgłosi błąd, a PLMaker jest już w nowej wersji, aktualizacja kończy się sukcesem.
- Ręczne pobieranie programu TV (EPG) nie kończy się błędem „exec() arg 1 must be a string…” na OpenATV.
- Okno pobierania programu TV ma przycisk „W tle” (niebieski) – import trwa dalej po zamknięciu okna.
- Pasek w oknie programu TV pokazuje prawdziwy postęp (pobrane źródła), zamiast kręcić się w kółko.
- Zmiana listy u tego samego dostawcy (np. nowe konto) od razu usuwa kategorie i bukiety starej listy,
  zamiast trzymać je 30 dni jako „brak u dostawcy”.
- Odznaczona kategoria „brak u dostawcy” znika z listy od razu po zapisie.
- Gdy po aktualizacji kanałów import EPG jeszcze trwa, PLMaker uruchamia go ponownie po jego zakończeniu
  – nowe kanały dostają program TV bez ręcznego klikania.
- Stały PIN panelu WWW działa w obu wejściach (port 8780 i OpenWebif → PLMaker), także od razu po zmianie
  w ustawieniach i po przeniesieniu ustawień na nowy obraz; spacje w PIN-ie nie zamieniają go na losowy.
- Po zmianie serwera dostawcy kategorie i bukiety starego serwera znikają przy najbliższym pobraniu listy,
  także gdy link zmieniono w trakcie aktualizacji; już pomieszana lista jest sprzątana jednorazowo.
- Program TV dla nowo dodanych kanałów pobiera się od razu, także przy harmonogramie „codziennie”; po zmianie
  obrazu lub przywróceniu kopii bez EPG import rusza kilka minut po starcie; nowe polecenie `plmaker epg`.
- Aktualizacja kanałów oraz filmów i seriali nie zamraża obrazu przy dużych listach (kółko w rogu, pusty
  pasek) – lista wczytuje się kawałkami, okno od razu pokazuje tekst i licznik wczytanych pozycji.
- Instalator: opcja `--no-reboot` (też `PLMAKER_NO_REBOOT=1`); bez terminala nie przerywa się na pierwszym
  pytaniu i nie restartuje dekodera; przed restartem ostrzega, że Zgemma H11S potrafi zawisnąć na czarnym
  ekranie (ponad 2 minuty – odłączyć zasilanie na 10 s), to samo w oknie aktualizacji wtyczki.
- Pokrycie programem TV nie liczy kanałów bez programu z założenia (24/7, VOD, Vevo/Dance TV, wydarzenia)
  jako braków – są podane osobno; źródło zapasowe z 0 nowych kanałów nie wygląda już na awarię.
- Aktualizacja wtyczki na obrazach bez `Components.Console` nie zabija menedżera pakietów w trakcie instalacji;
  przegląd zgodności z openATV 7.3–8.0.1 i Pythonem 3.14 (testy pilnujące).
- „Usuń wszystkie bukiety” nie zamraża obrazu przy setkach bukietów i nie może się przepleść z trwającą
  aktualizacją kanałów (wtedy komunikat „Trwa aktualizacja”).
- „Aktualizuj kanały” nie czyta przy każdym naciśnięciu wszystkich bukietów, gdy PLMaker ma już swoje bukiety.
- Kreator, krok 1: OK lub TEXT na linku, loginie i haśle otwiera klawiaturę z prawdziwą wartością – zatwierdzenie
  nie zapisuje już zamaskowanego linku ani „***” jako hasła.
- Kreator, krok 1: „Przerwać konfigurację? Link zostanie zapamiętany” naprawdę zapisuje podany link (wcześniej
  przepadał razem z usuniętym plikiem z linkiem); bez poprawnego linku pytanie nie obiecuje zapisu.
- „Porządki: inne bukiety IPTV” nie zamrażają obrazu przy wczytywaniu listy i nie mogą się przepleść z trwającą
  aktualizacją kanałów (wtedy komunikat „Trwa aktualizacja”).
- „Aktualizacja wtyczki → Z pliku…” szuka pakietów w tle – uśpiony dysk nie zamraża obrazu, a „Wstecz” zamyka okno.
- „Źródła programu TV”: MENU otwiera menu z „Przesuń”, zamiast odwracać wszystkie kratki bez pytania.
- „Źródła programu TV”: „Zaznacz wszystkie” i „Odwróć zaznaczenie” pytają osobno o licencję epg.ovh i o login
  i hasło w adresie programu od dostawcy – źródło włącza się dopiero po „Tak”.
- „Ulubione → Wybór kanałów” przy kilkunastu tysiącach kanałów nie zamraża obrazu przy OK i strzałkach (także po
  wyszukiwaniu).
- Przy przesuwaniu znacznik „↕” zostaje na przesuwanym wierszu, a nie na sąsiednim.
- Player: szukanie i rozgrzewka po otwarciu nie zamrażają obrazu na sekundy przy wczytywaniu zapamiętanego
  katalogu filmów i seriali z dysku – katalog wczytuje się kawałkami.
- Player: EXIT na pytaniu „Wznów od…” przy następnym odcinku zamyka odtwarzacz zamiast zostawić czarny ekran
  i nie kasuje zapamiętanej pozycji tego odcinka (ani nie oznacza go jako obejrzany).
- Player: wyjście z filmu zanim zadziała „Wznów od…” (albo przerwany start, „Spróbuj ponownie”, włączenie napisów)
  nie kasuje zapamiętanej pozycji i film nie znika z „Kontynuuj oglądanie”.
- Pobieranie dwóch wersji tego samego filmu lub odcinka (np. 4K i FHD) nie skleja ich w jeden uszkodzony plik
  i nie nadpisuje gotowego – druga wersja zapisuje się jako „… (2).mkv”.
- Po zmianie dostawcy na takiego z mniejszą listą automatyczna, zdalna i pierwsza aktualizacja nie kończą się
  już błędem „obcięta odpowiedź” – liczba kanałów starego dostawcy nie blokuje bukietów nowego.
- Lista M3U (bez panelu Xtream) z wyłączonymi bukietami filmów: brak popupu „odświeżanie filmów i seriali
  nieudane” co godzinę – nie ma czego odświeżać, więc odświeżanie w tle się nie uruchamia.
- Import programu TV po starcie dekodera uwzględnia import zrobiony z menu lub harmonogramu EPGImport
  (data zapisana tekstem) – bez zbędnego, kilkuminutowego importu.
- `plmaker startup` nie pokazuje fałszywego „Kanał po wybudzeniu: bez nazwy”; czyszczenie kanału startowego
  wyłącza opcję „także po wybudzeniu” tak jak Enigma.
- Test prędkości serwera mierzy tylko filmy z „Kontynuuj oglądanie” – kanał na żywo pokazywał bitrate kanału
  (np. „za wolny nawet na SD” i radę o VPN przy szybkim łączu), a playlista m3u8 dawała przypadkową liczbę.
- Test prędkości przy kanale granym przez przekaźnik nie dostaje odmowy na koncie z 1 połączeniem – przekaźnik
  od razu zwalnia połączenie do dostawcy (przy nagrywaniu przez przekaźnik test czeka na jego koniec).
- Test strumieni w tle nie rusza w trakcie nagrywania IPTV (timer Enigmy, nagrywanie PLMaker, przekaźnik) na koncie
  z 1 połączeniem – nie urywa nagrania i nie oznacza wersji kanałów jako niedziałających.
- Jednorazowe sprzątanie listy po aktualizacji nie kasuje zaznaczonych kategorii PPV/wydarzeń, które dostawca
  chwilowo ukrył – czekają jako „brak u dostawcy” i wracają zaznaczone.
- Nowy link do tego samego panelu (inna domena albo jawny port :80/:443) nie kasuje wyboru kategorii, własnych
  nazw bukietów ani kolejności – wybór od nowa tylko przy innym dostawcy.
- Kanał z „EPG i logo z innego kanału” nie jest już liczony jako „brak – nie znaleziono programu” (INFO kanału,
  pokrycie w Ustawieniach, podgląd aktualizacji) – INFO pokazuje „Program TV (EPG): z kanału dawcy”.
- INFO kanału przy ponad 200 kanałach bez programu nie pokazuje „automatycznie” dla kanałów 24/7, VOD i bez
  dopasowania spoza pierwszych 200 – pełna lista nazw w pokryciu.
- Panel WWW: „Nowy token API” pokazuje token także w OpenWebif → Dodatki → PLMaker (wcześniej „***”).
- Panel WWW: zmiana „Pokaż w menu OpenWebif” albo PIN-u nie wyłącza osobnego portu 8780 („port może być zajęty”),
  a wyłączenie „Osobny port panelu” razem ze zmianą PIN-u naprawdę go zamyka.
- Blokada rodzicielska Enigmy obejmuje od razu kanały dodane przy aktualizacji do zablokowanego bukietu
  (wcześniej grały bez PIN-u do restartu).
- „Aktualizacje przez menedżer pakietów” ukryte, dopóki feed nie istnieje – dodawał źródło 404 i błąd
  „opkg update”; plik zapisany przez wcześniejsze wersje jest usuwany przy starcie.
- Przekaźnik, konto z 1 połączeniem: „Tak” przy włączaniu filmu, odcinka lub archiwum w trakcie nagrywania naprawdę
  przerywa nagranie – film nie walczy już z nagraniem o jedyne połączenie.
- Strażnik nie czeka 5 minut na „wolne połączenie”, które trzyma przekaźnik nagrywający ten sam kanał – wznawia
  od razu.
- Nagranie zaczęte chwilę po przełączeniu z kanału IPTV na DVB lub radio idzie przez przekaźnik, a nie drugim
  połączeniem (późniejsze włączenie kanału nie zrywało już obrazu i nagrania co kilkanaście sekund).
- Nagranie nie wyłącza kanału, na który właśnie przełączono po „Tak” (rzadki wyścig przy ponownym łączeniu).
- Nagranie timerem Enigmy po restarcie Enigmy nie zostaje na zawsze „Przerwane” – kończy się jako „Nagrane”.
- Instalator (także `--dry-run`) nie psuje już `/dev/null` na dekoderze przy sprawdzaniu połączenia z GitHubem.
- Nieudana instalacja (np. brak miejsca we flashu, zajęty menedżer pakietów) nie jest już zgłaszana jako
  „Zainstalowano”.
- Player: pierwsze wyszukiwanie po otwarciu nie czeka już minutę na przeliczenie całego katalogu filmów i seriali –
  indeks wyszukiwania liczy się raz po „Aktualizuj filmy i seriale” i jest zapamiętany na dysku.
- Player: szybkie przewijanie listy filmów nie ustawia w kolejce opisów mijanych tytułów – opis bieżącego tytułu
  i następna lista nie czekają już kilkunastu sekund.
- Ustawienia → Nazwy kanałów: zmiana strzałkami nie zamraża obrazu po każdym kroku (lista kanałów czytana raz).
- Wybór bukietów, miast TVP3, kanałów zagranicznych i ulubionych zapisany w trakcie aktualizacji w tle nie znika
  po jej końcu (wejdzie przy następnej – aktualizacja to podpowiada), a ekran list otwarty w trakcie nie cofa
  zmian zapisanych w międzyczasie przez aktualizację albo inny ekran.
- Codzienne pobieranie programu TV odłożone przez trwającą aktualizację kanałów rusza po jej końcu, zamiast
  przepadać do następnego dnia (także po zapisie ustawień w tym czasie).
- Żółty „Pobierz program teraz” i `plmaker epg` w trakcie importu tylko pokazują postęp – nie zlecają drugiego,
  pełnego importu tych samych źródeł po jego końcu.
- Login i hasło zapisane w ścieżce linku (http://host:port/LOGIN/HASŁO, /playlist/LOGIN/HASŁO/m3u_plus) nie są
  już widoczne w /tmp/plmaker.log, w oknie informacji, w ustawieniach ani w panelu WWW.
- Restart i głębokie czuwanie w trakcie pobierania filmu w Playerze nie wiszą już z czarnym ekranem do końca
  pobierania – pobieranie jest przerywane, a plik .part zostaje do wznowienia.
- Odpowiedź „Nie” na pytanie „Nagrywanie w toku – zrestartować?” nie wyłącza już po cichu zleceń `plmaker`,
  auto-aktualizacji, programu TV, nagrań PLMakera ani strażnika strumienia aż do następnego restartu.
- Na skórce 4K (UHD 3840×2160) ekrany PLMakera i Playera zajmują cały ekran w pełnej wielkości, zamiast lewej
  górnej ćwiartki.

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

[2.1.7]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.7
[2.1.6]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.6
[2.1.5]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.5
[2.1.4]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.4
[2.1.3]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.3
[2.1.2]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.2
[2.1.1]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.1
[2.1.0]: https://github.com/grabowski98/PLMaker/releases/tag/v2.1.0
