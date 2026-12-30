# cavernous-signage

LAN-controllable web display for the Cave's ~7ft RGB LED sign, driven by an
airgapped Windows XP controller.

A VGA piggyback card taps a **112x48 pixel region at desktop (128, 80)** of
the XP box and mirrors it to the outdoor sign. (Origin confirmed from the
old SignEnd config: `Signsize.ini` -> `SignLeft=128, SignTop=80,
SignWidth=112, SignHeight=48`.) This project replaces the old
SignEnd/UserEnd software with two small Python 2.7 programs:

- **signweb.py** — LAN HTTP server: users upload images / set durations /
  manage a queue from any browser on the Cave network.
- **signplayer.py** — a borderless, always-on-top 112x48 window pinned over
  the piggyback's capture region (defaults to 128,80), rendering the queue
  including animated GIFs. Doubles as the placement tool (X/Y entry, arrow
  nudge, slow-drag, test pattern).

Design doc: see issue #1. Deployment: see DEPLOY-XP.txt.

Airgapped / LAN-only by design — no cloud, no external dependencies, no
telemetry.

## XP box notes

- Sign software lived in `C:\VGASIGN` (shared as `VGASIGN` on the network).
- Old config files (`signend.ini`, `userend.ini`, `SignInfo.ini`,
  `Signsize.ini`) are preserved there for reference.
- Sign controller speaks serial (COM3/COM4, 115200) per `signend.ini`;
  the piggyback VGA tap is independent of that.