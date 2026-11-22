from magpie.deezer import base_title, pick, relevance


def _r(artist, title, rank=100, id_=1):
    return {"id": id_, "title": title, "rank": rank, "artist": {"name": artist}, "album": {"title": title}}


def test_base_title():
    assert base_title("Gut Genug (mit Blumengarten & Shirin David)") == "Gut Genug"
    assert base_title("Song") == "Song"


def test_relevance_word_order_and_missing_artist():
    assert relevance("Dean Lewis", "Smells Like Teen Spirit", "Lewis dean smells like teen spirit") == 1.0
    assert relevance("Caamp", "By and By", "by and by") == 0.8
    assert relevance("Someone", "Other Song", "by and by") == 0.0


def test_relevance_requires_known_artist():
    assert relevance("KITSCHKRIEG", "Gut Genug", "gut genug", "KITSCHKRIEG feat. X") > 0
    assert relevance("Elvis Presley", "By and By", "Caamp by and by", "Caamp") == 0.0


def test_pick_skips_derivatives_and_prefers_popular():
    results = [
        _r("ext3nsion", "Du Bist Gut Genug (Tiktok Version)", 900, 1),
        _r("KITSCHKRIEG", "Gut Genug (mit Blumengarten & Shirin David)", 800, 2),
        _r("SharkBite", "DU BIST GUT GENUG (PERFECT VERSION)", 950, 3),
    ]
    assert pick(results, "du bist gut genug")["id"] == 2
    assert pick([_r("Elvis Presley", "By and By", 140, 1), _r("Caamp", "By and By", 477, 2)],
                "by and by")["id"] == 2


def test_pick_keeps_derivative_when_asked():
    results = [_r("A", "Song", 900, 1), _r("B", "Song (Karaoke Version)", 100, 2)]
    assert pick(results, "song karaoke")["id"] in (1, 2)
    assert pick([_r("B", "Song (Karaoke Version)", 100, 2)], "song karaoke")["id"] == 2


def test_pick_rejects_unrelated():
    assert pick([_r("X", "Completely Different", 999)], "by and by") is None
