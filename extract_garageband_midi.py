#!/usr/bin/env python3
"""Extract MIDI sections from a GarageBand ``.band`` project.

This parser is based on the record layout reverse-engineered by
GBExtractorPublic: https://github.com/spiteface/GBExtractorPublic

The macOS project used in this repo stores the useful note data in
``Alternatives/*/ProjectData`` and marks section headers with record type 3,
while the original public extractor looked only at the top-level XML
``projectData`` and record type 2. This script handles both layouts and
chooses the candidate source that actually contains note events.
"""

from __future__ import annotations

import argparse
import plistlib
import struct
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from bitstring import ConstBitStream
from midiutil import MIDIFile
from typing import cast


TEMPO_OFFSET_BITS = 0x550
TIME_SIGNATURE_OFFSET_BITS = 0x7D0
MARKERS = ("0x71537645", "0x7165534D")  # qSvE, qeSM
SECTION_RECORD_TYPES = {2, 3, 5} # At this time, I don't know that type 4 exists.
TICKS_PER_QUARTER_NOTE = 960
# MACore's WClock zero sits 40 quarter notes before bar 1, so GarageBand song
# events need a structural 38,400 tick shift to line standard MIDI bar 1 up
# with GarageBand bar 1.
GARAGEBAND_BAR_ONE_OFFSET_TICKS = 40 * TICKS_PER_QUARTER_NOTE
HEADER_FORMAT = (
    "pad:32, uintle:16, uintle:32, uintle:32, uintle:32, "
    "2*pad:32, pad:16, uintle:32, pad:32"
)
VALID_FILENAME_CHARS = frozenset("._- ")

REGION_PREFIX_FORMAT = "pad:64, uintle:32, pad:32, uintle:16"
REGION_NAME_OFFSET = 18
REGION_LENGTH_OFFSET = 60
REGION_START_OFFSET = 224

ARRANGEMENT_REFERENCE_FORMAT = (
    "uintle:32, uintle:32, pad:64, uintle:32, "
    "pad:64, uintle:32, uintle:32"
)
ARRANGEMENT_REFERENCE_SIZE = 80
ARRANGEMENT_TRAILER_SIZE = 16
ARRANGEMENT_REFERENCE_TAG = 0x20
ARRANGEMENT_TRAILER_TAG = 0xF1
ARRANGEMENT_CLOCK_OFFSET = 36 * TICKS_PER_QUARTER_NOTE
UNBOUNDED_REGION_LENGTH = 0x3FFFFFFF

@dataclass(frozen=True)
class RegionLayout:
    length_ticks: int
    start_tick: int


@dataclass(frozen=True)
class ArrangementReference:
    record_number: int
    track_slot: int
    start_tick: int
    expanded_length_ticks: int


@dataclass
class CandidateBlob:
    source_label: str
    blob: bytes


@dataclass
class NoteEvent:
    tick: int
    duration: int
    channel: int
    note: int
    velocity: int


@dataclass
class ControllerEvent:
    tick: int
    channel: int
    controller: int
    value: int


@dataclass
class PitchBendEvent:
    tick: int
    channel: int
    value: int


@dataclass
class ChannelPressureEvent:
    tick: int
    channel: int
    value: int


@dataclass
class ExtractedSection:
    source_label: str
    name: str
    record_number: int
    midi_id: int
    notes: list[NoteEvent]
    controllers: list[ControllerEvent]
    pitch_bends: list[PitchBendEvent]
    channel_pressures: list[ChannelPressureEvent]
    tempo_bpm: float
    numerator: int
    denominator_power: int
    raw_first_note_tick: int | None
    applied_tick_offset: int

    @property
    def event_count(self) -> int:
        return (
            len(self.notes)
            + len(self.controllers)
            + len(self.pitch_bends)
            + len(self.channel_pressures)
        )


def sanitize_filename(value: str) -> str:
    cleaned = "".join(
        ch for ch in value if ch.isalnum() or ch in VALID_FILENAME_CHARS
    ).strip()
    return cleaned or "untitled"


def read_two_part_event(stream: ConstBitStream) -> tuple[int, int, int]:
    stream.read("bytes:3")
    event_time = stream.read("uintle:32")
    stream.read("bytes:3")
    value_a = stream.read("uintle:8")
    value_b = stream.read("uintle:8")
    stream.read("bytes:3")
    return event_time, value_a, value_b


def iter_candidate_blobs(project_dir: Path) -> Iterable[CandidateBlob]:
    top_level = project_dir / "projectData"
    if top_level.exists():
        try:
            with top_level.open("rb") as handle:
                plist = plistlib.load(handle)
            for index, obj in enumerate(plist.get("$objects", [])):
                if not isinstance(obj, dict):
                    continue
                blob = obj.get("NS.data")
                if isinstance(blob, (bytes, bytearray)):
                    yield CandidateBlob(
                        source_label=f"{top_level}::$objects[{index}].NS.data",
                        blob=bytes(blob),
                    )
        except Exception:
            yield CandidateBlob(source_label=str(top_level), blob=top_level.read_bytes())

    alternatives_dir = project_dir / "Alternatives"
    if alternatives_dir.exists():
        for alt_project_data in sorted(alternatives_dir.glob("*/ProjectData")):
            yield CandidateBlob(
                source_label=str(alt_project_data),
                blob=alt_project_data.read_bytes(),
            )


def shift_events_to_garageband_bar_one(
    notes: list[NoteEvent],
    controllers: list[ControllerEvent],
    pitch_bends: list[PitchBendEvent],
    channel_pressures: list[ChannelPressureEvent],
) -> tuple[
    list[NoteEvent],
    list[ControllerEvent],
    list[PitchBendEvent],
    list[ChannelPressureEvent],
    int,
]:
    offset_tick = GARAGEBAND_BAR_ONE_OFFSET_TICKS
    all_ticks = [
        *(note.tick for note in notes),
        *(event.tick for event in controllers),
        *(event.tick for event in pitch_bends),
        *(event.tick for event in channel_pressures),
    ]
    earliest_tick = min(all_ticks) if all_ticks else offset_tick
    if earliest_tick < offset_tick:
        raise ValueError(
            "Encountered GarageBand events before bar 1. "
            f"Earliest tick {earliest_tick}, expected >= {offset_tick}."
        )

    shifted_notes = [
        NoteEvent(
            tick=note.tick - offset_tick,
            duration=note.duration,
            channel=note.channel,
            note=note.note,
            velocity=note.velocity,
        )
        for note in notes
    ]
    shifted_controllers = [
        ControllerEvent(
            tick=controller.tick - offset_tick,
            channel=controller.channel,
            controller=controller.controller,
            value=controller.value,
        )
        for controller in controllers
    ]
    shifted_pitch_bends = [
        PitchBendEvent(
            tick=pitch_bend.tick - offset_tick,
            channel=pitch_bend.channel,
            value=pitch_bend.value,
        )
        for pitch_bend in pitch_bends
    ]
    shifted_channel_pressures = [
        ChannelPressureEvent(
            tick=pressure.tick - offset_tick,
            channel=pressure.channel,
            value=pressure.value,
        )
        for pressure in channel_pressures
    ]

    return (
        shifted_notes,
        shifted_controllers,
        shifted_pitch_bends,
        shifted_channel_pressures,
        offset_tick,
    )


def extract_region_layouts(
    candidate: CandidateBlob,
) -> dict[tuple[int, int], RegionLayout]:
    stream = ConstBitStream(candidate.blob)
    layouts: dict[tuple[int, int], RegionLayout] = {}

    offsets = list(stream.findall(MARKERS[1], bytealigned=True))

    for offset in offsets:
        stream.pos = offset
        record_type, _, record_number, _, data_length = cast(
            list[int], stream.readlist(HEADER_FORMAT)
        )
        if record_type != 5:
            continue

        payload_start = stream.bytepos
        if payload_start + data_length > len(candidate.blob):
            continue

        associated_midi_id, name_length = cast(
            list[int], stream.readlist(REGION_PREFIX_FORMAT)
        )

        field_start = (
            REGION_NAME_OFFSET + name_length + name_length % 2
        )
        if (
            name_length > 2048
            or field_start + REGION_START_OFFSET + 4 > data_length
        ):
            continue

        stream.bytepos = payload_start + field_start + REGION_LENGTH_OFFSET
        length_ticks = cast(int, stream.read("uintle:32"))

        stream.bytepos = payload_start + field_start + REGION_START_OFFSET
        start_tick = cast(int, stream.read("uintle:32"))

        layouts[(record_number, associated_midi_id)] = RegionLayout(
            length_ticks=length_ticks,
            start_tick=start_tick,
        )

    return layouts

def extract_arrangement(
    candidate: CandidateBlob,
    sections: list[ExtractedSection],
) -> list[ArrangementReference]:
    stream = ConstBitStream(candidate.blob)
    sections_by_number = {
        section.record_number: section for section in sections
    }

    if len(sections_by_number) != len(sections):
        raise ValueError("Duplicate MIDI section record numbers")

    matches: list[list[ArrangementReference]] = []
    marker_offsets = list(stream.findall(MARKERS[0], bytealigned=True))

    for offset in marker_offsets:
        stream.pos = offset
        record_type, subtype, record_number, midi_id, data_length = cast(
            list[int], stream.readlist(HEADER_FORMAT)
        )

        if record_type != 1:
            continue

        reference_bytes = data_length - ARRANGEMENT_TRAILER_SIZE
        if (
            reference_bytes <= 0
            or reference_bytes % ARRANGEMENT_REFERENCE_SIZE != 0
        ):
            continue

        payload_start = stream.bytepos
        payload_end = payload_start + data_length

        if payload_end > len(candidate.blob):
            raise ValueError(
                f"Record {record_number}: payload exceeds file boundary"
            )

        reference_count = reference_bytes // ARRANGEMENT_REFERENCE_SIZE
        references: list[ArrangementReference] = []
        unknown_tags: set[int] = set()
        rejection_reason = ""

        for index in range(reference_count):
            stream.bytepos = (
                payload_start + index * ARRANGEMENT_REFERENCE_SIZE
            )

            tag, position, slot, length, target = cast(
                list[int],
                stream.readlist(ARRANGEMENT_REFERENCE_FORMAT),
            )

            if target not in sections_by_number:
                rejection_reason = (
                    f"reference {index}: unknown target Record {target}"
                )
                break

            if position < ARRANGEMENT_CLOCK_OFFSET:
                rejection_reason = (
                    f"reference {index}: invalid position {position}"
                )
                break

            if tag != ARRANGEMENT_REFERENCE_TAG:
                unknown_tags.add(tag)

            references.append(
                ArrangementReference(
                    record_number=target,
                    track_slot=slot,
                    start_tick=position - ARRANGEMENT_CLOCK_OFFSET,
                    expanded_length_ticks=length,
                )
            )

        if rejection_reason:
            if len(references) >= 2:
                raise ValueError(
                    f"Record {record_number} "
                    f"(subtype={subtype}, midi_id={midi_id}): "
                    f"parsed {len(references)}/{reference_count} references; "
                    f"{rejection_reason}"
                )
            continue

        if len(references) != reference_count:
            continue

        if unknown_tags:
            print(
                f"Record {record_number}: unclassified reference tags "
                f"{sorted(hex(tag) for tag in unknown_tags)}"
            )

        matches.append(references)

    if len(matches) > 1:
        raise ValueError(
            f"Multiple arrangement records matched: {len(matches)}"
        )

    if not matches:
        return []

    print(f"Arrangement found: {len(matches[0])} references")
    return matches[0]


def write_arrangement_midi(
    sections: list[ExtractedSection],
    references: list[ArrangementReference],
    layouts: dict[tuple[int, int], RegionLayout],
    output_path: Path,
    drum_slots: set[int],
    programs_by_slot: dict[int, int],
) -> None:
    by_number = {section.record_number: section for section in sections}
    if len(by_number) != len(sections):
        raise ValueError("Duplicate section record numbers")

    slots = list(dict.fromkeys(ref.track_slot for ref in references))
    track_by_slot = {slot: index for index, slot in enumerate(slots)}
    drum_slots = drum_slots.intersection(track_by_slot)
    if len(slots) - len(drum_slots) > 15:
        raise ValueError("Too many melodic tracks for unique MIDI channels")
    melodic_channels = iter(channel for channel in range(16) if channel != 9)
    channel_by_slot = {
        slot: 9 if slot in drum_slots else next(melodic_channels)
        for slot in slots
    }

    midi = MIDIFile(
        numTracks=len(slots),
        file_format=1,
        ticks_per_quarternote=TICKS_PER_QUARTER_NOTE,
        eventtime_is_ticks=True,
        removeDuplicates=False,
        deinterleave=False,
    )
    metadata = sections[0]
    midi.addTempo(0, 0, metadata.tempo_bpm)
    midi.addTimeSignature(
        0, 0, metadata.numerator, metadata.denominator_power,
        clocks_per_tick=24, notes_per_quarter=8,
    )

    for slot, track in track_by_slot.items():
        midi.addTrackName(track, 0, f"Track {slot:X}")
        if slot not in drum_slots:
            midi.addProgramChange(
                track, channel_by_slot[slot], 0, programs_by_slot.get(slot, 0)
            )

    for ref in references:
        section = by_number[ref.record_number]
        layout = layouts[(section.record_number, section.midi_id)]

        if ref.start_tick != layout.start_tick:
            raise ValueError("Region placement mismatch")
        if layout.length_ticks <= 0:
            raise ValueError("Invalid region length")

        expanded = ref.expanded_length_ticks
        if expanded == UNBOUNDED_REGION_LENGTH:
            expanded = layout.length_ticks

        if expanded <= 0:
            raise ValueError(
                f"Invalid region length: record={ref.record_number}, "
                f"expanded={expanded}"
            )

        repeat_count = (
            expanded + layout.length_ticks - 1
        ) // layout.length_ticks

        track = track_by_slot[ref.track_slot]
        channel = channel_by_slot[ref.track_slot]

        for repeat in range(repeat_count):
            repeat_start = repeat * layout.length_ticks
            remaining = min(
                layout.length_ticks,
                expanded - repeat_start,
            )
            tick_offset = ref.start_tick + repeat_start

            for note in section.notes:
                if note.tick >= remaining:
                    continue

                duration = min(note.duration, remaining - note.tick)
                if duration <= 0:
                    continue

                midi.addNote(
                    track,
                    channel,
                    note.note,
                    tick_offset + note.tick,
                    duration,
                    note.velocity,
                )

            for controller in section.controllers:
                if controller.tick >= remaining:
                    continue

                midi.addControllerEvent(
                    track,
                    channel,
                    tick_offset + controller.tick,
                    controller.controller,
                    controller.value,
                )

            for bend in section.pitch_bends:
                if bend.tick >= remaining:
                    continue

                midi.addPitchWheelEvent(
                    track,
                    channel,
                    tick_offset + bend.tick,
                    bend.value,
                )

            for pressure in section.channel_pressures:
                if pressure.tick >= remaining:
                    continue

                midi.addChannelPressure(
                    track,
                    channel,
                    tick_offset + pressure.tick,
                    pressure.value,
                )

    with output_path.open("wb") as handle:
        midi.writeFile(handle)

def extract_sections(candidate: CandidateBlob) -> list[ExtractedSection]:
    stream = ConstBitStream(candidate.blob)
    try:
        stream.pos = TEMPO_OFFSET_BITS
        tempo_bpm = stream.read("uintle:24") / 10000
        stream.pos = TIME_SIGNATURE_OFFSET_BITS
        numerator = stream.read("uintle:8")
        denominator_power = stream.read("uintle:8")
    except Exception:
        return []

    marker_offsets = sorted(
        list(stream.findall(MARKERS[0], bytealigned=True))
        + list(stream.findall(MARKERS[1], bytealigned=True))
    )

    sections_by_key: dict[tuple[int, int], tuple[str, int, int]] = {}

    for offset in marker_offsets:
        stream.pos = offset
        record_type, _record_subtype, record_number, _record_midi_id, _data_length = (
            stream.readlist(HEADER_FORMAT)
        )
        if record_type not in SECTION_RECORD_TYPES:
            continue

        data_start = stream.pos
        stream.read("bytes:3")
        associated_midi_id, section_name_length = stream.readlist(
            "pad:40, uintle:32, pad:32, uintle:16"
        )

        assert isinstance(section_name_length, int)

        if section_name_length > 2048:
            continue

        try:
            stream.bytepos = (data_start // 8) + 18
            section_name = stream.read(f"bytes:{section_name_length}").decode(
                "utf-8", "replace"
            )
        except Exception:
            continue

        assert isinstance(record_number, int)
        assert isinstance(associated_midi_id, int)

        sections_by_key[(record_number, associated_midi_id)] = (
            section_name,
            numerator,
            denominator_power,
        )

    extracted: list[ExtractedSection] = []

    for offset in marker_offsets:
        stream.pos = offset
        record_type, _record_subtype, record_number, record_midi_id, data_length = (
            stream.readlist(HEADER_FORMAT)
        )
        data_start = stream.pos
        if record_type != 1:
            continue

        assert isinstance(record_number, int)
        assert isinstance(record_midi_id, int)
        assert isinstance(data_length, int)

        section_key: tuple[int, int] = (record_number, record_midi_id)
        section_info = sections_by_key.get(section_key)
        if section_info is None:
            continue

        stream.pos = data_start
        section_name, numerator, denominator_power = section_info
        notes: list[NoteEvent] = []
        controllers: list[ControllerEvent] = []
        pitch_bends: list[PitchBendEvent] = []
        channel_pressures: list[ChannelPressureEvent] = []
        last_note_signature: tuple[int, int] | None = None
        consumed_block = False

        while not consumed_block:
            if stream.pos - data_start >= data_length * 8:
                break

            midi_cmd = stream.read("uintle:8")
            channel = midi_cmd & 0x0F

            if 0x90 <= midi_cmd <= 0x9F:
                event_time, velocity, note = cast(
                    list[int],
                    stream.readlist("pad:24, uintle:32, pad:24, uintle:8, uintle:8")
                )
                stream.read("pad:24")
                stream.read("bytes:7")
                note_off_cmd = stream.read("uintle:8")
                if not (0x80 <= note_off_cmd <= 0x8F):
                    break

                _extended_bytes = stream.read("uintle:32")
                duration = stream.read("uintle:32")
                note_signature = (event_time, note)
                if note_signature != last_note_signature:
                    notes.append(
                        NoteEvent(
                            tick=event_time,
                            duration=duration,
                            channel=channel,
                            note=note,
                            velocity=velocity,
                        )
                    )
                last_note_signature = note_signature
            elif (0x00 <= midi_cmd <= 0x0A) or midi_cmd == 0xFF:
                stream.read("bytes:6")
                stream.read("uintle:8")
                stream.read("bytes:8")
            elif 0x20 <= midi_cmd <= 0x2F or midi_cmd == 0x40:
                stream.read("bytes:15")
            elif 0x50 <= midi_cmd <= 0x5F:
                read_two_part_event(stream)
            elif 0x70 <= midi_cmd <= 0x7F:
                stream.read("bytes:31")
            elif 0x80 <= midi_cmd <= 0x8F:
                stream.read("bytes:15")
            elif 0xA0 <= midi_cmd <= 0xAF:
                stream.read("bytes:15")
            elif 0xB0 <= midi_cmd <= 0xBF:
                event_time, value_a, value_b = read_two_part_event(stream)
                controllers.append(
                    ControllerEvent(
                        tick=event_time,
                        channel=channel,
                        controller=value_b,
                        value=value_a,
                    )
                )
            elif 0xC0 <= midi_cmd <= 0xCF:
                stream.read("bytes:15")
            elif 0xD0 <= midi_cmd <= 0xDF:
                event_time, value_a, value_b = read_two_part_event(stream)
                if value_a != value_b:
                    break
                channel_pressures.append(
                    ChannelPressureEvent(
                        tick=event_time,
                        channel=channel,
                        value=value_a,
                    )
                )
            elif 0xE0 <= midi_cmd <= 0xEF:
                event_time, value_a, value_b = read_two_part_event(stream)
                pitch_value = ((value_a & 0x7F) << 7) + (value_b & 0x7F) - 8192
                pitch_bends.append(
                    PitchBendEvent(
                        tick=event_time,
                        channel=channel,
                        value=pitch_value,
                    )
                )
            elif midi_cmd == 0xF1:
                consumed_block = True
            elif (0x30 <= midi_cmd <= 0x3F) or midi_cmd in {0x11, 0x12, 0x60}:
                break
            else:
                break

        if notes or controllers or pitch_bends or channel_pressures:
            raw_first_note_tick = min((note.tick for note in notes), default=None)
            (
                notes,
                controllers,
                pitch_bends,
                channel_pressures,
                applied_tick_offset,
            ) = shift_events_to_garageband_bar_one(
                notes, controllers, pitch_bends, channel_pressures
            )
            extracted.append(
                ExtractedSection(
                    source_label=candidate.source_label,
                    name=section_name,
                    record_number=record_number,
                    midi_id=record_midi_id,
                    notes=notes,
                    controllers=controllers,
                    pitch_bends=pitch_bends,
                    channel_pressures=channel_pressures,
                    tempo_bpm=tempo_bpm,
                    numerator=numerator,
                    denominator_power=denominator_power,
                    raw_first_note_tick=raw_first_note_tick,
                    applied_tick_offset=applied_tick_offset,
                )
            )

    return extracted

GM_PROGRAM_HINTS = (
    ("fm piano", 5),
    ("electric piano", 2),
    ("rhodes", 4),
    ("piano", 0),
    ("organ", 19),
    ("guitar", 24),
    ("bass", 38),
    ("violin", 40),
    ("strings", 48),
    ("choir", 52),
    ("trumpet", 56),
    ("brass", 61),
    ("sax", 65),
    ("flute", 73),
    ("bell", 10),
    ("pad", 89),
    ("dream", 90),
    ("light", 89),
    ("saw", 81),
    ("lead", 80),
)
GM_ENGINE_DEFAULTS = {"Alchemy": 90, "Retro Synth": 81, "ES2": 80}


def infer_gm_program(preset: str, category: str, engine: str) -> int:
    description = f"{category} {preset}".casefold()
    for keyword, program in GM_PROGRAM_HINTS:
        if keyword in description:
            return program
    return GM_ENGINE_DEFAULTS.get(engine, 0)


def detect_track_instruments(
    candidate: CandidateBlob,
) -> tuple[set[int], dict[int, int]]:
    blob = candidate.blob

    RECORD_HEADER_SIZE = 36
    INSTRUMENT_CATEGORY_RECORD_SIZE = 192
    INSTRUMENT_PRESET_OFFSET = 16
    INSTRUMENT_CATEGORY_OFFSET = 80
    INSTRUMENT_ENGINE_OFFSET = 120
    INSTRUMENT_ENGINE_LIMIT = 160
    TRACK_NAME_LENGTH_OFFSET = 158
    TRACK_NAME_OFFSET = 160
    TRACK_INSTRUMENT_GROUP_BIAS = 1

    def records(marker: bytes) -> Iterable[tuple[int, int, int, int, int, int]]:
        offset = 0

        while True:
            found = blob.find(marker, offset)
            if found < 0:
                return

            offset = found + len(marker)
            if found + RECORD_HEADER_SIZE > len(blob):
                return

            record_type, subtype, record_number, midi_id = struct.unpack_from(
                "<HIII", blob, found + 4
            )
            data_length = struct.unpack_from("<I", blob, found + 28)[0]
            payload_start = found + RECORD_HEADER_SIZE

            if payload_start + data_length > len(blob):
                continue

            yield (
                found,
                record_type,
                subtype,
                record_number,
                midi_id,
                payload_start,
            )

    presets: dict[int, tuple[str, str]] = {}
    engines: dict[int, str] = {}

    for offset, record_type, subtype, _, group_id, payload_start in records(b"UCuA"):
        if (record_type, subtype) != (3, 14):
            continue

        data_length = struct.unpack_from("<I", blob, offset + 28)[0]
        if data_length == INSTRUMENT_CATEGORY_RECORD_SIZE:
            preset = blob[
                payload_start + INSTRUMENT_PRESET_OFFSET:
                payload_start + INSTRUMENT_CATEGORY_OFFSET
            ].split(b"\0", 1)[0].decode("utf-8", "replace")
            category = blob[
                payload_start + INSTRUMENT_CATEGORY_OFFSET:payload_start + data_length
            ].split(b"\0", 1)[0].decode("utf-8", "replace")
            presets[group_id] = (preset, category)
        elif data_length >= INSTRUMENT_ENGINE_LIMIT:
            engine = blob[
                payload_start + INSTRUMENT_ENGINE_OFFSET:
                payload_start + INSTRUMENT_ENGINE_LIMIT
            ].split(b"\0", 1)[0].decode("utf-8", "replace")
            if engine in GM_ENGINE_DEFAULTS or engine == "Drum Kit":
                engines[group_id] = engine

    drum_slots: set[int] = set()
    programs_by_slot: dict[int, int] = {}

    for offset, record_type, subtype, track_slot, _, payload_start in records(b"ivnE"):
        if (record_type, subtype) != (11, 20):
            continue

        data_length = struct.unpack_from("<I", blob, offset + 28)[0]
        if data_length < TRACK_NAME_OFFSET:
            continue

        name_length = struct.unpack_from(
            "<H", blob, payload_start + TRACK_NAME_LENGTH_OFFSET
        )[0]

        instrument_ref_offset = (
            payload_start + TRACK_NAME_OFFSET
            + name_length + name_length % 2
        )
        if instrument_ref_offset + 2 > payload_start + data_length:
            continue

        instrument_ref = struct.unpack_from(
            "<H", blob, instrument_ref_offset
        )[0]
        group_id = instrument_ref - TRACK_INSTRUMENT_GROUP_BIAS
        if group_id not in presets:
            continue

        preset, category = presets[group_id]
        if category == "Drum Kit":
            drum_slots.add(track_slot)
        else:
            programs_by_slot[track_slot] = infer_gm_program(
                preset, category, engines.get(group_id, "")
            )

    return drum_slots, programs_by_slot


def write_midi(section: ExtractedSection, output_path: Path) -> None:
    midi = MIDIFile(
        numTracks=1,
        file_format=0,
        ticks_per_quarternote=TICKS_PER_QUARTER_NOTE,
        eventtime_is_ticks=True,
    )
    midi.addTrackName(0, 0, section.name or output_path.stem)
    midi.addTimeSignature(
        0,
        0,
        section.numerator,
        section.denominator_power,
        clocks_per_tick=24,
        notes_per_quarter=8,
    )
    midi.addTempo(0, 0, section.tempo_bpm)

    for note in section.notes:
        midi.addNote(
            0,
            note.channel,
            note.note,
            note.tick,
            note.duration,
            note.velocity,
        )

    for controller in section.controllers:
        midi.addControllerEvent(
            0,
            controller.channel,
            controller.tick,
            controller.controller,
            controller.value,
        )

    for pitch_bend in section.pitch_bends:
        midi.addPitchWheelEvent(
            0, pitch_bend.channel, pitch_bend.tick, pitch_bend.value
        )

    for pressure in section.channel_pressures:
        midi.addChannelPressure(0, pressure.channel, pressure.tick, pressure.value)

    with output_path.open("wb") as handle:
        midi.writeFile(handle)


def choose_output_path(
    project_dir: Path, output_dir: Path, sections: list[ExtractedSection], section: ExtractedSection
) -> Path:
    base_name = sanitize_filename(project_dir.stem)
    if len(sections) == 1:
        filename = f"{base_name}.mid"
    else:
        filename = (
            f"{base_name}--{sanitize_filename(section.name)}"
            f"-{section.record_number}_{section.midi_id}.mid"
        )
    return output_dir / filename


def summarise_sections(sections: list[ExtractedSection]) -> str:
    names = Counter(section.name or "<unnamed>" for section in sections)
    parts = [f"{len(sections)} section(s)"]
    if names:
        parts.append(", ".join(f"{name} x{count}" for name, count in sorted(names.items())))
    return " | ".join(parts)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract MIDI from a GarageBand .band project."
    )
    parser.add_argument("project_dir", type=Path, help="Path to the .band project")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory for extracted MIDI files (default: project parent directory)",
    )
    parser.add_argument(
        "-full",
        action="store_true",
        help="Export the full song arrangement instead of individual sections",
    )
    return parser.parse_args()


def get_candidate_results(project_dir):
    if not project_dir.is_dir():
        raise SystemExit(f"Project directory not found: {project_dir}")
    
    candidates = list(iter_candidate_blobs(project_dir))
    if not candidates:
        raise SystemExit(f"No candidate project data found in {project_dir}")

    candidate_results = [
        (candidate, extract_sections(candidate)) for candidate in candidates
    ]
    candidate_results.sort(
        key=lambda item: (
            sum(len(section.notes) for section in item[1]),
            sum(section.event_count for section in item[1]),
        ),
        reverse=True,
    )
    return candidate_results

def get_best_data(candidate_results):
    best_candidate, best_sections = candidate_results[0]
    if not best_sections:
        lines = ["No MIDI-bearing sections were found."]
        for candidate, sections in candidate_results:
            lines.append(f"- {candidate.source_label}: {summarise_sections(sections)}")
        raise SystemExit("\n".join(lines))

    return best_candidate, best_sections
    

def main() -> int:
    args = parse_args()
    project_dir = args.project_dir.resolve()
    output_dir = (args.output_dir or project_dir.parent).resolve()

    candidate_results = get_candidate_results(project_dir)
    best_candidate, best_sections = get_best_data(candidate_results)

    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Selected source: {best_candidate.source_label}")

    layouts = extract_region_layouts(best_candidate)
    references = extract_arrangement(best_candidate, best_sections)

    if args.full and references:
        output_path = output_dir / f"{sanitize_filename(project_dir.stem)}.mid"
        drum_slots, programs_by_slot = detect_track_instruments(best_candidate)
        print(f"Detected drum slots: {sorted(hex(slot) for slot in drum_slots)}")
        active_slots = {ref.track_slot for ref in references}
        print(
            f"GM programs: {sorted((hex(slot), programs_by_slot.get(slot, 0)) for slot in active_slots - drum_slots)}"
        )

        write_arrangement_midi(
            best_sections, references, layouts, output_path,
            drum_slots, programs_by_slot,
        )
        print(f"Wrote {output_path} | tracks={len(set(ref.track_slot for ref in references))}")
        return 0

    for section in best_sections:
        output_path = choose_output_path(
            project_dir, output_dir, best_sections, section
        )
        write_midi(section, output_path)
        print(
            f"Wrote {output_path} | "
            f"section={section.name!r} notes={len(section.notes)} "
            f"cc={len(section.controllers)} "
            f"raw_first_note_tick={section.raw_first_note_tick} "
            f"applied_tick_offset={section.applied_tick_offset} "
            f"tempo={section.tempo_bpm} "
            f"time_signature={section.numerator}/{2 ** section.denominator_power}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
