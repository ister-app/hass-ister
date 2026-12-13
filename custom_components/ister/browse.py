"""The media browser tree, search, and what a browse id means for playback.

A content id is ``kind/arg[/arg]``. Playable items carry their *source* too
(``track/<album>/<track>``), because that is what a player needs: it builds a
play queue from the source and starts at the item.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.media_player import BrowseError, BrowseMedia, MediaClass

from . import queries
from .api import IsterClient
from .const import MAX_BROWSE_ITEMS, PAGE_SIZE

# (content type, content id, image) -> URL the frontend can load.
Thumbnailer = Callable[[str, str, dict[str, Any]], str | None]

# Library types with something a player can be told to play.
_LIBRARY_CLASS = {
    "MOVIE": MediaClass.MOVIE,
    "SHOW": MediaClass.TV_SHOW,
    "MUSIC": MediaClass.MUSIC,
    "BOOK": MediaClass.DIRECTORY,
    "PODCAST": MediaClass.PODCAST,
}

_LABELS = {
    "en": {
        "root": "Ister",
        "artists": "Artists",
        "albums": "Albums",
        "season": "Season {n}",
        "specials": "Specials",
        "episode": "Episode {n}",
        "track": "Track {n}",
        "chapter": "Chapter {n}",
    },
    "nl": {
        "root": "Ister",
        "artists": "Artiesten",
        "albums": "Albums",
        "season": "Seizoen {n}",
        "specials": "Specials",
        "episode": "Aflevering {n}",
        "track": "Nummer {n}",
        "chapter": "Hoofdstuk {n}",
    },
}


@dataclass(frozen=True, slots=True)
class QueueTarget:
    """What to append to a running play queue: one item, or a whole album."""

    media_type: str | None = None
    media_id: str | None = None
    album_id: str | None = None


@dataclass(frozen=True, slots=True)
class PlayTarget:
    """Arguments of a PLAY_MEDIA device command."""

    media_type: str
    media_id: str
    start_id: str | None = None


def pick_cover(images: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """The cover a player would show: the admin's choice, else the lowest id."""
    covers = [i for i in images or [] if str(i.get("type", "")).upper() == "COVER"]
    if not covers:
        return None
    return min(covers, key=lambda i: (not i.get("selected"), str(i.get("id"))))


def _title(metadata: list[dict[str, Any]] | None) -> str | None:
    return next((m["title"] for m in metadata or [] if m.get("title")), None)


def _split(content_id: str) -> tuple[str, list[str]]:
    kind, *args = content_id.split("/")
    return kind, args


class IsterBrowser:
    """Builds browse nodes for one user on one server."""

    def __init__(self, client: IsterClient, thumbnail: Thumbnailer, language: str) -> None:
        self._client = client
        self._thumbnail = thumbnail
        self._labels = _LABELS.get(language.split("-")[0], _LABELS["en"])

    # --- building blocks -------------------------------------------------

    def _node(
        self,
        kind: str,
        *args: str,
        title: str,
        media_class: str,
        can_play: bool = False,
        can_expand: bool = True,
        images: list[dict[str, Any]] | None = None,
        children: list[BrowseMedia] | None = None,
        children_media_class: str | None = None,
    ) -> BrowseMedia:
        content_id = "/".join((kind, *args))
        cover = pick_cover(images)
        return BrowseMedia(
            media_class=media_class,
            media_content_id=content_id,
            media_content_type=kind,
            title=title,
            can_play=can_play,
            can_expand=can_expand,
            thumbnail=self._thumbnail(kind, content_id, cover) if cover else None,
            children=children,
            children_media_class=children_media_class,
        )

    async def _pages(
        self, document: str, field: str, variables: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Every row of a paged query, up to the browse cap."""
        rows: list[dict[str, Any]] = []
        page = 0
        while len(rows) < MAX_BROWSE_ITEMS:
            result = await self._client.async_query(
                document, {**variables, "page": page, "size": PAGE_SIZE}
            )
            data = result.get(field) or {}
            content = data.get("content") or []
            rows.extend(content)
            page += 1
            if not content or page >= int(data.get("totalPages") or 0):
                break
        return rows[:MAX_BROWSE_ITEMS]

    def _movie(self, movie: dict[str, Any]) -> BrowseMedia:
        year = movie.get("releaseYear")
        title = f"{movie['name']} ({year})" if year else movie["name"]
        return self._node(
            "movie", movie["id"], title=title, media_class=MediaClass.MOVIE,
            can_play=True, can_expand=False, images=movie.get("images"),
        )

    def _show(self, show: dict[str, Any], **extra: Any) -> BrowseMedia:
        return self._node(
            "show", show["id"], title=show["name"], media_class=MediaClass.TV_SHOW,
            can_play=True, images=show.get("images"), **extra,
        )

    def _season_title(self, number: int) -> str:
        if number == 0:
            return self._labels["specials"]
        return self._labels["season"].format(n=number)

    def _episode(
        self, show_id: str, episode: dict[str, Any], *, prefix: str | None = None
    ) -> BrowseMedia:
        number = episode.get("number")
        name = _title(episode.get("metadata")) or self._labels["episode"].format(n=number)
        title = f"{prefix} · {name}" if prefix else f"{number}. {name}"
        return self._node(
            "episode", show_id, episode["id"], title=title, media_class=MediaClass.EPISODE,
            can_play=True, can_expand=False, images=episode.get("images"),
        )

    def _artist(self, artist: dict[str, Any], **extra: Any) -> BrowseMedia:
        return self._node(
            "artist", artist["id"], title=artist["name"], media_class=MediaClass.ARTIST,
            images=artist.get("images"), **extra,
        )

    def _album(self, album: dict[str, Any], *, with_artist: bool = True, **extra: Any) -> BrowseMedia:
        artist = (album.get("artist") or {}).get("name")
        title = f"{album['name']} — {artist}" if with_artist and artist else album["name"]
        return self._node(
            "album", album["id"], title=title, media_class=MediaClass.ALBUM,
            can_play=True, images=album.get("images"), **extra,
        )

    def _track(
        self, album: dict[str, Any], track: dict[str, Any], *, numbered: bool = True
    ) -> BrowseMedia:
        number = track.get("number")
        name = _title(track.get("metadata")) or self._labels["track"].format(n=number)
        artist = (track.get("artist") or {}).get("name")
        if numbered:
            title = f"{number}. {name}"
        else:
            title = f"{name} — {artist}" if artist else name
        return self._node(
            "track", album["id"], track["id"], title=title, media_class=MediaClass.TRACK,
            can_play=True, can_expand=False, images=album.get("images"),
        )

    def _book(self, book: dict[str, Any], **extra: Any) -> BrowseMedia:
        author = (book.get("author") or {}).get("name")
        title = f"{book['title']} — {author}" if author else book["title"]
        # Only an audiobook has chapters; an epub is read, not played.
        playable = bool(book.get("chapters"))
        return self._node(
            "book", book["id"], title=title, media_class=MediaClass.ALBUM,
            can_play=playable, can_expand=playable, images=book.get("images"), **extra,
        )

    def _podcast(self, podcast: dict[str, Any], **extra: Any) -> BrowseMedia:
        return self._node(
            "podcast", podcast["id"], title=podcast["title"], media_class=MediaClass.PODCAST,
            can_play=True, images=podcast.get("images"), **extra,
        )

    # --- the tree --------------------------------------------------------

    async def async_browse(self, content_id: str | None) -> BrowseMedia:
        """One level of the tree."""
        kind, args = _split(content_id or "root")
        handler = getattr(self, f"_browse_{kind}", None)
        if handler is None:
            raise BrowseError(f"Unknown media id: {content_id}")
        try:
            return await handler(*args)
        except TypeError as err:
            raise BrowseError(f"Malformed media id: {content_id}") from err

    async def _browse_root(self) -> BrowseMedia:
        libraries = (await self._client.async_query(queries.LIBRARIES)).get("libraries") or []
        children = [
            self._node(
                "library", library["type"], library["id"], title=library["name"],
                media_class=MediaClass.DIRECTORY,
                children_media_class=_LIBRARY_CLASS[library["type"]],
            )
            for library in libraries
            if library.get("type") in _LIBRARY_CLASS
        ]
        return self._node(
            "root", title=self._labels["root"], media_class=MediaClass.DIRECTORY,
            children=children, children_media_class=MediaClass.DIRECTORY,
        )

    async def _browse_library(self, library_type: str, library_id: str) -> BrowseMedia:
        variables = {"libraryId": library_id}
        libraries = (await self._client.async_query(queries.LIBRARIES)).get("libraries") or []
        name = next((l["name"] for l in libraries if l["id"] == library_id), "")
        if library_type == "MOVIE":
            children = [self._movie(m) for m in await self._pages(queries.MOVIES, "movies", variables)]
        elif library_type == "SHOW":
            children = [self._show(s) for s in await self._pages(queries.SHOWS, "shows", variables)]
        elif library_type == "MUSIC":
            children = [
                self._node("artists", library_id, title=self._labels["artists"],
                           media_class=MediaClass.DIRECTORY, children_media_class=MediaClass.ARTIST),
                self._node("albums", library_id, title=self._labels["albums"],
                           media_class=MediaClass.DIRECTORY, children_media_class=MediaClass.ALBUM),
            ]
        elif library_type == "BOOK":
            children = [self._book(b) for b in await self._pages(queries.BOOKS, "books", variables)]
        elif library_type == "PODCAST":
            children = [
                self._podcast(p) for p in await self._pages(queries.PODCASTS, "podcasts", variables)
            ]
        else:
            raise BrowseError(f"Library type {library_type} cannot be browsed")
        return self._node(
            "library", library_type, library_id, title=name, media_class=MediaClass.DIRECTORY,
            children=children, children_media_class=_LIBRARY_CLASS[library_type],
        )

    async def _browse_artists(self, library_id: str) -> BrowseMedia:
        rows = await self._pages(queries.ARTISTS, "persons", {"libraryId": library_id})
        return self._node(
            "artists", library_id, title=self._labels["artists"], media_class=MediaClass.DIRECTORY,
            children=[self._artist(a) for a in rows], children_media_class=MediaClass.ARTIST,
        )

    async def _browse_albums(self, library_id: str) -> BrowseMedia:
        rows = await self._pages(queries.ALBUMS, "albums", {"libraryId": library_id})
        return self._node(
            "albums", library_id, title=self._labels["albums"], media_class=MediaClass.DIRECTORY,
            children=[self._album(a) for a in rows], children_media_class=MediaClass.ALBUM,
        )

    async def _browse_artist(self, artist_id: str) -> BrowseMedia:
        artist = (await self._client.async_query(queries.ARTIST, {"id": artist_id})).get("personById")
        if artist is None:
            raise BrowseError("Artist not found")
        rows = await self._pages(queries.ALBUMS, "albums", {"artistId": artist_id})
        return self._artist(
            artist,
            children=[self._album(a, with_artist=False) for a in rows],
            children_media_class=MediaClass.ALBUM,
        )

    async def _browse_album(self, album_id: str) -> BrowseMedia:
        album = (await self._client.async_query(queries.ALBUM, {"id": album_id})).get("albumById")
        if album is None:
            raise BrowseError("Album not found")
        tracks = sorted(
            album.get("tracks") or [],
            key=lambda t: (t.get("discNumber") or 0, t.get("number") or 0),
        )
        return self._album(
            album,
            children=[self._track(album, t) for t in tracks],
            children_media_class=MediaClass.TRACK,
        )

    async def _browse_show(self, show_id: str) -> BrowseMedia:
        show = (await self._client.async_query(queries.SHOW, {"id": show_id})).get("showById")
        if show is None:
            raise BrowseError("Show not found")
        seasons = sorted(show.get("seasons") or [], key=lambda s: s.get("number") or 0)
        children = [
            self._node(
                "season", show_id, season["id"], title=self._season_title(season["number"]),
                media_class=MediaClass.SEASON, can_play=True, images=show.get("images"),
            )
            for season in seasons
        ]
        return self._show(show, children=children, children_media_class=MediaClass.SEASON)

    async def _season(self, season_id: str) -> dict[str, Any]:
        season = (await self._client.async_query(queries.SEASON, {"id": season_id})).get("seasonById")
        if season is None:
            raise BrowseError("Season not found")
        season["episodes"] = sorted(
            season.get("episodes") or [], key=lambda e: e.get("number") or 0
        )
        return season

    async def _browse_season(self, show_id: str, season_id: str) -> BrowseMedia:
        season = await self._season(season_id)
        show = (season.get("show") or {}).get("name")
        label = self._season_title(season["number"])
        return self._node(
            "season", show_id, season_id, title=f"{show} — {label}" if show else label,
            media_class=MediaClass.SEASON, can_play=True,
            children=[self._episode(show_id, e) for e in season["episodes"]],
            children_media_class=MediaClass.EPISODE,
        )

    async def _browse_book(self, book_id: str) -> BrowseMedia:
        book = (await self._client.async_query(queries.BOOK, {"id": book_id})).get("bookById")
        if book is None:
            raise BrowseError("Book not found")
        chapters = sorted(book.get("chapters") or [], key=lambda c: c.get("number") or 0)
        children = [
            self._node(
                "chapter", book_id, chapter["id"],
                title=_title(chapter.get("metadata"))
                or self._labels["chapter"].format(n=chapter.get("number")),
                media_class=MediaClass.TRACK, can_play=True, can_expand=False,
                images=book.get("images"),
            )
            for chapter in chapters
        ]
        return self._book(book, children=children, children_media_class=MediaClass.TRACK)

    async def _browse_podcast(self, podcast_id: str) -> BrowseMedia:
        podcast = (await self._client.async_query(queries.PODCAST, {"id": podcast_id})).get("podcastById")
        if podcast is None:
            raise BrowseError("Podcast not found")
        rows = await self._pages(queries.PODCAST_EPISODES, "podcastEpisodes", {"podcastId": podcast_id})
        children = [
            self._node(
                "podcast_episode", podcast_id, episode["id"],
                title=_title(episode.get("metadata")) or (episode.get("publishedAt") or "")[:10],
                media_class=MediaClass.PODCAST,
                # An episode streams once the server has fetched its audio.
                can_play=bool(episode.get("downloaded")), can_expand=False,
                images=podcast.get("images"),
            )
            for episode in rows
        ]
        return self._podcast(podcast, children=children, children_media_class=MediaClass.PODCAST)

    # --- search ----------------------------------------------------------

    async def async_search(
        self, term: str, media_classes: list[str] | None = None
    ) -> list[BrowseMedia]:
        """The server's ranked search, as browse nodes."""
        rows = (await self._client.async_query(queries.SEARCH, {"term": term, "size": 50})).get(
            "search"
        ) or []
        nodes: list[BrowseMedia] = []
        for row in rows:
            node = self._search_node(row)
            if node is not None and (not media_classes or node.media_class in media_classes):
                nodes.append(node)
        return nodes

    def _search_node(self, row: dict[str, Any]) -> BrowseMedia | None:
        match row.get("__typename"):
            case "Movie":
                return self._movie(row)
            case "Show":
                return self._show(row)
            case "Episode":
                show = row.get("show")
                if not show:
                    return None
                season = (row.get("season") or {}).get("number")
                code = f"S{season:02d}E{row['number']:02d}" if season is not None else f"E{row['number']:02d}"
                return self._episode(show["id"], row, prefix=f"{show['name']} {code}")
            case "Person":
                return self._artist(row)
            case "Album":
                return self._album(row)
            case "Track":
                album = row.get("album")
                return self._track(album, row, numbered=False) if album else None
            case "Book":
                return self._book(row)
            case "Podcast":
                return self._podcast(row)
        return None

    # --- playback --------------------------------------------------------

    @staticmethod
    def queue_target(content_id: str) -> QueueTarget:
        """Translate a browse id into something a running queue can take.

        A queue takes single items and whole albums; a show, a book or a
        podcast is a source to start from, not something to append.
        """
        kind, args = _split(content_id)
        match kind, args:
            case "movie", [movie]:
                return QueueTarget("MOVIE", movie)
            case "episode", [_, episode]:
                return QueueTarget("EPISODE", episode)
            case "track", [_, track]:
                return QueueTarget("TRACK", track)
            case "chapter", [_, chapter]:
                return QueueTarget("CHAPTER", chapter)
            case "podcast_episode", [_, episode]:
                return QueueTarget("PODCAST_EPISODE", episode)
            case "album", [album]:
                return QueueTarget(album_id=album)
        raise BrowseError(f"Cannot add media id to a queue: {content_id}")

    async def async_resolve(self, content_id: str) -> PlayTarget:
        """Translate a browse id into the PLAY_MEDIA arguments."""
        kind, args = _split(content_id)
        match kind, args:
            case "movie", [movie]:
                return PlayTarget("MOVIE", movie)
            case "show", [show]:
                return PlayTarget("EPISODE", show)
            case "season", [show, season]:
                episodes = (await self._season(season))["episodes"]
                if not episodes:
                    raise BrowseError("The season has no episodes")
                return PlayTarget("EPISODE", show, episodes[0]["id"])
            case "episode", [show, episode]:
                return PlayTarget("EPISODE", show, episode)
            case "album", [album]:
                return PlayTarget("TRACK", album)
            case "track", [album, track]:
                return PlayTarget("TRACK", album, track)
            case "book", [book]:
                return PlayTarget("CHAPTER", book)
            case "chapter", [book, chapter]:
                return PlayTarget("CHAPTER", book, chapter)
            case "podcast", [podcast]:
                return PlayTarget("PODCAST_EPISODE", podcast)
            case "podcast_episode", [podcast, episode]:
                return PlayTarget("PODCAST_EPISODE", podcast, episode)
        raise BrowseError(f"Cannot play media id: {content_id}")
