# Jak pomóc

Dziękuję, że chcesz pomóc. To projekt hobbystyczny z jednym opiekunem: zgłoszenia i pull requesty są
mile widziane, ale nie ma obietnicy odpowiedzi, przeglądu ani wydania w określonym czasie. Małe,
jednotematyczne zmiany mają największą szansę.

_English: issues and pull requests in English are welcome too. The rules below apply in full: no
provider links or credentials anywhere, tests must pass, contributions are GPL-2.0-or-later._

## Zasady

- **Nic prywatnego i nic od dostawcy.** Nigdy nie wklejaj linków do list IPTV, adresów paneli,
  loginów, haseł, tokenów ani nazw dostawców – ani w zgłoszeniach, ani w kodzie, ani w testach.
  Dane testowe używają domeny `example.invalid` i loginów w rodzaju `testuser` / `testpass`.
- **Tylko własny kod.** Nie kopiuj kodu, tekstów UI ani grafik z projektów bez licencji (np. AJPanel)
  ani z licencją niezgodną z GPL-2.0-or-later. Pomysły – tak; kod – pisany od zera.
- **Bezpieczeństwo ustawień użytkownika.** PLMaker nie czyta i nie zmienia `lamedb`, nie usuwa cudzych
  bukietów bez wyraźnej zgody i podglądu, a przed każdą zmianą robi kopię. Zmiana, która to narusza,
  nie zostanie przyjęta.
- **Bez restartu samego GUI** (`TryQuitMainloop(session, 3)`) – tylko pełny restart dekodera (2).
- **Moduły logiki bez importów `enigma` na poziomie modułu** – testy działają na PC bez Enigmy.
- **Teksty interfejsu po polsku**, prosto i spójnie z istniejącymi ekranami.
- Wysyłając zmianę, zgadzasz się na jej publikację na licencji **GPL-2.0-or-later**.

## Środowisko

Wystarczy Python 3.12 (lub nowszy) i pytest:

```sh
python -m pip install pytest
python -m pytest tests -q
```

Budowanie pakietu (czysty Python, bez `ar`/`tar`; wynik deterministyczny):

```sh
python packaging/build_ipk.py
# -> packaging/dist/enigma2-plugin-extensions-plmaker_<wersja>_all.ipk
```

Wersja pakietu pochodzi z `__version__` w `src/PLMaker/__init__.py`.

## Pull request

1. Testy przechodzą (`python -m pytest tests -q`); nowa funkcja albo poprawka ma test.
2. Wpis w sekcji `[Unreleased]` w [CHANGELOG.md](CHANGELOG.md) – krótko, po polsku, bez linków
   (ten tekst użytkownik zobaczy na dekoderze).
3. Jeśli zmieniasz coś w działaniu na dekoderze, napisz, na jakim obrazie i dekoderze to sprawdziłeś
   (albo że nie sprawdziłeś).

## Wydanie (opiekun)

1. Podbij `__version__` w `src/PLMaker/__init__.py`, przenieś wpisy z `[Unreleased]` do nowej sekcji
   `## [x.y.z] - RRRR-MM-DD` w CHANGELOG.md.
2. Commit, tag `vx.y.z` (musi się zgadzać z `__version__`), push tagu.
3. Workflow `release.yml` uruchomi testy, zbuduje `.ipk`, policzy `SHA256SUMS` i utworzy wydanie
   na GitHubie z opisem z CHANGELOG.md. Wersja z myślnikiem (np. `2.1.0-beta.1`) jest oznaczana jako
   pre-release – aktualizator pobiera ją tylko przy włączonych wersjach testowych.
