import asyncio
import json

import httpx
import pytest

from magpie.lidarr import Lidarr, LidarrError, is_complete


def make(handler) -> Lidarr:
    lidarr = Lidarr("http://lidarr", "key")
    lidarr._client = httpx.AsyncClient(base_url="http://lidarr/api/v1",
                                       transport=httpx.MockTransport(handler))
    return lidarr


def test_http_errors_become_lidarr_errors():
    lidarr = make(lambda req: httpx.Response(401))
    with pytest.raises(LidarrError, match="LIDARR_API_KEY"):
        asyncio.run(lidarr.status())

    def boom(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(LidarrError, match="unreachable"):
        asyncio.run(make(boom).status())


def test_empty_body_is_accepted():
    lidarr = make(lambda req: httpx.Response(202))
    assert asyncio.run(lidarr._send("PUT", "/album/monitor", {})) == {}


def test_is_complete():
    assert is_complete({"statistics": {"trackCount": 10, "trackFileCount": 10}})
    assert not is_complete({"statistics": {"trackCount": 10, "trackFileCount": 3}})
    assert not is_complete({"statistics": {"trackCount": 0, "trackFileCount": 0}})
    assert not is_complete({})


def test_existing_album_is_updated_from_stored_resource():
    calls = []
    stored = {"id": 7, "title": "Discovery", "monitored": False, "anyField": "keep",
              "statistics": {"trackCount": 14, "trackFileCount": 0}}

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        if req.url.path.endswith("/album/lookup"):
            return httpx.Response(200, json=[{"id": 7, "title": "Discovery",
                                              "artist": {"artistName": "Daft Punk"}}])
        if req.url.path.endswith("/album/7") and req.method == "GET":
            return httpx.Response(200, json=stored)
        return httpx.Response(200, json={})

    r = asyncio.run(make(handler).add_and_search("rg"))
    assert (r.status, r.title, r.album_id, r.new_artist) == ("exists", "Daft Punk – Discovery", 7, False)
    put = next(c for c in calls if c[0] == "PUT")
    assert put[2]["anyField"] == "keep" and put[2]["monitored"] is True
    assert calls[-1][2] == {"name": "AlbumSearch", "albumIds": [7]}


def test_complete_album_is_not_searched_again():
    def handler(req: httpx.Request):
        if req.url.path.endswith("/album/lookup"):
            return httpx.Response(200, json=[{"id": 7, "title": "D", "artist": {"artistName": "A"}}])
        if req.method == "GET":
            return httpx.Response(200, json={"id": 7, "monitored": True,
                                             "statistics": {"trackCount": 2, "trackFileCount": 2}})
        raise AssertionError(f"unexpected {req.method} {req.url}")

    assert asyncio.run(make(handler).add_and_search("rg"))[0] == "complete"


def test_wait_for_refresh_ignores_other_artists(monkeypatch):
    async def fast_sleep(_):
        return None

    monkeypatch.setattr("magpie.lidarr.asyncio.sleep", fast_sleep)
    commands = [
        {"name": "RefreshArtist", "status": "started", "body": {"artistIds": []}},
        {"name": "RefreshArtist", "status": "started", "body": {"artistId": 99}},
    ]
    lidarr = make(lambda req: httpx.Response(200, json=commands))
    asyncio.run(lidarr._wait_for_refresh(5, timeout=5))  # returns at once


def test_pick_unknown_profile_is_reported():
    def handler(req: httpx.Request):
        return httpx.Response(200, json={
            "/api/v1/rootfolder": [{"path": "/music"}],
            "/api/v1/qualityprofile": [{"id": 1, "name": "Any"}],
            "/api/v1/metadataprofile": [{"id": 1, "name": "Standard"}],
        }[req.url.path])

    lidarr = Lidarr("http://lidarr", "key", quality_profile="Lossless")
    lidarr._client = httpx.AsyncClient(base_url="http://lidarr/api/v1",
                                       transport=httpx.MockTransport(handler))
    with pytest.raises(LidarrError, match="Lossless"):
        asyncio.run(lidarr.validate())


def test_undo_removes_new_artist_but_only_the_album_otherwise():
    from magpie.lidarr import AddResult
    calls = []

    def handler(req: httpx.Request):
        if req.method == "GET":
            return httpx.Response(200, json=[{"id": 5, "monitored": True}, {"id": 8, "monitored": False}])
        calls.append((req.method, req.url.path, dict(req.url.params)))
        return httpx.Response(200)

    lidarr = make(handler)
    asyncio.run(lidarr.undo_add(AddResult("added", "A – B", 5, 9, new_artist=True)))
    asyncio.run(lidarr.undo_add(AddResult("added", "A – C", 6, 9, new_artist=False)))
    # Files only through the album: deleting the artist's would take its whole folder,
    # music that was there before included.
    assert [(m, p, q["deleteFiles"]) for m, p, q in calls] == [
        ("DELETE", "/api/v1/album/5", "true"), ("DELETE", "/api/v1/artist/9", "false"),
        ("DELETE", "/api/v1/album/6", "true")]


def test_undo_keeps_new_artist_with_other_monitored_albums():
    from magpie.lidarr import AddResult
    calls = []

    def handler(req: httpx.Request):
        if req.method == "GET":
            return httpx.Response(200, json=[{"id": 5, "monitored": True}, {"id": 8, "monitored": True}])
        calls.append((req.method, req.url.path))
        return httpx.Response(200)

    asyncio.run(make(handler).undo_add(AddResult("added", "A – B", 5, 9, new_artist=True)))
    assert calls == [("DELETE", "/api/v1/album/5")]


def test_albums_leaves_out_the_ones_removed_from_lidarr():
    def handler(req: httpx.Request):
        if req.url.path == "/api/v1/album":   # what Lidarr answers when an id of the list is gone
            return httpx.Response(500, json={"message": "Expected query to return 2 rows but returned 1"})
        if req.url.path == "/api/v1/album/2":
            return httpx.Response(404)
        return httpx.Response(200, json={"id": 1})

    assert asyncio.run(make(handler).albums([1, 2])) == [{"id": 1}]

    def down(req: httpx.Request):   # an error of another kind must not look like "removed"
        return httpx.Response(500 if req.url.path == "/api/v1/album" else 503)

    with pytest.raises(LidarrError, match="503"):
        asyncio.run(make(down).albums([1, 2]))
