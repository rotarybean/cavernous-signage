# cavernous-signage

LAN-controllable web display for the Cave's ~7ft RGB LED sign, driven by an
airgapped Windows XP controller.

A VGA piggyback card taps a 112x48 pixel region of the XP desktop and mirrors
it to the outdoor sign. This project replaces the old SignEnd/UserEnd software
with two small Python 2.7 programs:

- **signweb.py** — LAN HTTP server: users upload images / set durations /
  manage a queue from any browser on the Cave network.
- **signplayer.py** — a borderless, always-on-top 112x48 window pinned over
  the piggyback's capture region, rendering the queue (including animated
  GIFs). Doubles as the placement tool (X/Y entry, arrow nudge, slow-drag,
  test pattern).

Design doc: see issue #1.

Airgapped / LAN-only by design — no cloud, no external dependencies, no
telemetry.