# Funkcje eksperymentalne (wersja 2.1, w przygotowaniu)

Polski | [English](eksperymentalne.en.md)

> [!NOTE]
> Te funkcje są w fazie testów (od wersji 2.1.0). Każda jest domyślnie wyłączona. Opis może się jeszcze zmienić.

Wszystkie są w **Ustawienia → Zaawansowane → Funkcje eksperymentalne**. Każda ma jeden przełącznik
i **domyślnie jest wyłączona**. Po wyłączeniu wszystkiego PLMaker działa jak wydanie stabilne: nie
startują żadne wątki, porty ani timery, a moduły eksperymentalne nie są nawet ładowane. Pilnują tego
testy `tests/test_exp_lifecycle.py` i `tests/test_exp_integration.py`.

Klucze API, tokeny, hasła i PIN-y trafiają do plików z prawami 0600 (`/etc/enigma2/plmaker/extras.json`,
`sources_backup.json`, `state.json`), nigdy do `/etc/enigma2/settings` ani do logu. Zmiany działają od
razu po zapisie (zielony). Wyjątkiem są wpisy w menu audycji: archiwum i nagrywanie pojawiają się po
restarcie dekodera.

Po instalacji testowej warto przesłać `/tmp/plmaker.log`. Dane dostępowe są w nim maskowane, ale przed
wysłaniem przejrzyj go jeszcze raz (zob. [SECURITY.md](../SECURITY.md)).

## Zrzuty ekranu

<table>
  <tr>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/funkcje-eksperymentalne.png"><img src="screenshots/eksperymentalne/funkcje-eksperymentalne.png" alt="Ekran Funkcje eksperymentalne: przekaźnik strumienia, źródło zapasowe, blokada rodzicielska" width="400"></a><br><sub>Ustawienia → Zaawansowane → Funkcje eksperymentalne</sub></td>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/panel-www-ustawienia.png"><img src="screenshots/eksperymentalne/panel-www-ustawienia.png" alt="Ustawienia panelu WWW na telefonie; adres i PIN zasłonięte" width="400"></a><br><sub>Panel WWW: ustawienia (adres i PIN zasłonięte)</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/epg-archiwum-menu.png"><img src="screenshots/eksperymentalne/epg-archiwum-menu.png" alt="Menu audycji w programie TV z pozycjami PLMaker: nagraj audycję, nagrania, odtwórz z archiwum" width="400"></a><br><sub>Program TV: INFO, potem MENU</sub></td>
    <td align="center" valign="top" width="50%"><a href="screenshots/eksperymentalne/panel-www-telefon.png"><img src="screenshots/eksperymentalne/panel-www-telefon.png" alt="Panel WWW na telefonie: logowanie PIN-em" width="220"></a><br><sub>Panel WWW na telefonie: logowanie</sub></td>
  </tr>
</table>

## Funkcje

| Funkcja | Co robi | Jak sprawdzić | Znane ograniczenia |
|---|---|---|---|
| **Przekaźnik strumienia** | Kanały na żywo idą przez lokalny bufor `127.0.0.1:8765` (domyślnie 24 MB, start po 4 s). Po zerwaniu połączenia przekaźnik sam łączy się ponownie, a odtwarzacz dostaje w tym czasie zapas z bufora. | Włącz, przełącz kanał IPTV; w logu pojawi się „Przekaźnik [token]: start kanału”. Odłącz na chwilę internet: obraz powinien wrócić bez restartu kanału. | Tylko kanały na żywo (nie filmy). Gdy port jest zajęty, pojawia się komunikat i przekaźnik nie działa. Po `relay_give_up_s` (90 s) rezygnuje. |
| **Źródło zapasowe** | Gdy kanał u głównego dostawcy nie wraca po N próbach watchdoga (domyślnie 2), włącza ten sam kanał od drugiego dostawcy. Po 10 min próbuje wrócić do głównego. | Podaj link zapasowy, włącz, zaktualizuj kanały (powstanie mapa kanałów). Zablokuj na routerze serwer głównego dostawcy. | Kanały są dopasowywane po nazwie. Kanał bez odpowiednika u zapasowego dostawcy się nie przełączy. |
| **Blokada rodzicielska** | Bukiety i kategorie 18+ oraz wybrane bukiety wymagają 4-cyfrowego PIN-u (zapisany jest tylko skrót). Odblokowanie trwa 1 h albo do przejścia w czuwanie. Wyłączenie blokady i zmiana listy też wymagają PIN-u. Po 5 błędach blokada na 5, 10, 20… min. | Ustaw PIN i wejdź w Playerze w kategorię 18+. W „Szukaj” filmy z zablokowanych kategorii są ukryte. | Kanały TV chroni kontrola rodzicielska Enigmy (opcja „Użyj kontroli rodzicielskiej Enigmy” i włączona kontrola w Enigmie); bez niej lista kanałów nie pyta o PIN. „Kontynuuj”, „Ulubione” i „Nowe odcinki” pokazują to, co ktoś już obejrzał lub dodał po podaniu PIN-u. |
| **Archiwum z programu TV** | Na minionej audycji: INFO, potem MENU, potem „PLMaker: odtwórz z archiwum” (catch-up dostawcy). | Po włączeniu zrestartuj dekoder. Wybierz kanał z archiwum i audycję sprzed godziny. | Tylko panel Xtream i kanały z `tv_archive`. Do restartu wpis zostaje w menu także po wyłączeniu (wtedy mówi „Funkcja jest wyłączona”). |
| **Nagrywanie kanałów IPTV** | INFO na audycji, potem MENU, potem „PLMaker: nagraj audycję”. Margines 2 min przed i 5 min po. Nagrywa timerem Enigmy albo własnym zapisem PLMaker (`.ts` + `.meta`); lista „Nagrania PLMaker” pozwala anulować i usuwać. | Po włączeniu zrestartuj dekoder. Zaplanuj krótką audycję i sprawdź plik w folderze nagrań. | Konto na 1 połączenie: nagrywanie czeka, aż przełączysz na nagrywany kanał. Gdy dysk nie jest zamontowany, czeka i nie zapisuje do pamięci flash. Pełny dysk kończy nagranie z błędem. |
| **Nowe odcinki** | Raz dziennie, po odświeżeniu filmów i seriali (nocnym albo ręcznym), sprawdza ulubione seriale. Pokazuje komunikat i wiersz „Nowe odcinki ›” na starcie Playera (OK odtwarza, MENU usuwa z listy). | Dodaj serial do ulubionych i poczekaj na odświeżenie. Pierwsze sprawdzenie tylko zapamiętuje stan. | Sprawdzenie najwyżej raz na 20 h. Obejrzane odcinki znikają z listy. |
| **Napisy z OpenSubtitles** | W trakcie filmu MENU, potem „Napisy z OpenSubtitles…”. Pobiera plik `.srt` i zamienia go na UTF-8. | Wpisz darmowy klucz API (opensubtitles.com: konto, potem „API consumers”), opcjonalnie login dla większego limitu. | Dzienny limit pobrań OpenSubtitles (z kontem większy). Bez klucza funkcja tylko podpowiada, gdzie go wpisać. |
| **Panel WWW** | Strona na telefonie w sieci lokalnej (`http://IP-dekodera:8780`, 6-cyfrowy PIN z ekranu TV). Pokazuje stan, zmienia źródło, uruchamia aktualizację i test. Udostępnia `/api/status?token=…` dla Home Assistant. Może się też pokazać w **OpenWebif → Dodatki → PLMaker** (`http://IP-dekodera/plmaker`, po restarcie dekodera, także przez Twoje proxy HTTPS do OpenWebif); osobny port można wtedy wyłączyć. | Włącz, odczytaj adres i PIN w „Adres i PIN panelu ›”, zaloguj się z telefonu. | Tylko adresy prywatne (LAN). Limit 5 błędnych PIN-ów na adres. Zmiana PIN-u wylogowuje telefony. Bez HTTPS (tylko sieć domowa). |
| **Powiadomienia** | Telegram (token bota i chat ID) albo webhook Home Assistant: koniec konta za N dni, nieudana aktualizacja, obraz nie wraca. | Wpisz token i chat ID, a w panelu WWW użyj „Wyślij test powiadomień”. | Limit wysyłek, żeby nie zasypać czatu. Bez internetu powiadomienie przepada. |
| **Aktualizacje przez menedżer pakietów** | Dodaje `/etc/opkg/plmaker-feed.conf` (feed na GitHub Pages). Nowe wersje widać w „Aktualizacja oprogramowania”. | Włącz, potem `opkg update` i `opkg list-upgradable`. | Feed musi najpierw opublikować opiekun projektu (zob. [feed.md](feed.md)). Do feedu trafiają tylko wydania stabilne. |
| **Test prędkości serwera** | W „Status konta” pozycja „Test prędkości serwera”: 10 s filmu z „Kontynuuj” (kanału na żywo nie – serwer wysyła go tylko w tempie obrazu). Wynik w Mbit/s porównany z potrzebami: SD 2,5, HD 5, Full HD 8, 4K 25 Mbit/s. Opcjonalnie podpowiedź o VPN (np. na routerze), gdy serwer nie wystarcza na Full HD. | Włącz, otwórz Status konta i wybierz test. Oglądany kanał IPTV zatrzyma się na 10 s i wróci sam. | Mierzy jeden strumień w danej chwili, a wynik zależy też od Twojego łącza. Kanał oglądany przez przekaźnik: przekaźnik od razu zwalnia połączenie na czas testu. |

## Instalator i polecenie `plmaker`

W wersji 2.1 instalator przed pytaniem o restart prosi: **„Wklej link od dostawcy (M3U, get.php albo
http://host:port) – Enter = pomiń”**. Wklejanego linku nie widać na ekranie (jak hasła) i nie trafia on
do logu; dla samego adresu panelu `http://host:port` padnie jeszcze pytanie o login i hasło. Link
trafia tylko do `/etc/enigma2/plmaker/sources.json` (prawa 0600), a po restarcie PLMaker **sam zrobi
pierwszą aktualizację kanałów** (bez pytania o usuwanie innych bukietów; nowe bukiety dopisze poniżej
obecnych) i pokaże krótki komunikat. Bez pytania: `PLMAKER_LINK='http://…' sh install.sh -y` (przy
`http://host:port` także `PLMAKER_USER` i `PLMAKER_PASS`); z opcją `-y` bez tej zmiennej instalator
pomija link.

Pakiet instaluje też polecenie `plmaker` w konsoli dekodera:

| Polecenie | Co robi |
|---|---|
| `plmaker link` | wklejasz link od dostawcy (niewidoczny), zapis jak w kreatorze; potem „Zaktualizować kanały teraz? [T/n]” |
| `plmaker update` | aktualizuje kanały w działającej Enigmie (postęp i wynik na ekranie TV) |
| `plmaker update media` | aktualizuje filmy i seriale |
| `plmaker epg` | pobiera teraz program TV (EPGImport) w działającej Enigmie |
| `plmaker status` | wersja, ostatnia aktualizacja, liczba kanałów, ważność konta (bez sieci i bez danych logowania) |
| `plmaker help` | pomoc |

`plmaker update` zostawia zlecenie w pliku `/tmp/plmaker.trigger`; wtyczka sprawdza go co 5 sekund
(działa także przy wyłączonych funkcjach eksperymentalnych).

## Dla testujących

- Testy: `python -m pytest tests -q`. Funkcje eksperymentalne sprawdzają pliki `tests/test_exp_*.py`,
  a błędy z audytu 2.1 plik `tests/test_audit_2_1.py`.
- Pakiet: `python packaging/build_ipk.py`, plik w `packaging/dist/`.
