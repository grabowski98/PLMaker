#!/bin/sh
# PLMaker - instalator jedną linijką (GPL-2.0-or-later)
# Copyright (C) 2026 Grabowski98
#
# Użycie (na dekoderze, jako root):
#   wget -qO- https://raw.githubusercontent.com/grabowski98/PLMaker/main/install.sh | sh
#   ... | sh -s -- -y            bez pytań (domyślne odpowiedzi, na końcu restart dekodera)
#   ... | sh -s -- -y --no-reboot   bez pytań i bez restartu (też PLMAKER_NO_REBOOT=1)
#   ... | sh -s -- --dry-run     tylko sprawdzenie, nic nie zmienia
#   ... | sh -s -- --uninstall   usuwa wtyczkę, zostawia dane i bukiety
#   PLMAKER_IPK=/tmp/plik.ipk sh install.sh    instalacja z lokalnego pliku (offline)
#   PLMAKER_LINK=... sh install.sh -y           link od dostawcy bez pytania (nie trafia na ekran ani do logu)
#
# Zasady: POSIX sh / busybox ash. Nigdy "opkg upgrade" całego systemu, nigdy usuwanie innych pakietów,
# nigdy zmiany w lamedb/bukietach/ustawieniach (są tylko kopiowane do kopii zapasowej), nigdy restart
# samego GUI (zawiesza część dekoderów) - tylko pełny "reboot". Bez terminala (ssh bez -t) i bez -y:
# odpowiedzi domyślne, bez restartu. Cały skrypt siedzi w funkcji main,
# wywołanej w ostatniej linii: przy "wget | sh" powłoka wczytuje całość, zanim cokolwiek wykona.

set -u

REPO="grabowski98/PLMaker"
PKG="enigma2-plugin-extensions-plmaker"
PLUGIN_DIR="/usr/lib/enigma2/python/Plugins/Extensions/PLMaker"
OLD_PLUGIN_DIR="/usr/lib/enigma2/python/Plugins/Extensions/PolIPTV"
DATA_DIR="/etc/enigma2/plmaker"
TMPD="/tmp/plmaker-install"
LOG="/tmp/plmaker-install.log"
UA="PLMaker-installer"
API_LATEST="https://api.github.com/repos/${REPO}/releases/latest"
API_LIST="https://api.github.com/repos/${REPO}/releases?per_page=10"
DL_LATEST="https://github.com/${REPO}/releases/latest/download"
DL_PREFIX="https://github.com/${REPO}/releases/download/"
MIN_FREE_KB=10240
MAX_IPK_BYTES=10485760

# Zależności: wymagane instaluje bez pytania (po zgodzie na instalację), opcjonalne - po pytaniu.
REQUIRED_PKGS="python3-core python3-json python3-xml python3-twisted-web python3-requests enigma2-plugin-extensions-epgimport"

ASSUME_YES=0
NO_REBOOT=0
case ${PLMAKER_NO_REBOOT:-} in
	1|[TtYy]*) NO_REBOOT=1 ;;
esac
TESTOWA=0
DRY_RUN=0
MODE=install
TMPD_CREATED=0
FAILED=0
IPK=""
IPK_NAME=""
IPK_VER=""
BACKUP_FILE=""
STTY_OFF=0
SECRET=""
LINK_SAVED=0

# ------------------------------------------------------------------ wypisywanie i log

say() {
	printf '%s\n' "$*"
	printf '%s\n' "$*" >>"$LOG" 2>/dev/null
}
ok() { say "  [OK]     $*"; }
info() { say "  [INFO]   $*"; }
warn() { say "  [UWAGA]  $*"; }
bad() { say "  [BŁĄD]   $*"; FAILED=1; }
step() {
	say ""
	say "=== $* ==="
}
die() {
	say ""
	say "  [BŁĄD]   $*"
	say ""
	say "Instalacja przerwana. Na dekoderze nic nie zostało zepsute."
	say "Szczegóły zapisałem w pliku: $LOG"
	exit 1
}

# Polecenie z wyjściem tylko do logu; stdin z /dev/null, żeby nic nie czytało z rury "wget | sh".
run() {
	printf '$ %s\n' "$*" >>"$LOG" 2>/dev/null
	"$@" >>"$LOG" 2>&1 </dev/null
}

# Echo terminala z powrotem (po ukrytym wpisywaniu linku/hasła) - też z pułapki EXIT/INT.
tty_echo_on() {
	if [ "$STTY_OFF" = 1 ]; then
		stty echo </dev/tty 2>/dev/null
		STTY_OFF=0
		printf '\n' >/dev/tty 2>/dev/null
	fi
}

cleanup() {
	tty_echo_on
	SECRET=""
	if [ "$TMPD_CREATED" = 1 ]; then
		rm -rf "$TMPD"
		TMPD_CREATED=0
	fi
}

have_tty() {
	(exec </dev/tty) 2>/dev/null
}

# ask "Pytanie [T/n]" T|N -> 0 = tak. Odpowiedź z /dev/tty (stdin to rura z wget).
# Bez terminala (ssh bez -t) - odpowiedź domyślna; restartu wtedy nie ma (reboot_prompt).
ask() {
	q=$1
	def=$2
	if [ "$ASSUME_YES" = 1 ]; then
		say "$q -> $def (opcja -y)"
		[ "$def" = T ]
		return
	fi
	if ! have_tty; then
		say "$q -> $def (brak terminala, odpowiedź domyślna)"
		[ "$def" = T ]
		return
	fi
	while :; do
		printf '%s ' "$q"
		ans=""
		read -r ans </dev/tty || ans=""
		printf '%s %s\n' "$q" "$ans" >>"$LOG" 2>/dev/null
		case $ans in
			"") [ "$def" = T ]; return ;;
			[TtYy]*) return 0 ;;
			[Nn]*) return 1 ;;
			*) say "Wpisz T (tak) albo N (nie) i naciśnij Enter." ;;
		esac
	done
}

usage() {
	cat <<'EOF'
PLMaker - instalator

  wget -qO- https://raw.githubusercontent.com/grabowski98/PLMaker/main/install.sh | sh

Opcje (przy "| sh" podawaj je po "sh -s --"):
  -y, --yes       bez pytań: domyślne odpowiedzi, na końcu restart dekodera
  --no-reboot     bez restartu na końcu (też PLMAKER_NO_REBOOT=1); PLMaker zadziała
                  po pełnym restarcie dekodera
  --dry-run       tylko sprawdzenie dekodera i wydania, nic nie zmienia
  --testowa       najnowsza wersja razem z testowymi (pre-release), do sprawdzania nowych funkcji
  --uninstall     usuwa wtyczkę PLMaker (ustawienia, bukiety i picony zostają)
  -h, --help      ta pomoc

Bez terminala (ssh bez -t) i bez -y: odpowiedzi domyślne, bez restartu dekodera.

Link od dostawcy: instalator na końcu pyta o link (wpisywanie niewidoczne, Enter = pomiń).
Bez pytania:  PLMAKER_LINK='http://...' sh install.sh -y   (dla http://host:port także
PLMAKER_USER i PLMAKER_PASS). Później w konsoli:  plmaker link

Instalacja z pliku bez internetu do GitHuba:
  PLMAKER_IPK=/tmp/enigma2-plugin-extensions-plmaker_2.0.1_all.ipk sh install.sh
  (jeśli obok leży SHA256SUMS, suma zostanie sprawdzona)

Log: /tmp/plmaker-install.log
EOF
}

# ------------------------------------------------------------------ narzędzia

# Wolne miejsce w KB (puste, gdy nie da się ustalić).
free_kb() {
	{ df -Pk "$1" 2>/dev/null || df -k "$1" 2>/dev/null; } | awk 'NR>1 && NF>=4 {v=$(NF-2)} END {if (v != "") print v}'
}

# Urządzenie (1. kolumna df) - do sprawdzenia, czy katalog to osobny dysk, a nie pamięć flash.
dev_of() {
	{ df -P "$1" 2>/dev/null || df "$1" 2>/dev/null; } | awk 'NR>1 && NF>=4 {v=$1} END {print v}'
}

# fetch URL PLIK - pobranie przez curl albo wget (z przekierowaniami). 0 = sukces.
fetch() {
	f_url=$1
	f_out=$2
	printf '$ fetch %s\n' "$f_url" >>"$LOG" 2>/dev/null
	# nigdy rm na /dev/null - root skasowalby urzadzenie, a curl/wget zrobilby z niego zwykly plik
	[ "$f_out" = /dev/null ] || rm -f "$f_out" 2>/dev/null
	if command -v curl >/dev/null 2>&1; then
		curl -fsSL --connect-timeout 20 --max-time 300 -A "$UA" -o "$f_out" "$f_url" >>"$LOG" 2>&1 </dev/null && return 0
	fi
	if command -v wget >/dev/null 2>&1; then
		wget -q -T 30 -U "$UA" -O "$f_out" "$f_url" >>"$LOG" 2>&1 </dev/null && return 0
	fi
	[ "$f_out" = /dev/null ] || rm -f "$f_out" 2>/dev/null
	return 1
}

sha256_of() {
	if command -v sha256sum >/dev/null 2>&1; then
		sha256sum "$1" 2>/dev/null | awk '{print tolower($1)}'
	elif command -v python3 >/dev/null 2>&1; then
		python3 -I -c 'import hashlib,sys
h = hashlib.sha256()
with open(sys.argv[1], "rb") as f:
    for b in iter(lambda: f.read(65536), b""):
        h.update(b)
print(h.hexdigest())' "$1" 2>/dev/null
	fi
}

# Skrót dla nazwy pliku z SHA256SUMS ("<sha256>  <nazwa>" albo "<sha256> *<nazwa>").
sha_from_sums() {
	awk -v n="$2" '{f=$2; sub(/^\*/, "", f); sub(/^\.\//, "", f); if (f == n) {print tolower($1); exit}}' "$1"
}

is_hex64() {
	printf '%s' "$1" | grep -Eq '^[0-9a-f]{64}$'
}

version_of() {
	[ -f "$1/__init__.py" ] || return 0
	sed -n "s/^__version__[ ]*=[ ]*[\"']\\([^\"']*\\)[\"'].*/\\1/p" "$1/__init__.py" 2>/dev/null | head -n 1
}

ipk_version_from_name() {
	printf '%s\n' "$1" | sed -n 's/^enigma2-plugin-extensions-plmaker_\([^_/]*\)_all\.ipk$/\1/p'
}

is_installed() {
	[ -f "$TMPD/installed" ] && grep -q "^$1 - " "$TMPD/installed"
}

in_feed() {
	opkg list "$1" 2>/dev/null </dev/null | grep -q "^$1 - "
}

make_tmpd() {
	rm -rf "$TMPD" 2>/dev/null
	mkdir "$TMPD" 2>/dev/null || die "Nie mogę utworzyć katalogu tymczasowego $TMPD."
	TMPD_CREATED=1
	chmod 700 "$TMPD" 2>/dev/null
}

image_name() {
	n=""
	if [ -f /etc/image-version ]; then
		d=$(sed -n 's/^creator=//p; s/^distro=//p' /etc/image-version 2>/dev/null | head -n 1)
		v=$(sed -n 's/^imageversion=//p' /etc/image-version 2>/dev/null | head -n 1)
		[ -n "$v" ] || v=$(sed -n 's/^version=//p' /etc/image-version 2>/dev/null | head -n 1)
		n=$(printf '%s %s' "$d" "$v" | sed 's/^ *//; s/ *$//')
	fi
	if [ -z "$n" ] && [ -f /etc/os-release ]; then
		n=$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null | tr -d '"' | head -n 1)
	fi
	if [ -z "$n" ] && [ -f /etc/issue ]; then
		n=$(sed 's/\\[a-zA-Z]//g; s/^ *//; s/ *$//' /etc/issue 2>/dev/null | grep -v '^$' | head -n 1)
	fi
	[ -n "$n" ] || n="nieznany"
	printf '%s\n' "$n"
}

# ------------------------------------------------------------------ kroki

banner() {
	say ""
	say "=================================================="
	say "  PLMaker – instalator · © 2026 Grabowski98"
	say "=================================================="
}

check_time_ok() {
	y=$(date +%Y 2>/dev/null)
	case $y in
		''|*[!0-9]*) return 1 ;;
	esac
	[ "$y" -ge 2026 ]
}

try_sync_time() {
	if command -v ntpdate >/dev/null 2>&1; then
		run ntpdate -u pool.ntp.org && return 0
	fi
	if command -v ntpd >/dev/null 2>&1; then
		ntpd -n -q -p pool.ntp.org >>"$LOG" 2>&1 </dev/null &
		t_pid=$!
		t_i=0
		while [ "$t_i" -lt 15 ] && kill -0 "$t_pid" 2>/dev/null; do
			sleep 1
			t_i=$((t_i + 1))
		done
		kill "$t_pid" 2>/dev/null
		wait "$t_pid" 2>/dev/null
	fi
	check_time_ok
}

prechecks() {
	step "Sprawdzam dekoder"

	if [ "$(id -u 2>/dev/null)" = 0 ]; then
		ok "Konto administratora (root)."
	else
		bad "Skrypt musi działać jako root (zaloguj się na dekoder jako root)."
	fi

	if [ -d /usr/lib/enigma2/python ]; then
		ok "To jest dekoder z Enigma2. Obraz: $(image_name)"
	else
		bad "Nie widzę Enigma2 (/usr/lib/enigma2/python). PLMaker działa tylko na dekoderach z Enigma2."
	fi

	if command -v python3 >/dev/null 2>&1; then
		pv=$(python3 -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null </dev/null)
		ok "Python ${pv:-3}."
	else
		bad "Brak Pythona 3. PLMaker wymaga obrazu z Pythonem 3 (np. OpenATV 7.x, OpenPLi 9.x)."
	fi

	if command -v opkg >/dev/null 2>&1; then
		ok "Menedżer pakietów opkg jest dostępny."
	else
		bad "Brak programu opkg - nie umiem instalować pakietów na tym obrazie."
	fi

	if command -v opkg >/dev/null 2>&1; then
		ar=$(opkg print-architecture 2>/dev/null </dev/null | awk '$1=="arch" && $2!="all" && $2!="any" && $2!="noarch" {printf "%s ", $2}')
		info "Architektura: $(uname -m 2>/dev/null) ${ar:+(opkg: ${ar% })} - pakiet PLMaker jest uniwersalny (_all)."
	fi

	for d in /usr /tmp; do
		fk=$(free_kb "$d")
		if [ -z "$fk" ]; then
			warn "Nie umiem sprawdzić wolnego miejsca w $d - próbuję dalej."
		elif [ "$fk" -ge "$MIN_FREE_KB" ]; then
			ok "Wolne miejsce w $d: $((fk / 1024)) MB."
		else
			bad "Za mało miejsca w $d: $((fk / 1024)) MB (potrzeba co najmniej $((MIN_FREE_KB / 1024)) MB)."
		fi
	done

	if check_time_ok; then
		ok "Data i godzina wyglądają dobrze: $(date '+%Y-%m-%d %H:%M')."
	else
		warn "Zła data na dekoderze ($(date '+%Y-%m-%d' 2>/dev/null)). Bez dobrej daty połączenia HTTPS się nie udają."
		if [ "$DRY_RUN" = 0 ] && try_sync_time; then
			ok "Ustawiłem datę z internetu: $(date '+%Y-%m-%d %H:%M')."
		else
			bad "Ustaw datę: Menu → Ustawienia → System → Czas (synchronizacja z internetem), potem uruchom instalator jeszcze raz."
		fi
	fi

	if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
		bad "Brak programu wget i curl - nie mam czym pobrać pakietu."
	elif fetch "https://github.com/robots.txt" "$TMPD/robots.txt"; then
		rm -f "$TMPD/robots.txt" 2>/dev/null
		ok "Internet działa, GitHub odpowiada."
	elif [ -n "${PLMAKER_IPK:-}" ]; then
		warn "GitHub nie odpowiada - instaluję z lokalnego pliku, więc nie jest potrzebny."
	else
		bad "Nie mogę połączyć się z github.com. Sprawdź internet w dekoderze (Menu → Ustawienia → Sieć)."
		info "Na starszych obrazach wget nie obsługuje HTTPS - wtedy wpisz: opkg update && opkg install wget"
	fi

	v=$(version_of "$PLUGIN_DIR")
	if [ -n "$v" ]; then
		info "PLMaker jest już zainstalowany: wersja $v (zostanie zaktualizowany lub naprawiony)."
	elif [ -d "$PLUGIN_DIR" ]; then
		info "Są resztki PLMaker w $PLUGIN_DIR (bez numeru wersji) - instalacja je nadpisze."
	else
		info "PLMaker nie jest jeszcze zainstalowany."
	fi
	ov=$(version_of "$OLD_PLUGIN_DIR")
	if [ -n "$ov" ] || [ -d "$OLD_PLUGIN_DIR" ]; then
		info "Jest stara wtyczka PolIPTV ${ov:+$ov }- PLMaker ją zastąpi i przeniesie jej ustawienia (kopia zostaje)."
	fi

	if [ "$FAILED" = 1 ]; then
		die "Dekoder nie spełnia warunków (szczegóły wyżej). Popraw to i uruchom instalator ponownie."
	fi
}

# Ustala IPK, IPK_NAME, IPK_VER; plik pobrany i sprawdzony (poza --dry-run).
get_release() {
	step "Pobieram najnowszą wersję PLMaker"

	if [ -n "${PLMAKER_IPK:-}" ]; then
		IPK=$PLMAKER_IPK
		IPK_NAME=${IPK##*/}
		[ -f "$IPK" ] || die "Nie ma pliku $IPK (zmienna PLMAKER_IPK)."
		case $IPK_NAME in
			*.ipk) ;;
			*) die "Plik $IPK_NAME nie jest pakietem .ipk." ;;
		esac
		sz=$(wc -c <"$IPK" | tr -d ' ')
		[ "$sz" -le "$MAX_IPK_BYTES" ] || die "Plik $IPK_NAME jest za duży jak na PLMaker ($sz B)."
		IPK_VER=$(ipk_version_from_name "$IPK_NAME")
		info "Instalacja z lokalnego pliku: $IPK"
		sums="${IPK%/*}/SHA256SUMS"
		[ "$sums" != "$IPK/SHA256SUMS" ] || sums="./SHA256SUMS"
		if [ -f "$sums" ]; then
			verify_sha "$IPK" "$sums"
		else
			warn "Obok pliku nie ma SHA256SUMS - nie mogę sprawdzić sumy kontrolnej."
			ask "Instalować mimo to (plik masz z pewnego źródła)? [T/n]" T || die "Przerwano na Twoją prośbę."
		fi
		return 0
	fi

	tag=""
	url=""
	sums_url=""
	api="$API_LATEST"
	if [ "$TESTOWA" = 1 ]; then
		api="$API_LIST"
		info "Opcja --testowa: biorę najnowsze wydanie, także testowe."
	fi
	if fetch "$api" "$TMPD/release.json"; then
		parsed=$(python3 -I -c 'import json, re, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
if isinstance(d, list):
    d = next((r for r in d if not r.get("draft")), {})
ipk = sums = ""
for a in d.get("assets") or []:
    n = str(a.get("name") or ""); u = str(a.get("browser_download_url") or "")
    if re.match(r"^enigma2-plugin-extensions-plmaker_([^_/]+)_all\.ipk$", n): ipk = u
    elif n == "SHA256SUMS": sums = u
print(str(d.get("tag_name") or "")); print(ipk); print(sums)' "$TMPD/release.json" 2>>"$LOG" </dev/null)
		if [ -z "$parsed" ]; then
			parsed=$(printf '%s\n%s\n%s\n' \
				"$(grep -o '"tag_name"[ ]*:[ ]*"[^"]*"' "$TMPD/release.json" | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/')" \
				"$(grep -o '"browser_download_url"[ ]*:[ ]*"[^"]*"' "$TMPD/release.json" | sed 's/.*"\(https[^"]*\)"$/\1/' | grep '/enigma2-plugin-extensions-plmaker_[^_/]*_all\.ipk$' | head -n 1)" \
				"$(grep -o '"browser_download_url"[ ]*:[ ]*"[^"]*"' "$TMPD/release.json" | sed 's/.*"\(https[^"]*\)"$/\1/' | grep '/SHA256SUMS$' | head -n 1)")
		fi
		tag=$(printf '%s\n' "$parsed" | sed -n 1p)
		url=$(printf '%s\n' "$parsed" | sed -n 2p)
		sums_url=$(printf '%s\n' "$parsed" | sed -n 3p)
	else
		warn "API GitHuba nie odpowiedziało (np. limit zapytań) - używam linku do najnowszego wydania."
	fi

	if [ -z "$url" ] || [ -z "$sums_url" ]; then
		# Zapas bez API: SHA256SUMS najnowszego wydania zawiera nazwę pakietu.
		sums_url="$DL_LATEST/SHA256SUMS"
		fetch "$sums_url" "$TMPD/SHA256SUMS" || die "Nie mogę pobrać informacji o wydaniu z GitHuba. Spróbuj za godzinę."
		n=$(awk '{f=$2; sub(/^\*/, "", f); sub(/^\.\//, "", f); print f}' "$TMPD/SHA256SUMS" |
			grep -E '^enigma2-plugin-extensions-plmaker_[^_/]+_all\.ipk$' | head -n 1)
		[ -n "$n" ] || die "Najnowsze wydanie nie zawiera pakietu PLMaker."
		url="$DL_LATEST/$n"
	fi

	case $url in
		"$DL_PREFIX"*|"$DL_LATEST"/*) ;;
		*) die "Nieoczekiwany adres pakietu: $url" ;;
	esac
	case $sums_url in
		"$DL_PREFIX"*|"$DL_LATEST"/*) ;;
		*) die "Nieoczekiwany adres SHA256SUMS: $sums_url" ;;
	esac
	IPK_NAME=${url##*/}
	IPK_VER=$(ipk_version_from_name "$IPK_NAME")
	[ -n "$IPK_VER" ] || die "Nieoczekiwana nazwa pakietu: $IPK_NAME"
	ok "Najnowsza wersja: $IPK_VER${tag:+ (wydanie $tag)}."

	cur=$(version_of "$PLUGIN_DIR")
	if [ -n "$cur" ] && [ "$cur" = "$IPK_VER" ]; then
		info "Masz już tę wersję - zainstaluję ją ponownie (to naprawia uszkodzoną instalację)."
	fi

	if [ "$DRY_RUN" = 1 ]; then
		info "Tryb próbny: nie pobieram pakietu."
		return 0
	fi

	[ -f "$TMPD/SHA256SUMS" ] || fetch "$sums_url" "$TMPD/SHA256SUMS" || die "Nie mogę pobrać pliku SHA256SUMS."
	IPK="$TMPD/$IPK_NAME"
	info "Pobieram $IPK_NAME ..."
	fetch "$url" "$IPK" || die "Nie udało się pobrać pakietu. Sprawdź internet i spróbuj ponownie."
	sz=$(wc -c <"$IPK" | tr -d ' ')
	[ "$sz" -le "$MAX_IPK_BYTES" ] || die "Pobrany plik jest podejrzanie duży ($sz B) - przerywam."
	ok "Pobrano ($((sz / 1024)) KB) do $TMPD/."
	verify_sha "$IPK" "$TMPD/SHA256SUMS"
}

verify_sha() {
	exp=$(sha_from_sums "$2" "${1##*/}")
	is_hex64 "$exp" || die "W SHA256SUMS nie ma sumy dla ${1##*/} - nie zainstaluję niesprawdzonego pliku."
	act=$(sha256_of "$1")
	is_hex64 "$act" || die "Nie umiem policzyć sumy SHA-256 (brak sha256sum i python3)."
	if [ "$act" != "$exp" ]; then
		die "Suma kontrolna SHA-256 się NIE zgadza - plik jest uszkodzony albo podmieniony. Nic nie zainstalowałem."
	fi
	ok "Suma kontrolna SHA-256 zgodna - plik jest oryginalny i cały."
}

deps() {
	step "Sprawdzam dodatkowe pakiety"
	opkg list-installed 2>/dev/null </dev/null >"$TMPD/installed"

	missing_req=""
	for p in $REQUIRED_PKGS; do
		is_installed "$p" || missing_req="$missing_req $p"
	done
	opt_sa=""
	for p in enigma2-plugin-systemplugins-serviceapp exteplayer3; do
		is_installed "$p" || opt_sa="$opt_sa $p"
	done
	opt_pil=""
	is_installed python3-pillow || opt_pil="python3-pillow"

	if [ -z "$missing_req$opt_sa$opt_pil" ]; then
		ok "Wszystkie potrzebne i zalecane pakiety są już zainstalowane."
	else
		[ -z "$missing_req" ] || info "Brakuje potrzebnych:${missing_req}"
		[ -z "$opt_sa$opt_pil" ] || info "Brakuje zalecanych (opcjonalnych):${opt_sa}${opt_pil:+ $opt_pil}"
	fi

	if [ "$DRY_RUN" = 1 ]; then
		info "Tryb próbny: niczego nie instaluję."
		return 0
	fi

	info "Odświeżam listę pakietów (opkg update) - to tylko lista, system nie jest aktualizowany ..."
	if run opkg update; then
		ok "Lista pakietów odświeżona."
	else
		warn "Część źródeł pakietów nie odpowiedziała - próbuję dalej."
	fi

	for p in $missing_req; do
		install_dep "$p"
	done

	if [ -n "$opt_sa" ]; then
		say ""
		say "  ServiceApp + exteplayer3: lepszy odtwarzacz strumieni (typ usługi 5002)."
		say "  Kanały szybciej się przełączają i rzadziej zacinają. Zalecane."
		if ask "  Zainstalować? [T/n]" T; then
			for p in $opt_sa; do install_dep "$p"; done
		else
			info "Pomijam - PLMaker użyje zwykłego odtwarzacza (4097)."
		fi
	fi
	if [ -n "$opt_pil" ]; then
		say ""
		say "  Pillow (python3-pillow): ładne, przeskalowane logotypy kanałów (picony)."
		if ask "  Zainstalować? [T/n]" T; then
			install_dep "$opt_pil"
		else
			info "Pomijam - picony będą bez skalowania."
		fi
	fi
}

install_dep() {
	if ! in_feed "$1"; then
		warn "Pakietu $1 nie ma w źródłach tego obrazu - pomijam."
		return 0
	fi
	info "Instaluję $1 ..."
	if run opkg install --no-install-recommends "$1"; then
		ok "Zainstalowano $1."
	else
		warn "Nie udało się zainstalować $1 (szczegóły w $LOG) - próbuję dalej."
	fi
}

backup() {
	step "Kopia zapasowa ustawień"
	bk_dir=""
	root_dev=$(dev_of /)
	for d in /media/hdd /media/usb; do
		[ -d "$d" ] || continue
		[ "$(dev_of "$d")" != "$root_dev" ] || continue
		fk=$(free_kb "$d")
		if [ -z "$fk" ] || [ "$fk" -lt "$MIN_FREE_KB" ]; then continue; fi
		if mkdir -p "$d/backup" 2>/dev/null && : >"$d/backup/.plmaker-test" 2>/dev/null; then
			rm -f "$d/backup/.plmaker-test"
			bk_dir="$d/backup"
			break
		fi
	done
	if [ -z "$bk_dir" ]; then
		bk_dir=/tmp
		warn "Nie ma dysku ani pendrive'a - kopia trafi do /tmp i ZNIKNIE po restarcie dekodera."
		warn "Jeśli chcesz ją zachować, skopiuj ją przed restartem (np. przez FTP)."
	fi

	set --
	for d in etc/enigma2 etc/epgimport etc/tuxbox; do
		[ -e "/$d" ] && set -- "$@" "$d"
	done
	if [ $# = 0 ]; then
		warn "Nie ma czego kopiować (/etc/enigma2 nie istnieje)."
		return 0
	fi
	if [ "$DRY_RUN" = 1 ]; then
		info "Tryb próbny: kopia trafiłaby do $bk_dir/"
		return 0
	fi

	BACKUP_FILE="$bk_dir/plmaker-kopia-$(date +%Y%m%d-%H%M%S).tar.gz"
	# Kopia zawiera hasła do list IPTV - tylko dla roota.
	if (umask 077 && tar -czf "$BACKUP_FILE" -C / "$@") >>"$LOG" 2>&1 </dev/null; then
		chmod 600 "$BACKUP_FILE" 2>/dev/null
		ok "Zrobiłem kopię ustawień, kanałów i EPG:"
		say "           $BACKUP_FILE"
	else
		rm -f "$BACKUP_FILE" 2>/dev/null
		BACKUP_FILE=""
		die "Nie udało się zrobić kopii zapasowej - nie instaluję bez kopii."
	fi
}

# pkg_is WERSJA -> 0, gdy opkg ma PLMaker w tej wersji i pliki wtyczki też ją mają
pkg_is() {
	[ -n "$1" ] || return 1
	[ "$(version_of "$PLUGIN_DIR")" = "$1" ] || return 1
	[ "$(pkg_ver)" = "$1" ]
}

# pkg_ver -> wersja PLMaker w bazie opkg ('' gdy brak)
pkg_ver() {
	opkg list-installed 2>/dev/null </dev/null |
		awk -v p="$PKG" '$1 == p && $2 == "-" {print $3; exit}'
}

clean_pyc() {
	[ -d "$1" ] || return 0
	rm -rf "$1/__pycache__" 2>/dev/null
	find "$1" -name '*.pyc' -exec rm -f {} \; 2>/dev/null
}

restore_hint() {
	if [ -n "$BACKUP_FILE" ]; then
		say "Jeśli coś przestało działać, przywróć ustawienia z kopii i uruchom dekoder ponownie:"
		say "    tar -xzf $BACKUP_FILE -C / && sync && reboot"
	fi
}

install_ipk() {
	step "Instaluję PLMaker"
	clean_pyc "$PLUGIN_DIR"
	info "Usunąłem stare pliki .pyc (żeby dekoder nie wczytał starej wersji)."
	out="$TMPD/opkg-install.txt"
	o_pre=$(pkg_ver)
	printf '$ opkg install --force-reinstall --force-downgrade %s\n' "$IPK" >>"$LOG"
	if opkg install --force-reinstall --force-downgrade --no-install-recommends "$IPK" >"$out" 2>&1 </dev/null; then
		cat "$out" >>"$LOG"
	else
		o_rc=$?
		cat "$out" >>"$LOG"
		# Ta sama wersja przed instalacja (np. zajeta blokada opkg) albo slady nieudanego rozpakowania PLMakera
		# (pelny flash: .control nowej wersji jest juz zapisany, pliki nie) - to zawsze porazka.
		if [ "$o_pre" != "$IPK_VER" ] && pkg_is "$IPK_VER" &&
			! grep -qiE 'failed to extract|package debris|half-installed|reinstreq|could not lock' "$out"; then
			# opkg zglosil blad przy cudzym pakiecie obrazu (np. kod 255), a PLMaker jest juz w nowej wersji
			warn "opkg zakończył się kodem $o_rc (problem z innym pakietem obrazu),"
			say "           ale PLMaker $IPK_VER jest zainstalowany. Szczegóły w $LOG"
		else
			say ""
			say "  [BŁĄD]   opkg nie zainstalował pakietu. Ostatnie komunikaty:"
			tail -n 20 "$out" | sed 's/^/           /'
			say ""
			restore_hint
			die "Instalacja PLMaker się nie powiodła."
		fi
	fi
	clean_pyc "$PLUGIN_DIR"

	got=$(version_of "$PLUGIN_DIR")
	if [ -z "$got" ]; then
		say "$(tail -n 20 "$out")"
		restore_hint
		die "Pakiet się zainstalował, ale nie widzę plików wtyczki w $PLUGIN_DIR."
	fi
	if [ -n "$IPK_VER" ] && [ "$got" != "$IPK_VER" ]; then
		warn "Zainstalowana wersja to $got, a oczekiwałem $IPK_VER."
	else
		ok "PLMaker $got zainstalowany."
	fi
}

# ------------------------------------------------------------------ link od dostawcy
# Link (i hasło) nigdy nie idą na ekran, do logu ani do argumentów procesów: czytanie z /dev/tty z wyłączonym
# echem, zapis przez moduł wtyczki (cli.py, ten sam format co settings.save_source, sources.json 0600) z danymi
# na stdin. Flaga first_run_autoupdate: po restarcie PLMaker sam robi pierwszą aktualizację kanałów.

PY_CLI='import sys; sys.path.append("/usr/lib/enigma2/python"); from Plugins.Extensions.PLMaker import cli; sys.exit(cli.main(sys.argv[1:]))'

# Zapas, gdyby moduł wtyczki się nie zaimportował: ten sam schemat JSON, prawa 0600, flaga w state.json.
PY_DIRECT='import json, os, sys
from urllib.parse import urlsplit
lines = (sys.stdin.read().split("\n") + ["", "", ""])[:3]
link, user, pw = lines[0].strip(), lines[1].strip(), lines[2]
try:
    u = urlsplit(link)
    name = ("%s:%d" % (u.hostname, u.port) if u.port else u.hostname) or "IPTV"
except ValueError:
    name = "IPTV"
d = "/etc/enigma2/plmaker"
os.makedirs(d, 0o700, exist_ok=True)
os.chmod(d, 0o700)
def put(path, obj):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
put(d + "/sources.json", {"version": 1, "source": {"link": link, "name": name, "password": pw, "username": user}})
st = {}
try:
    with open(d + "/state.json") as f:
        st = json.load(f)
except Exception:
    st = {}
if not isinstance(st, dict):
    st = {}
st["first_run_autoupdate"] = True
put(d + "/state.json", st)
'

# read_secret "Pytanie" -> $SECRET (bez echa; echo wraca też przy Ctrl+C dzięki pułapce)
read_secret() {
	SECRET=""
	printf '%s ' "$1" >/dev/tty
	if stty -echo </dev/tty 2>/dev/null; then
		STTY_OFF=1
	fi
	IFS= read -r SECRET </dev/tty || SECRET=""
	tty_echo_on
}

# link_problem LINK -> komunikat (pusty = link poprawny). Nigdy nie wypisuje linku.
link_problem() {
	case $1 in
		http://?*|https://?*) ;;
		*) printf '%s' "Link musi zaczynać się od http:// albo https://."; return ;;
	esac
	if [ "${#1}" -gt 2048 ]; then
		printf '%s' "Link jest za długi (najwyżej 2048 znaków)."
		return
	fi
	case $1 in
		*" "*|*"	"*) printf '%s' "Link nie może zawierać spacji." ;;
	esac
}

# needs_login LINK -> 0, gdy to sam adres panelu (http://host:port, /player_api.php, /c, /panel)
needs_login() {
	case $1 in
		*[Uu][Ss][Ee][Rr][Nn][Aa][Mm][Ee]=*) return 1 ;;
	esac
	r=${1#*://}
	h=${r%%/*}
	case $h in
		*@*) return 1 ;;
	esac
	p=${r#"$h"}
	p=${p%%\?*}
	p=${p%%#*}
	p=${p#/}
	p=${p%/}
	case $p in
		""|[Pp][Ll][Aa][Yy][Ee][Rr]_[Aa][Pp][Ii].[Pp][Hh][Pp]|[Cc]|[Pp][Aa][Nn][Ee][Ll]) return 0 ;;
	esac
	return 1
}

# save_link LINK LOGIN HASLO -> zapis przez wtyczkę (zapasowo bezpośrednio); dane tylko na stdin
save_link() {
	printf '# zapis linku od dostawcy (tresc pominieta)\n' >>"$LOG" 2>/dev/null
	printf '%s\n%s\n%s\n' "$1" "$2" "$3" | python3 -c "$PY_CLI" link --stdin --first-run >>"$LOG" 2>&1
	rc=$?
	# 1 = nie zaimportował się moduł wtyczki; 2/3 = zły link albo błąd zapisu (bez zapasu)
	[ "$rc" = 1 ] || return "$rc"
	printf '# modul wtyczki niedostepny - zapis bezposredni\n' >>"$LOG" 2>/dev/null
	printf '%s\n%s\n%s\n' "$1" "$2" "$3" | python3 -c "$PY_DIRECT" >>"$LOG" 2>&1
}

link_step() {
	step "Link od dostawcy"
	link=${PLMAKER_LINK:-}
	user=${PLMAKER_USER:-}
	pass=${PLMAKER_PASS:-}
	if [ -n "$link" ]; then
		msg=$(link_problem "$link")
		if [ -n "$msg" ]; then
			warn "PLMAKER_LINK: $msg Pomijam - link wkleisz później (plmaker link)."
			link=""
			pass=""
			return 0
		fi
		info "Link z PLMAKER_LINK (nie pokazuję go)."
	else
		if [ "$ASSUME_YES" = 1 ] || ! have_tty; then
			info "Pomijam (bez pytań). Link wkleisz w PLMaker albo w konsoli: plmaker link"
			return 0
		fi
		say "Jeśli masz już link od dostawcy telewizji, wklej go teraz - po restarcie PLMaker"
		say "sam zrobi bukiety. Wpisywany link nie jest widoczny ani zapisywany w logu."
		while :; do
			read_secret "Wklej link od dostawcy (M3U, get.php albo http://host:port) – Enter = pomiń:"
			link=$SECRET
			SECRET=""
			if [ -z "$link" ]; then
				info "Pominięto. Link wkleisz w PLMaker albo w konsoli: plmaker link"
				return 0
			fi
			msg=$(link_problem "$link")
			[ -z "$msg" ] && break
			warn "$msg Spróbuj jeszcze raz (Enter = pomiń)."
		done
	fi
	if needs_login "$link"; then
		if [ -z "$user" ] || [ -z "$pass" ]; then
			if [ "$ASSUME_YES" = 1 ] || ! have_tty; then
				warn "Ten adres wymaga loginu i hasła (PLMAKER_USER, PLMAKER_PASS) - pomijam zapis."
				link=""
				pass=""
				return 0
			fi
			printf '%s ' "Login od dostawcy:"
			user=""
			read -r user </dev/tty || user=""
			read_secret "Hasło od dostawcy (niewidoczne):"
			pass=$SECRET
			SECRET=""
		fi
		if [ -z "$user" ] || [ -z "$pass" ]; then
			warn "Bez loginu i hasła nie zapiszę tego adresu. Link wkleisz później (plmaker link)."
			link=""
			pass=""
			return 0
		fi
	else
		user=""
		pass=""
	fi
	if save_link "$link" "$user" "$pass"; then
		LINK_SAVED=1
		ok "Link zapisany tylko dla PLMaker (plik $DATA_DIR/sources.json, prawa 0600)."
		ok "Po restarcie PLMaker sam zrobi pierwszą aktualizację kanałów."
	else
		warn "Nie udało się zapisać linku - wkleisz go w PLMaker albo w konsoli: plmaker link"
	fi
	link=""
	user=""
	pass=""
}

finish() {
	link_step
	step "Gotowe"
	say "Jak zacząć:"
	say "  1. Dekoder musi się uruchomić ponownie (pełny restart, nie tylko GUI)."
	if [ "$LINK_SAVED" = 1 ]; then
		say "  2. Po restarcie PLMaker sam zrobi bukiety z polskimi kanałami i program TV"
		say "     (komunikat na ekranie; to potrwa kilka minut)."
		say "  3. Ustawienia: przycisk MENU → Wtyczki → PLMaker."
	else
		say "  2. Potem: przycisk MENU → Wtyczki → PLMaker."
		say "  3. Przy pierwszym uruchomieniu kreator poprosi o link do listy kanałów:"
		say "     wklej link (M3U albo Xtream) otrzymany od dostawcy telewizji."
		say "  4. PLMaker sam zrobi bukiety z polskimi kanałami i program TV."
	fi
	say "W konsoli: plmaker help (link, aktualizacja, stan)."
	say ""
	[ -z "$BACKUP_FILE" ] || say "Kopia ustawień sprzed instalacji: $BACKUP_FILE"
	say "Log instalacji: $LOG"
	say ""
	reboot_prompt "PLMaker zadziała po pełnym restarcie dekodera"
}

reboot_warning() {
	warn "Na Zgemma H11S restart potrafi zawisnąć na czarnym ekranie."
	say "           Jeśli trwa ponad 2 minuty, odłącz zasilanie na 10 s i włącz dekoder."
}

# reboot_prompt "Co bez restartu" - pełny restart tylko z terminalem albo z -y, nigdy przy --no-reboot
reboot_prompt() {
	if [ "$NO_REBOOT" = 1 ]; then
		info "Nie restartuję dekodera (opcja --no-reboot)."
	elif [ "$ASSUME_YES" != 1 ] && ! have_tty; then
		info "Nie restartuję dekodera sam (brak terminala, bez opcji -y)."
	else
		reboot_warning
		if ask "Uruchomić ponownie dekoder teraz? [T/n]" T; then
			say "Restartuję dekoder ... (połączenie z konsolą zostanie zerwane)"
			cleanup
			sync
			reboot
			exit 0
		fi
		say "Dobrze. $1 (w konsoli: reboot)."
		return 0
	fi
	say "$1 (w konsoli: reboot)."
	reboot_warning
}

uninstall() {
	step "Odinstalowanie PLMaker"
	[ "$(id -u 2>/dev/null)" = 0 ] || die "Skrypt musi działać jako root."
	command -v opkg >/dev/null 2>&1 || die "Brak programu opkg."
	v=$(version_of "$PLUGIN_DIR")
	if ! opkg list-installed 2>/dev/null </dev/null | grep -q "^$PKG - "; then
		if [ -d "$PLUGIN_DIR" ]; then
			info "Pakietu $PKG nie ma w opkg, ale są pliki w $PLUGIN_DIR."
		else
			info "PLMaker nie jest zainstalowany - nie ma czego usuwać."
			return 0
		fi
	else
		info "Zainstalowany PLMaker ${v:-?}."
	fi
	say ""
	say "Usunę tylko wtyczkę PLMaker. ZOSTANĄ: ustawienia ($DATA_DIR), bukiety, picony"
	say "i kanały. Jeśli chcesz też usunąć bukiety PLMaker, odpowiedz N i najpierw użyj"
	say "w PLMaker opcji 'Usuń bukiety PLMaker', potem uruchom to jeszcze raz."
	if [ "$DRY_RUN" = 1 ]; then
		info "Tryb próbny: nic nie usuwam."
		return 0
	fi
	ask "Usunąć wtyczkę PLMaker? [t/N]" N || die "Przerwano na Twoją prośbę - nic nie usunąłem."

	backup
	if opkg list-installed 2>/dev/null </dev/null | grep -q "^$PKG - "; then
		run opkg remove "$PKG" || { restore_hint; die "opkg nie usunął pakietu (szczegóły w $LOG)."; }
	fi
	clean_pyc "$PLUGIN_DIR"
	if [ -d "$PLUGIN_DIR" ]; then
		find "$PLUGIN_DIR" -depth -type d -exec rmdir {} \; 2>/dev/null
	fi
	if [ -d "$PLUGIN_DIR" ]; then
		warn "W $PLUGIN_DIR zostały jakieś pliki - zostawiam je."
	fi
	ok "PLMaker usunięty. Ustawienia zostały w $DATA_DIR."
	say ""
	reboot_prompt "Wtyczka zniknie z menu po pełnym restarcie dekodera"
}

# ------------------------------------------------------------------ main

main() {
	while [ $# -gt 0 ]; do
		case $1 in
			-y|--yes) ASSUME_YES=1 ;;
			--no-reboot) NO_REBOOT=1 ;;
			-n|--dry-run) DRY_RUN=1 ;;
			--uninstall) MODE=uninstall ;;
			--testowa|--beta) TESTOWA=1 ;;
			-h|--help) usage; exit 0 ;;
			*) usage; printf '\nNieznana opcja: %s\n' "$1"; exit 2 ;;
		esac
		shift
	done

	umask 022
	: >"$LOG" 2>/dev/null && chmod 600 "$LOG" 2>/dev/null
	{
		printf 'PLMaker install.sh - %s\n' "$(date 2>/dev/null)"
		printf 'tryb=%s dry_run=%s yes=%s no_reboot=%s lokalny_ipk=%s\n' "$MODE" "$DRY_RUN" "$ASSUME_YES" \
			"$NO_REBOOT" "${PLMAKER_IPK:+tak}"
	} >>"$LOG" 2>/dev/null

	trap cleanup EXIT
	trap 'say ""; say "Przerwano."; exit 130' INT TERM HUP

	banner
	if [ "$MODE" = uninstall ]; then
		make_tmpd
		uninstall
		exit 0
	fi

	say "Co zrobię (krok po kroku, wszystko z wyjaśnieniem):"
	say "  1. Sprawdzę dekoder: obraz, Python, miejsce, internet, datę."
	say "  2. Pobiorę najnowszy PLMaker z GitHuba i sprawdzę sumę kontrolną."
	say "  3. Doinstaluję brakujące pakiety (o opcjonalne zapytam)."
	say "  4. Zrobię kopię ustawień (/etc/enigma2, EPG, tuxbox)."
	say "  5. Zainstaluję wtyczkę, zapytam o link od dostawcy i zaproponuję restart dekodera."
	say "Nie aktualizuję systemu, nie usuwam pakietów, nie zmieniam Twoich kanałów."
	if [ "$DRY_RUN" = 1 ]; then
		say ""
		say "TRYB PRÓBNY (--dry-run): tylko sprawdzam, niczego nie zmieniam."
	else
		say ""
		ask "Kontynuować? [T/n]" T || { say "Dobrze, nic nie zmieniłem."; exit 0; }
	fi

	make_tmpd
	prechecks
	get_release
	deps
	backup
	if [ "$DRY_RUN" = 1 ]; then
		step "Wynik sprawdzenia"
		ok "Dekoder jest gotowy na instalację PLMaker${IPK_VER:+ $IPK_VER}."
		say "Tryb próbny: nic nie zostało zmienione. Log: $LOG"
		exit 0
	fi
	install_ipk
	finish
	exit 0
}

main "$@"
