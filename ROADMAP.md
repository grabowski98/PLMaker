# Roadmap

Pomysły i planowane prace, mniej więcej w kolejności. Bez terminów – to projekt hobbystyczny.
Gotowa pozycja przechodzi do [CHANGELOG.md](CHANGELOG.md). Jeśli chcesz się którąś zająć, najpierw
otwórz zgłoszenie (issue), żeby praca nie była robiona dwa razy.

## Zrobione w 2.0.0

Wszystkie funkcje z listy „top 10” po analizie AJPanel (watchdog, archiwum TV, status konta,
odtwarzacz per bukiet, cache list Playera, przewijanie cyframi, czarna lista, EPG/logo z innego
kanału, wznawianie z bukietów, pobieranie), PLMaker Player, polska kolejność i picony, aktualizacja
wtyczki z GitHub Releases. Szczegóły: [CHANGELOG.md](CHANGELOG.md).

## Najbliżej (2.0.x)

- **Pierwsze uruchomienie CI na GitHubie** (`ci.yml`, `release.yml`) i sprawdzenie, czy aktualizacja
  z poziomu wtyczki widzi wydanie i `SHA256SUMS`.
- **Zrzuty ekranu** do README (`docs/screenshots/`), bez danych dostawcy.
- Poprawki z pierwszych zgłoszeń użytkowników.

## 2.1

- **Feed opkg na GitHub Pages:** katalog `Packages` / `Packages.gz` budowany w `release.yml`
  i publikowany na Pages, żeby wtyczkę można było instalować i aktualizować zwykłym
  `opkg update && opkg upgrade` (plik `/etc/opkg/plmaker-feed.conf`). Do rozstrzygnięcia: podpis
  feedu i to, czy wbudowany aktualizator zostaje jako główna droga.
- **Strona projektu na GitHub Pages:** instrukcja z zrzutami ekranu, FAQ, link do najnowszego `.ipk`.
- **Wskaźniki ścieżek w Playerze:** ikony „PL lektor”, „napisy”, „kilka ścieżek audio” na liście
  filmów i odcinków.
- **Napisy z pliku `.srt`** z dysku (dopasowanie po nazwie, przesunięcie czasu).
- **Eksport do M3U** wybranych bukietów PLMaker (np. do przeniesienia na telefon lub telewizor).
- **Diagnostyka programu TV:** licznik audycji na kanał, sprawdzenie pliku XMLTV, odpowiedź na
  pytanie „czemu ten kanał nie ma EPG”.
- **Podpowiadanie piconów** dla bieżącego kanału (podgląd kilku kandydatów do wyboru).

## Później

- **Kilka kont / zakładki dostawców** (np. dwa abonamenty) z przełączaniem w ustawieniach.
- **Pełniejszy bukiet „Ogólne”** porównany ze strukturą popularnych polskich list (bez kopiowania
  plików) i uzupełnienie `order_pl.json`.
- **Mapowanie kanału IPTV na referencję DVB** (EPG i picon z kanału satelitarnego bez ręcznego
  wskazywania).
- **Opcja „usuwaj te same cudze bukiety przy każdej aktualizacji”** (gdy inna wtyczka je odtwarza).
- **Historia oglądanych kanałów i szybki powrót** w Playerze.
- **Testy na innych obrazach** (OpenPLi, OpenBH, Egami) i innych dekoderach; lista zgodności w README.
- **Tłumaczenie interfejsu** (na początek angielski) – wymaga wyniesienia tekstów UI do plików
  tłumaczeń.

## Raczej nie

- Portale MAC/Stalker – polscy dostawcy dają panele Xtream, a koszt utrzymania jest duży.
- Tłumaczenie programu TV, edytor bukietów (OpenATV ma własny).
- Dostarczanie list, kanałów albo danych dostępowych – PLMaker zawsze pozostanie samym narzędziem.
