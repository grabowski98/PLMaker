# -*- coding: utf-8 -*-
# Kolejnosc kanalow i bukietow tematycznych wzorowana na liscie Bzyk83 (data/order_pl.json, model.LIVE_CATEGORIES)
from PLMaker import cleaner
from PLMaker.model import THEMATIC_KEYS


def _in_theme(theme, names):
    """Nazwy z tematu theme posortowane jak w bukiecie (popularity_rank)."""
    for n in names:
        assert cleaner.order_theme(n) == theme, n
    return sorted(names, key=cleaner.popularity_rank)


def test_general_first_ten():
    want = ["TVP 1 HD", "TVP 2 HD", "TVN HD", "Polsat HD", "TV PULS HD", "Puls 2 HD", "TVN 7 HD", "TV4 HD",
            "TTV HD", "Nowa TV", "WP", "Metro HD", "ZOOM", "Polsat 2 HD", "Super Polsat HD"]
    shuffled = list(reversed(want))
    assert _in_theme("ogolne", shuffled) == want
    assert [cleaner.popularity_rank(n) for n in want[:10]] == list(range(1, 11))


def test_sport_first_entries():
    want = ["Eurosport 1 Poland HD", "Eurosport 2 Poland HD", "Eurosport 3 HD", "Eurosport 4 HD", "TVP Sport HD",
            "CANAL+ SPORT HD", "CANAL+ SPORT 2 HD", "Eleven Sports 1 HD", "Polsat Sport 1", "Polsat Sport Fight HD",
            "CANAL+ EXTRA 1", "Polsat Sport Premium 1", "Polsat Sport Extra 1", "Golf Zone"]
    assert _in_theme("sport", list(reversed(want))) == want


def test_music_first_entries():
    want = ["4Fun Dance", "4Fun Kids", "4Fun.TV", "Disco Polo Music", "Eska Rock HD", "Eska TV Extra HD",
            "Eska TV HD", "NUTA GOLD", "NUTA TV"]
    assert _in_theme("muzyka", list(reversed(want))) == want


def test_films_news_kids_first_entries():
    films = ["CANAL+ 4K ULTRA HD", "CANAL+ PREMIUM HD", "CANAL+ 1 HD", "CANAL+ FILM HD", "Cinemax HD", "HBO HD"]
    news = ["TVP INFO HD", "TVN 24 HD", "TVN24 BiS HD", "Polsat News HD", "Wydarzenia 24 HD", "TV Republika"]
    kids = ["Disney Channel HD", "Disney XD", "Disney Junior", "Cartoon Network Poland HD", "TVP ABC"]
    assert _in_theme("filmy_seriale", list(reversed(films))) == films
    assert _in_theme("informacyjne", list(reversed(news))) == news
    assert _in_theme("dzieci", list(reversed(kids))) == kids


def test_topics_from_bzyk_bouquets():
    assert cleaner.order_theme("TVN Fabula") == "filmy_seriale"
    assert cleaner.order_theme("TVP Seriale") == "filmy_seriale"
    assert cleaner.order_theme("Da Vinci") == "dzieci"
    assert cleaner.order_theme("Polsat Games") == "dzieci"
    assert cleaner.order_theme("TVN Turbo") == "dokumentalne"      # celowo zostaje (magazyn motoryzacyjny)
    assert cleaner.order_theme("4Fun Kids") == "muzyka"            # celowo zostaje (kanal muzyczny)


def test_unlisted_keep_relative_order_after_listed():
    r = cleaner.popularity_rank
    assert r("Mango") < r("Polsat 1") < r("iTVN")                  # spoza Bzyk83: za listowanymi, stara kolejnosc
    assert r("TVP 3") < r("TVP Rozrywka")


def test_thematic_bouquet_order():
    assert THEMATIC_KEYS[:6] == ["ogolne", "filmy_seriale", "sport", "muzyka", "informacyjne", "dzieci"]
    assert THEMATIC_KEYS.index("dokumentalne") < THEMATIC_KEYS.index("regionalne")
    assert THEMATIC_KEYS[-1] == "dorosli"
