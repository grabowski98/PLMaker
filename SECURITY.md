# Bezpieczeństwo

_English summary: report security problems privately via GitHub's "Report a vulnerability" button
(Security tab). Never post provider links, panel addresses, usernames, passwords or unmasked logs in
a public issue._

## Jak zgłosić problem

- Użyj prywatnego zgłoszenia na GitHubie: zakładka **Security → Report a vulnerability**.
- Jeśli tego przycisku nie ma, otwórz zwykłe zgłoszenie z jednym zdaniem: że znalazłeś problem
  z bezpieczeństwem i w której części (np. aktualizator, maskowanie w logu). **Bez szczegółów.**
  Opiekun odpowie i ustali prywatny sposób przekazania reszty.
- Nie ma kontaktu e-mailowego. Nie ma też obietnicy poprawki w określonym czasie; poprawiana jest
  tylko najnowsza wersja.

## Nigdy nie publikuj

W zgłoszeniach, komentarzach, pull requestach i załącznikach **nie wklejaj**:

- linku od dostawcy (M3U, `get.php`, `player_api.php`, adres panelu), nazwy dostawcy, loginu, hasła,
  tokenu z adresu;
- plików `userbouquet.plmaker_*.tv`, `/etc/enigma2/plmaker/sources.json`,
  `/etc/epgimport/plmaker.sources.xml` (przy „EPG od dostawcy” zawiera adres z loginem);
- logu debug Enigmy i logu EPGImport bez przejrzenia – EPGImport wypisuje adresy źródeł.

`/tmp/plmaker.log` maskuje dane dostępowe (np. `u***/p***`, `http://host/***`), ale przed wysłaniem
przejrzyj go i zamień nazwę hosta dostawcy na `host.example`. Jeśli wkleiłeś coś przez pomyłkę,
zmień hasło u dostawcy – usunięcie komentarza nie usuwa go z kopii i powiadomień.

## Co PLMaker chroni

- Link, login i hasło tylko w `/etc/enigma2/plmaker/sources.json` (0600, katalog 0700); nie trafiają
  do `/etc/enigma2/settings`, eksportu ustawień ani kluczy cache.
- Log, ekrany, komunikaty błędów i wyświetlacz dekodera pokazują dane dostępowe wyłącznie zamaskowane.
- Aktualizator pobiera tylko z `api.github.com` / GitHub Releases tego repozytorium, z limitem
  rozmiaru, sprawdza SHA-256 z `SHA256SUMS` i nazwę pakietu w pliku `control`, a przed instalacją
  robi kopię ustawień.
- Logo dostawcy wskazujące na sieć lokalną lub loopback jest ignorowane; pobieranie list ma limity
  rozmiaru i czasu; obsługiwane są tylko `http://`, `https://` i pliki lokalne.

## Czego PLMaker nie chroni

- Adresy strumieni z loginem i hasłem są w plikach bukietów – tak działa każda lista IPTV w Enigma2.
  Kto ma dostęp do dekodera (FTP, SSH, OpenWebif), ma dostęp do tych danych.
- Połączenia z dostawcą po `http://` nie są szyfrowane – to zależy od dostawcy.
