"""GraphQL documents.

Every entity is selected with its ``id`` and only fields the schema has had
for a long time: this is a second client of the server next to the players,
and it should keep working across server versions.
"""

from __future__ import annotations

_IMAGES = "images { id type selected directory { servingNode { url } } }"
_METADATA = "metadata { id language title }"

ME = "query { me { id name } }"

MY_DEVICES = "query { myDevices { deviceId name platform online lastSeenAt } }"

# Volume came to the server later than the rest; selecting a field an older
# server does not have would fail the whole subscription, so it is asked first.
SESSION_FIELDS = '{ __type(name: "PlaybackSession") { fields { name } } }'

_NOW_PLAYING = """
subscription {
  nowPlaying {
    playQueueId playQueueItemId userId mediaType mediaId title
    durationInMilliseconds artworkImageId progressInMilliseconds playState
    updatedAt controllable deviceId repeatMode activityKind progressLabel%s
  }
}
"""
NOW_PLAYING = _NOW_PLAYING % ""
NOW_PLAYING_WITH_VOLUME = _NOW_PLAYING % " volume"

SET_VOLUME = """
mutation($playQueueId: ID!, $volume: Int) {
  sendPlaybackCommand(playQueueId: $playQueueId, command: SET_VOLUME, volume: $volume)
}
"""

ADD_QUEUE_ITEM = """
mutation($playQueueId: ID!, $mediaType: MediaType!, $mediaId: ID!, $afterPlayQueueItemId: ID) {
  addPlayQueueItem(playQueueId: $playQueueId, mediaType: $mediaType, mediaId: $mediaId,
    afterPlayQueueItemId: $afterPlayQueueItemId) { id }
}
"""

ADD_QUEUE_ALBUM = """
mutation($playQueueId: ID!, $albumId: ID!) {
  addPlayQueueAlbum(playQueueId: $playQueueId, albumId: $albumId) { id }
}
"""

SEND_PLAYBACK_COMMAND = """
mutation($playQueueId: ID!, $command: PlaybackCommandType!, $positionInMilliseconds: Int, $repeatMode: RepeatMode) {
  sendPlaybackCommand(playQueueId: $playQueueId, command: $command,
    positionInMilliseconds: $positionInMilliseconds, repeatMode: $repeatMode)
}
"""

SEND_DEVICE_COMMAND = """
mutation($deviceId: ID!, $command: DeviceCommandType!, $mediaType: MediaType, $mediaId: ID,
    $startId: ID, $playQueueId: ID, $targetDeviceId: ID) {
  sendDeviceCommand(deviceId: $deviceId, command: $command, mediaType: $mediaType,
    mediaId: $mediaId, startId: $startId, playQueueId: $playQueueId,
    targetDeviceId: $targetDeviceId)
}
"""

# --- what is playing -------------------------------------------------------

TRACK_DETAILS = """
query($id: ID) {
  trackById(id: $id) { id number artist { id name } album { id name artist { id name } } }
}
"""

EPISODE_DETAILS = """
query($id: ID) {
  episodeById(id: $id) { id number show { id name } season { id number } }
}
"""

CHAPTER_DETAILS = """
query($id: ID) {
  chapterById(id: $id) { id number book { id title author { id name } } }
}
"""

PODCAST_EPISODE_DETAILS = """
query($id: ID) {
  podcastEpisodeById(id: $id) { id podcast { id title author } }
}
"""

# --- browsing --------------------------------------------------------------

LIBRARIES = "query { libraries { id name type } }"

MOVIES = f"""
query($libraryId: ID, $page: Int, $size: Int) {{
  movies(libraryId: $libraryId, page: $page, size: $size, sorting: NAME, sortingOrder: ASCENDING) {{
    totalPages content {{ id name releaseYear {_IMAGES} }}
  }}
}}
"""

SHOWS = f"""
query($libraryId: ID, $page: Int, $size: Int) {{
  shows(libraryId: $libraryId, page: $page, size: $size, sorting: NAME, sortingOrder: ASCENDING) {{
    totalPages content {{ id name releaseYear {_IMAGES} }}
  }}
}}
"""

SHOW = f"""
query($id: ID) {{
  showById(id: $id) {{ id name {_IMAGES} seasons {{ id number }} }}
}}
"""

SEASON = f"""
query($id: ID) {{
  seasonById(id: $id) {{
    id number show {{ id name }}
    episodes {{ id number {_METADATA} {_IMAGES} }}
  }}
}}
"""

ARTISTS = f"""
query($libraryId: ID, $page: Int, $size: Int) {{
  persons(libraryId: $libraryId, page: $page, size: $size, sorting: NAME, sortingOrder: ASCENDING) {{
    totalPages content {{ id name {_IMAGES} }}
  }}
}}
"""

ALBUMS = f"""
query($libraryId: ID, $artistId: ID, $page: Int, $size: Int) {{
  albums(libraryId: $libraryId, artistId: $artistId, page: $page, size: $size, sorting: NAME, sortingOrder: ASCENDING) {{
    totalPages content {{ id name releaseYear artist {{ id name }} {_IMAGES} }}
  }}
}}
"""

ARTIST = f"query($id: ID) {{ personById(id: $id) {{ id name {_IMAGES} }} }}"

ALBUM = f"""
query($id: ID) {{
  albumById(id: $id) {{
    id name artist {{ id name }} {_IMAGES}
    tracks {{ id number discNumber artist {{ id name }} {_METADATA} }}
  }}
}}
"""

BOOKS = f"""
query($libraryId: ID, $page: Int, $size: Int) {{
  books(libraryId: $libraryId, page: $page, size: $size, sorting: NAME, sortingOrder: ASCENDING) {{
    totalPages content {{ id title author {{ id name }} chapters {{ id }} {_IMAGES} }}
  }}
}}
"""

BOOK = f"""
query($id: ID) {{
  bookById(id: $id) {{
    id title author {{ id name }} {_IMAGES}
    chapters {{ id number {_METADATA} }}
  }}
}}
"""

PODCASTS = f"""
query($libraryId: ID, $page: Int, $size: Int) {{
  podcasts(libraryId: $libraryId, page: $page, size: $size, sorting: NAME, sortingOrder: ASCENDING) {{
    totalPages content {{ id title author {_IMAGES} }}
  }}
}}
"""

PODCAST = f"query($id: ID) {{ podcastById(id: $id) {{ id title {_IMAGES} }} }}"

PODCAST_EPISODES = f"""
query($podcastId: ID!, $page: Int, $size: Int) {{
  podcastEpisodes(podcastId: $podcastId, page: $page, size: $size) {{
    totalPages content {{ id downloaded publishedAt {_METADATA} }}
  }}
}}
"""

SEARCH = f"""
query($term: String!, $size: Int) {{
  search(term: $term, size: $size) {{
    __typename
    ... on Movie {{ id name releaseYear {_IMAGES} }}
    ... on Show {{ id name releaseYear {_IMAGES} }}
    ... on Episode {{ id number show {{ id name }} season {{ id number }} {_METADATA} {_IMAGES} }}
    ... on Person {{ id name {_IMAGES} }}
    ... on Album {{ id name artist {{ id name }} {_IMAGES} }}
    ... on Track {{ id number artist {{ id name }} album {{ id name {_IMAGES} }} {_METADATA} }}
    ... on Book {{ id title author {{ id name }} chapters {{ id }} {_IMAGES} }}
    ... on Podcast {{ id title {_IMAGES} }}
  }}
}}
"""
