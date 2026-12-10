#!/usr/bin/env python3
"""Regression tests for shield_nowplaying.py.

Plex for Android TV 2026.24.0 plays through AudioTrack but registers no MediaSession.
The only active session on the Shield is then an old paused Spotify session, so the
poller reported Spotify while the Plex app was in front and playing. These tests pin
the fix: a session from an app that is not in front and is not playing is stale; the
app in front decides, and the media server fills in its title.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shield_nowplaying as poller  # noqa: E402

SHIELD = {"room": "Downstairs", "host": "192.0.2.20"}
PLEX_CFG = {"plex": {"url": "http://plex.invalid:32400"}}

# One active session from another app. state=2 is paused, 3 is playing.
DUMPSYS = """MEDIA SESSION SERVICE (dumpsys media_session)

8 sessions listeners.
Global priority session is null
User Records:
Record for full_user=0
  Volume key long-press listener: null
  Media key listener: null
  Sessions Stack - have 1 sessions:
    androidx.media3.session.id. com.example.music/androidx.media3.session.id. (userId=0)
      ownerPid=7245, ownerUid=10092, userId=0
      package=com.example.music
      active=true
      flags=3
      state=PlaybackState {state=%d, position=5572, buffered position=0, speed=0.0, updated=481299461, actions=3125244, custom actions=[], active item id=0, error=null}
      metadata: size=24, description=Example Song, Example Artist, null
"""

PAUSED = DUMPSYS % 2
PLAYING = DUMPSYS % 3


class FakePlex:
    """Stands in for fetch_plex. Records calls and returns one fixed session."""

    def __init__(self, session):
        self.session = session
        self.calls = []

    def __call__(self, sec, shield_ip):
        self.calls.append(shield_ip)
        return self.session


class ForegroundWins(unittest.TestCase):
    def setUp(self):
        self._orig_fetch_plex = poller.fetch_plex

    def tearDown(self):
        poller.fetch_plex = self._orig_fetch_plex

    def info(self, text, foreground, plex_session=None):
        fake = FakePlex(plex_session)
        poller.fetch_plex = fake
        return poller.room_info(PLEX_CFG, SHIELD, text, foreground, {}, quiet=True)

    def test_plex_in_front_without_session_uses_plex_title(self):
        info = self.info(PAUSED, "com.plexapp.android",
                         {"title": "Example Show", "artist": "S3E6 - Denials", "playing": True})
        self.assertEqual(info["title"], "Example Show")
        self.assertEqual(info["artist"], "S3E6 - Denials")
        self.assertEqual(info["app"], "Plex")
        self.assertTrue(info["playing"])
        self.assertTrue(info["enriched"])
        self.assertEqual(info["source"], "plex")

    def test_plex_in_front_without_server_session_drops_stale_title(self):
        info = self.info(PAUSED, "com.plexapp.android", None)
        self.assertEqual(info["title"], "")
        self.assertEqual(info["app"], "Plex")
        self.assertFalse(info["playing"])

    def test_playing_other_app_session_is_not_stale(self):
        info = self.info(PLAYING, "com.plexapp.android")
        self.assertEqual(info["package"], "com.example.music")
        self.assertEqual(info["title"], "Example Song")
        self.assertTrue(info["playing"])

    def test_same_app_session_is_kept(self):
        info = self.info(PAUSED, "com.example.music")
        self.assertEqual(info["title"], "Example Song")
        self.assertFalse(info["playing"])

    def test_unknown_foreground_keeps_session(self):
        info = self.info(PAUSED, None)
        self.assertEqual(info["title"], "Example Song")

    def test_home_screen_drops_paused_session(self):
        info = self.info(PAUSED, "com.google.android.tvlauncher", None)
        self.assertEqual(info["title"], "")
        self.assertEqual(info["app"], "")

    def test_home_screen_keeps_playing_music(self):
        info = self.info(PLAYING, "com.google.android.tvlauncher")
        self.assertEqual(info["title"], "Example Song")
        self.assertTrue(info["playing"])

    def test_youtube_in_front_drops_stale_spotify(self):
        info = self.info(PAUSED, "com.google.android.youtube.tv", None)
        self.assertEqual(info["title"], "")
        self.assertEqual(info["app"], "YouTube")


if __name__ == "__main__":
    unittest.main()
