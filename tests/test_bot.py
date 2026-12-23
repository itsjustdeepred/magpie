import time

from magpie import bot


def test_format_tracklist_highlights_and_escapes():
    tracks = [f"Track {i}" for i in range(1, 21)] + ["<Target> & Co"]
    out = bot._format_tracklist(tracks, "<target> & co", limit=5)
    lines = out.splitlines()
    assert lines[-2] == "▶️ <b>21. &lt;Target&gt; &amp; Co</b>"
    assert lines[-1] == "… +16"
    assert len(lines) == 6


def test_format_tracklist_without_target():
    assert "<b>" not in bot._format_tracklist(["a", "b"], "")


def test_truncate_cuts_on_line_boundary():
    text = "\n".join(f"<b>line {i}</b>" for i in range(200))
    out = bot._truncate(text, 1024)
    assert len(out) <= 1024
    assert out.endswith("\n…")
    assert out.count("<b>") == out.count("</b>")


def test_pending_evicts_oldest_not_everything(monkeypatch):
    monkeypatch.setattr(bot, "MAX_PENDING", 3)
    bot.PENDING.clear()
    tokens = [bot._store_pending(bot.Pending([], owner=1)) for _ in range(5)]
    assert list(bot.PENDING) == tokens[-3:]


def test_pending_expires():
    bot.PENDING.clear()
    token = bot._store_pending(bot.Pending([], owner=None))
    bot.PENDING[token].created = time.monotonic() - bot.PENDING_TTL - 1
    assert bot._get_pending(token) is None
    assert token not in bot.PENDING


def test_queue_line():
    line = bot._queue_line({
        "artist": {"artistName": "Daft Punk"}, "album": {"title": "Discovery"},
        "size": 200, "sizeleft": 50, "trackedDownloadState": "downloading", "timeleft": "00:05:00",
    })
    assert line == "• Daft Punk – Discovery · 75% · downloading · 00:05:00"


def test_undo_removes_album_and_watch():
    import asyncio
    from types import SimpleNamespace

    from magpie import bot
    from magpie.lidarr import AddResult

    added = AddResult("added", "Turk Murphy – Turk No. 3", 15719, 422, new_artist=True)
    texts, undone, removed = [], [], []

    class FakeLidarr:
        async def undo_add(self, r):
            undone.append(r)

    class FakeWatcher:
        def remove(self, album_id, chat_id):
            removed.append((album_id, chat_id))

    async def fake_update(q, text, markup=None):
        texts.append(text)

    bot._update_prompt, orig = fake_update, bot._update_prompt
    try:
        ctx = SimpleNamespace(bot_data={"lidarr": FakeLidarr(), "watcher": FakeWatcher()})
        asyncio.run(bot._undo(None, ctx, bot.Pending([], owner=1, added=added), chat_id=42))
    finally:
        bot._update_prompt = orig
    assert undone == [added] and removed == [(15719, 42)]
    assert "Turk Murphy" in texts[-1]


def test_double_tap_adds_once(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from magpie.lidarr import AddResult
    from magpie.musicbrainz import Candidate

    added = []

    class FakeLidarr:
        async def add_and_search(self, mbid):
            added.append(mbid)
            await asyncio.sleep(0.01)
            return AddResult("exists", "A – B", 5)

    async def answer(*a, **kw):
        await asyncio.sleep(0.001)          # a round trip to Telegram

    async def fake_update(q, text, markup=None):
        pass

    monkeypatch.setattr(bot, "_update_prompt", fake_update)
    cand = Candidate("A", "am", "T", "B", "rg", "Album", 100)
    token = bot._store_pending(bot.Pending([cand], owner=1))
    ctx = SimpleNamespace(bot_data={"lidarr": FakeLidarr(), "cfg": SimpleNamespace(
        is_allowed=lambda c, u: True, is_admin=lambda u: False)})
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=1), effective_user=SimpleNamespace(id=1),
        callback_query=SimpleNamespace(data=f"a:{token}:0", message=None, answer=answer))

    async def main():
        await asyncio.gather(bot.on_button(update, ctx), bot.on_button(update, ctx))

    asyncio.run(main())
    assert added == ["rg"]


def test_commands_work_in_channels():
    from datetime import datetime

    from telegram import Chat, Message, MessageEntity, Update, User

    from magpie.config import Config

    app = bot.build_app(Config("1:a", "http://lidarr", "key", None, None, None, None), None)
    app.bot._bot_user = User(9, "magpie", True, username="magpie_bot")
    post = Message(1, datetime.now(), Chat(-1001, "channel"), text="/id",
                   entities=[MessageEntity("bot_command", 0, 3)])
    post.set_bot(app.bot)
    update = Update(1, channel_post=post)
    matched = [h.callback for h in app.handlers[0] if h.check_update(update) not in (None, False)]
    assert matched == [bot.cmd_id]


def test_no_results_for_a_long_text_fits_in_a_message(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from magpie.resolver import TrackQuery

    async def nothing(*a, **kw):
        return None

    async def no_candidates(*a):
        return []

    async def resolve(text):
        return TrackQuery(raw=text)

    monkeypatch.setattr(bot.resolver, "resolve", resolve)
    monkeypatch.setattr(bot.musicbrainz, "find_artist", nothing)
    monkeypatch.setattr(bot.musicbrainz, "search", no_candidates)
    monkeypatch.setattr(bot, "_via_deezer", nothing)
    texts = []

    class Note:
        async def edit_text(self, text, **kw):
            texts.append(text)

    update = SimpleNamespace(effective_message=None, effective_user=None,
                             effective_chat=SimpleNamespace(id=1))
    asyncio.run(bot._search_and_prompt(update, SimpleNamespace(), Note(), "x" * 4090))
    assert len(texts) == 1 and len(texts[0]) <= 4096
