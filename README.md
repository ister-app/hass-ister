# Ister for Home Assistant

A Home Assistant integration for the [Ister](https://github.com/ister-app) media server. Every
Ister player you are logged in on — phone, TV, desktop app, browser — becomes a `media_player`
entity: you see what it plays, control it, and start something on it from the media browser or an
automation.

The integration talks to the **server**, not to the players. It is one more remote control next
to the ones the players already are for each other, so nothing has to be installed or opened up
on the devices themselves.

## What you get

| | |
|---|---|
| State | `playing` / `paused` with title, artist, album, show, season and episode, position, duration and cover art; `idle` when the app is open but silent; `off` when the device is not connected; `on` while reading a book or playing a game |
| Controls | play, pause, stop, next, previous, seek, repeat, volume |
| Media browser | movies, shows → seasons → episodes, artists → albums → tracks, audiobooks → chapters, podcasts → episodes |
| Search | the server's own ranked search |
| Play media | start anything from the browser on a device, from the UI or an automation, or add it to the queue that is playing |
| Transfer | move what plays on one device to another, at the same position |

Playback state is pushed by the server (a GraphQL subscription), so the entities follow a pause
or a skip as soon as the player reports it. Whether a device is online is polled every 30 seconds.

### Is the device reachable?

Every device also gets two diagnostic entities:

| Entity | Meaning |
|---|---|
| `binary_sensor.<device>_connected` | on while the Ister app on that device is open and connected to the server. Only then does a "play this" or a transfer arrive; the server drops a command for a device that is not listening. |
| `sensor.<device>_last_seen` | when the server last heard from the device (it records this at most once a minute). |

Use the first one as a condition in an automation, so it does not try to start music on a TV
whose app is closed. It is the server's view, refreshed every 30 seconds: a device that just
lost its network still reads as connected until the server times its presence out.

### Volume

Volume needs a server and a player that know the volume command (added to both together with
this integration). On a phone or TV it is the device's media volume, on a desktop or in a
browser the player's own volume slider. Against an older server, or for a device that runs an
older player, the entity simply has no volume control; everything else works the same.

## Requirements

- Home Assistant 2025.6 or newer (developed and tested against 2026.10).
- An Ister server that Home Assistant can reach.
- The server's login provider must allow the **OAuth 2.0 device authorization grant** for the
  `ister` client. In Keycloak: *Clients → ister → Settings → Capability config → OAuth 2.0 Device
  Authorization Grant*.

## Installation

With [HACS](https://hacs.xyz): add `https://github.com/ister-app/hass-ister` as a custom
repository of type *Integration*, install **Ister** and restart Home Assistant.

Without HACS: copy `custom_components/ister` into the `custom_components` folder of your Home
Assistant configuration and restart.

## Setup

1. *Settings → Devices & services → Add integration → Ister*.
2. Enter the server address, the same one you use in the player (for example
   `media.example.com`).
3. Open the link that is shown, log in and approve. The dialog continues by itself.

Your devices appear as soon as they are registered with the server, which a player does the
first time it runs. A device that registers later is added automatically.

### More than one person

A user only sees, and can only command, their own devices. For a household, add the integration
once per account: same server address, a different login. Each account gets its own entry.

## Playing media from an automation

Pick the item in the media browser of a `media_player.play_media` action; that fills in the ids.
Written out by hand, the content id is one of:

| Content id | Plays |
|---|---|
| `movie/<movie id>` | a movie |
| `show/<show id>` | a show, from where the server puts you |
| `season/<show id>/<season id>` | a show, from the first episode of that season |
| `episode/<show id>/<episode id>` | a show, from that episode |
| `album/<album id>` | an album |
| `track/<album id>/<track id>` | an album, from that track |
| `book/<book id>` | an audiobook |
| `chapter/<book id>/<chapter id>` | an audiobook, from that chapter |
| `podcast/<podcast id>` | a podcast |
| `podcast_episode/<podcast id>/<episode id>` | a podcast, from that episode |

```yaml
action: media_player.play_media
target:
  entity_id: media_player.living_room_tv
data:
  media_content_type: album
  media_content_id: album/0b6f6c7e-…
```

### Adding to the queue

With `enqueue: add` or `enqueue: next` the item is added to the queue the device is playing
instead of replacing it — at the end, or right after the current item. A queue takes single
items (a track, an episode, a movie, a chapter, a podcast episode) and whole albums (at the end
only). With nothing playing, the item simply starts.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.living_room_tv
data:
  media_content_type: track
  media_content_id: track/0b6f6c7e-…/5d1c…
  enqueue: next
```

### Moving playback to another device

```yaml
action: ister.transfer_playback
target:
  entity_id: media_player.phone
data:
  target: media_player.living_room_tv
```

The phone hands its queue and exact position to the TV and stops. Both have to be players of
the same account, and the Ister app has to be open on the target.

The device has to be **online**, which means the Ister app is open on it: the server only
delivers a command to a device that is listening, and nothing can wake a closed app.

## Good to know

- The transport controls are only offered while the device plays something. Starting playback
  on an idle device is done with *play media*.
- An epub or comic being read and a game being played show up as `on`, with `activity` and
  `progress` attributes. There is nothing to pause, so no controls.
- A level of the media browser shows at most 1000 items; use search for a very large library.
- The integration asks the login provider for `offline_access` when the provider offers it, so
  the login does not end with the provider's browser session. On Keycloak it then lasts as long
  as *Offline Session Idle* (30 days by default) since the last use — and Home Assistant uses it
  all the time. Without that scope the login follows *SSO Session Idle* / *SSO Session Max*.
- When the login expires (the session ended, or access was revoked) Home Assistant asks you to
  log in again; the entities stay.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pytest
```

The tests run the integration inside a real Home Assistant core against a fake Ister server
(`tests/conftest.py`: well-known file, OIDC device flow, GraphQL over HTTP and websocket,
images). `tests/test_queries.py` validates every GraphQL document against `tests/schema.graphql`,
a copy of the server's schema — refresh that copy when the server's schema changes.

Commit subjects follow [Conventional Commits](https://www.conventionalcommits.org/), like the
other Ister repositories.
