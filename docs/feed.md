# Własny feed opkg (eksperymentalne)

Polski | [English](feed.en.md)

PLMaker może się aktualizować przez **Menu → Konfiguracja → Aktualizacja oprogramowania**, tak jak pakiety
z feedów OpenATV.

## Jak to działa

1. `release.yml` publikuje wydanie z `.ipk` i `SHA256SUMS`.
2. `feed.yml` uruchamia się po zakończeniu workflow „Release”, po ręcznie opublikowanym wydaniu albo ręcznie
   (Actions → Feed → Run workflow, z opcjonalnym tagiem). Pobiera `.ipk` z wydania i sprawdza go z
   `SHA256SUMS`. Gdy wydanie nie ma zasobów, buduje pakiet z tagu. Potem generuje feed i publikuje go na
   GitHub Pages: <https://grabowski98.github.io/PLMaker/feed>.
3. Na dekoderze plik `/etc/opkg/plmaker-feed.conf` zawiera
   `src/gz plmaker https://grabowski98.github.io/PLMaker/feed`. `opkg update` pobiera `Packages.gz`, a
   `opkg upgrade` instaluje nowszą wersję.

Wersje testowe (pre-release) **nie trafiają** do feedu. Dostaje się je tylko przez wbudowany aktualizator.

## Feed lokalnie

```
python packaging/build_ipk.py
python packaging/make_feed.py --out packaging/dist/feed --stamps packaging/dist/enigma2-plugin-extensions-plmaker_*_all.ipk
```

Wynik: `Packages`, `Packages.gz`, `Packages.stamps`, kopia `.ipk`, `plmaker-feed.conf`, `index.html`.
`make_feed.py` sprawdza swój wynik: wymagane pola, format sum, rozmiar, MD5 i SHA-256 plików. Sprawdza też,
czy nazwa pliku zgadza się z `control`.

## Na dekoderze

- **Przełącznik w ustawieniach** (klucz `feed_enabled`, etykieta „Aktualizacje przez menedżer pakietów”):
  `feed.apply_setting(True/False)` zapisuje albo usuwa plik `.conf`. Usunięcie pliku nie odinstalowuje
  PLMaker. Odinstalowanie pakietu (`opkg remove`) usuwa też `.conf`, żeby nie zostało źródło pakietów bez
  wtyczki.
- **Ręcznie:**
  `wget -O /etc/opkg/plmaker-feed.conf https://grabowski98.github.io/PLMaker/feed/plmaker-feed.conf && opkg update`

## Do zrobienia przez właściciela (jednorazowo)

1. **Settings → Pages → Build and deployment → Source: „GitHub Actions”.** Bez tego `deploy-pages` kończy się
   błędem.
2. Wdrożenie z `feed.yml` **zastępuje całą stronę Pages** repozytorium. Jeśli Pages ma też inną treść,
   trzeba ją dodać do katalogu `site/` w workflow.
3. Pierwszy feed: Actions → Feed → Run workflow (puste pole tagu = najnowsze stabilne wydanie).
4. Sprawdzić na dekoderze, że `opkg update` pobiera feed po **HTTPS**. Opkg w OpenATV 7.5 korzysta z libcurl.
   Jeśli pojawi się błąd SSL, sprawdź datę i godzinę dekodera oraz pakiet `ca-certificates`.

## Uwagi

- `Architecture: all`, więc feed pasuje do każdego dekodera (opkg OpenATV ma architekturę `all`).
- Feed i wbudowany aktualizator z GitHub mogą działać równocześnie, bo oba instalują ten sam pakiet.
- Wbudowany aktualizator robi przed instalacją kopię `/etc/enigma2`. Aktualizacja przez opkg tej pełnej kopii
  nie robi, ale `preinst` pakietu zawsze kopiuje ustawienia PLMaker (`/etc/enigma2/plmaker`, 5 ostatnich kopii
  w `/etc/enigma2/plmaker/backup/przed-instalacja-*`). `*.pyc` i `__pycache__` czyści `preinst` w obu
  przypadkach.
- Kompilacje eksperymentalne mają wersję z tyldą (np. `2.1.0~exp1`). Dla opkg i wbudowanego aktualizatora
  to wersja niższa niż `2.1.0`, ale wyższa niż wydania 2.0.x. Do feedu trafiają tylko wydania stabilne.
- Po aktualizacji OpenATV proponuje restart GUI. Na H11.S restart samego GUI zawiesza dekoder, dlatego
  zrestartuj **cały dekoder**.
