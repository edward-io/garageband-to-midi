# GarageBand To MIDI

Reverse-engineered extractor for GarageBand `.band` projects on macOS.

## What It Does

- Scans a GarageBand project bundle for candidate song data.
- Prefers the candidate blob that actually contains note-bearing MIDI sections.
- Extracts note, controller, pitch-bend, and channel-pressure events.
- Converts GarageBand's internal `WClock` origin to normal MIDI bar-1-at-zero time.
- Writes one `.mid` file per decoded MIDI-bearing section.

## Current Behavior

- MIDI channels are preserved from the source events.
- If the selected GarageBand data blob contains multiple MIDI-bearing sections, the script writes multiple `.mid` files.
- The current extractor is section-based, not a fully solved GarageBand track/arrangement graph parser.

That means:

- Yes: multiple MIDI channels inside a decoded section are preserved.
- Yes: multiple decoded sections in a project are exported.
- Not yet guaranteed: arbitrary large GarageBand projects with many instrument tracks will always be mapped one-for-one, because the full track/region/trim graph is still only partially reverse-engineered.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
python extract_garageband_midi.py /path/to/project.band --output-dir /path/to/output
```

## Research Notes

The reverse-engineering log lives in [GARAGEBAND_TO_MIDI.md](/Users/edward/projects/garageband-to-midi/GARAGEBAND_TO_MIDI.md).
