## Co i dlaczego / What and why

<!-- Jedno-dwa zdania. Podlinkuj zgłoszenie, jeśli jest. / One or two sentences. Link the issue, if there is one. -->

## Rodzaj / Type

- [ ] Poprawka błędu / Bug fix
- [ ] Nowa funkcja / New feature
- [ ] Dane (kolejność kanałów, aliasy, mapa piconów) / Data (channel order, aliases, picon map)
- [ ] Dokumentacja / Documentation
- [ ] Inne / Other:

## Sprawdzenie / Checks

- [ ] `python -m pytest tests -q` przechodzi; nowa funkcja albo poprawka ma test. / Tests pass; a new feature or fix has a test.
- [ ] `python packaging/build_ipk.py` buduje pakiet. / The package builds.
- [ ] Wpis w `CHANGELOG.md` (sekcja `[Unreleased]`, po polsku, bez linków). / An entry in `CHANGELOG.md` (`[Unreleased]`, in Polish, no links).
- [ ] Zmiana w README lub `docs/*.md` jest w obu językach (PL i EN). / A README or `docs/*.md` change is in both languages (PL and EN).
- [ ] W kodzie, testach, opisie i zrzutach nie ma linków od dostawcy, adresów paneli, loginów, haseł ani adresów z mojej sieci; dane testowe używają `example.invalid`. / No provider links, panel addresses, usernames, passwords or addresses from my network in code, tests, description or screenshots; test data uses `example.invalid`.
- [ ] Zmiana nie czyta i nie zmienia `lamedb`, nie usuwa cudzych bukietów bez podglądu i kopii, nie restartuje samego GUI. / The change does not read or change `lamedb`, does not remove other bouquets without a preview and a backup, and does not restart the GUI alone.
- [ ] Kod jest mój albo z projektu o licencji zgodnej z GPL-2.0-or-later (podaj źródło). / The code is mine or from a project with a GPL-2.0-or-later compatible licence (name the source).
- [ ] Na dekoderze: sprawdziłem na ______ (dekoder, obraz) / nie sprawdzałem. / On a receiver: tested on ______ (receiver, image) / not tested.

Wysyłając ten pull request, zgadzam się na publikację zmiany na licencji GPL-2.0-or-later.
By sending this pull request, I agree to publish the change under GPL-2.0-or-later.
