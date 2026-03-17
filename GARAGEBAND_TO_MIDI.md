# GarageBand To MIDI

## Goal

Extract a usable `.mid` file from [songs/lulu/drums_garageband.band](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.band).

## Progress Log

1. Confirmed that the GarageBand project is a macOS bundle with a top-level XML `projectData` file and an alternate binary state at [songs/lulu/drums_garageband.band/Alternatives/000/ProjectData](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.band/Alternatives/000/ProjectData).
2. Parsed the top-level [songs/lulu/drums_garageband.band/projectData](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.band/projectData) plist and found the actual song payload embedded as a 114,302-byte `NS.data` blob under `DfLogicModelLogicSong`.
3. Tested the public extractor from [GBExtractorPublic](https://github.com/spiteface/GBExtractorPublic). It decoded the top-level blob successfully but produced no `.mid` files for this project.
4. Compared the public extractor's assumptions against this bundle and found the mismatch:
   `GBExtractorPublic` expects note-bearing section headers with `recType == 2`.
   This macOS project stores the useful section headers in `Alternatives/000/ProjectData` with `recType == 3`.
5. Enumerated the `qeSM` / `qSvE` records inside the alternate project data and found a note-bearing section:
   `section="Bluebird"`, `record_number=100`, `midi_id=24`, `data_length=16128`.
6. Parsed that block with the same event structure used by `GBExtractorPublic` and confirmed:
   `478` note events.
   `51` MIDI controller events.
   Tempo `120.0 BPM`.
   Time signature `4/4`.
7. Added a local extractor at [scripts/extract_garageband_midi.py](/Users/edward/Projects/drum-align/scripts/extract_garageband_midi.py) that:
   Reads both XML `projectData` blobs and raw `Alternatives/*/ProjectData`.
   Accepts section record types `2` and `3`.
   Chooses the candidate source with the most note events.
   Writes `.mid` output for the extracted section(s).
8. Ran the local extractor and verified the written [songs/lulu/drums_garageband.mid](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.mid) by reading it back with `mido`:
   MIDI format `0`.
   Ticks per beat `960`.
   Music track note-on count `478`.
   Music track note-off count `478`.
   Controller change count `51`.
9. Investigated the "quieter" playback:
   The extracted note velocities do not look attenuated: average velocity `90.377`, median `99`, 90th percentile `127`, min `1`, max `127`.
   The only MIDI controller emitted in the note-bearing section is CC `4`; there is no exported CC `7` (channel volume) or CC `11` (expression).
   The GarageBand project bundle also contains non-MIDI channel-strip state such as `Compressor`, `Channel EQ`, `Limiter`, `Reverb`, `Volume`, and `Automatic-Acoustic Drums Mix`.
   Conclusion: the quieter playback is most likely caused by GarageBand mixer/plugin state that is not representable in the exported MIDI, not by obviously incorrect note velocities.
10. Switched the writer to MIDI format `0` so the output is a single-track file. This removes the separate meta/conductor track as a possible importer compatibility issue.
11. Re-opened the timing problem from the file format side because trimming to the first note is only a heuristic and the user explicitly wants the real song placement from the `.band` data.
12. Corrected an analysis mistake while re-dumping records:
   The binary record header is `36` bytes, not `32`.
   The extractor was already using the correct layout through `HEADER_FORMAT`; only the ad-hoc byte dumps were off by four bytes.
13. Matched GarageBand's internal clock semantics with code from the app bundle itself:
   `MACore.WLength.init(fromMIDITicks:)` returns `ticks << 32`.
   `TraceWClockWithSignature(0, 4, 4, 240)` prints `-9 1 1 1 1`.
   `TraceWClockWithSignature(38400 << 32, 4, 4, 240)` prints `1 1 1 1 1`.
14. Repeated the same `TraceWClockWithSignature(38400 << 32, beatsPerBar, 4, 240)` test for `3/4`, `4/4`, `5/4`, and `6/4` and got `1 1 1 1 1` every time.
   Conclusion: GarageBand's internal song-clock zero is a fixed `40` quarter notes before bar `1`, which is `38400` ticks at the project's `960` PPQ.
15. Updated the extractor to subtract that structural GarageBand clock offset instead of trimming from the first note.
   Re-ran the export and verified the regenerated [songs/lulu/drums_garageband.mid](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.mid):
   First note at tick `0`.
   Last note end at tick `176222`.
   `478` note-on events.
   `478` note-off events.
   `51` controller changes.

## Structural Findings

The timing/alignment problem is not in the raw note stream alone. The project has a small object graph around the note blob:

1. The GarageBand track object is [Alternatives/000/ProjectData](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.band/Alternatives/000/ProjectData) record `qeSM recType=3 sub=23 recNo=4`, named `drums_garageband`.
2. That track's companion `qSvE recType=1 sub=23 recNo=4 midiId=49 len=96` contains a child reference to `record_number=100`.
3. `record_number=100` is `qeSM recType=3 sub=23 recNo=100`, named `Bluebird`.
4. The actual note events live in the companion `qSvE recType=1 sub=23 recNo=100 midiId=24 len=16128`.
5. There is also `ivnE recType=8 sub=20 recNo=100 len=479`, which appears to hold instrument/patch state rather than note timing.

Concrete bytes tying the track to the note-bearing section:

- `qSvE recNo=4` includes a property cell with slot `0x60` and child `0x64`, which is `record_number=100`.
- `qeSM recNo=100` contains the section name `Bluebird`, the alias string `*recording`, and the literal `record_number=100` again inside the payload.

The GarageBand binary itself exposes the serializer names that seem relevant to this object:

- `CMSeqData::serializeHeader`: `theLeftCornerOffset`, `theFlagsAndColor`, `sTrackCnt`, `sScoreCnt`, `noteRangeLow`
- `CMSeqData::serializeUntilScore`: `noteRange`, `sflags3`, `numColumns`, `legacysname`, `groupFlags`, `theLength`, `signat`, `theSeqType`, `scoreflags`, `scoreglobal`, `theAlias`, `recordingNr`, `theGInstID`
- `CClip::serialize`: `_folderID`, `_loopCount`, `_loopIndex`, `_volumeOffset`, `_speed`, `_flags`, `_repeat`, `_transpose`, `_fineTune`, `_playFrom`, `_quantization`, `_playFromOffset`, `_loopEndOffset`, `_loopOffset`, `_compress`, `_gateLength`, `_recordingMode`, `_recordingCycleMode`, `_automaticLengthRecordingQuantization`, `_playMode`, `_playQuantizationMode`, `tmpID`, `reversed`, `tmpLength`

These names matter because the actual placement problem is likely stored as one of those clock/length fields, not derived from the MIDI events themselves.

## Clock Finding

The important timing fact turned out to be GarageBand's clock type, not a hidden `Bluebird`-specific note trim.

Using the private `MACore.framework` helpers from the installed GarageBand app:

- `WLength.init(fromMIDITicks: 1)` returns raw value `0x0000000100000000`.
- `WLength.init(fromMIDITicks: 38400)` returns raw value `0x0000960000000000`.
- `TraceWClockWithSignature(0, 4, 4, 240)` returns `-9 1 1 1 1`.
- `TraceWClockWithSignature(38400 << 32, 4, 4, 240)` returns `1 1 1 1 1`.

That means:

- GarageBand song time is not anchored at MIDI tick `0 == bar 1`.
- Its internal `WClock` origin sits `38400` ticks before bar `1`.
- In this `4/4` project, that shows up as the "extra" `10` bars.
- The raw `qSvE` event times are already real song-time values, but they live in GarageBand's clock space, not MIDI's bar-1-at-zero space.

That is why exporting the raw ticks directly creates an apparent 10-bar lead-in, and why rebasing from the first note happened to look correct on this file: the first note is exactly at GarageBand bar `1`.

For this project, the raw `Bluebird` note stream starts at tick `38400`, and `MACore` confirms that this is not arbitrary noise or an extractor bug. It is the app's internal song-clock offset.

## Trim / Clipping Reverse Engineering

The unresolved part is the per-region trim and crop metadata. I have not finished decoding those bytes yet, but the investigation is now tied to concrete classes and field names from GarageBand itself rather than guesses from the MIDI stream.

### Concrete class findings

Loading GarageBand's Objective-C runtime and enumerating classes/methods exposed a region model that matches the serializer strings:

- `DfRegion` instance variables include:
  - `m_StartClock`
  - `m_EndClock`
  - `m_LeftCornerOffset`
  - `m_ActiveTakeFirstRegionStartOffset`
  - `m_ActiveTakeFirstRegionLeftCornerOffset`
  - `m_LoopEndClock`
  - `m_Looped`
  - `m_IsTakeFolder`
  - `m_FolderType`
  - `m_TempMaxEndClock`
- `DfRegion` selectors include:
  - `startClock`
  - `endClock`
  - `leftCornerOffset`
  - `activeTakeFirstRegionClockOffsetInTakeFolder`
  - `activeTakeFirstRegionLeftCornerOffset`
  - `loopEndClock`
  - `hasTakes`
  - `countOfTakes`
  - `takeRegions`
  - `regionOfActiveTake`
  - `seqIDOfActiveTake`
- `DfBasicArrangeModel` selectors include:
  - `regions`
  - `regionForID:`
  - `regionStartOffset`
  - `relativeRegionStartClock:`
  - `relativeRegionEndClock:`
  - `relativeRegionLoopEndClock:`
  - `trimRegionsInFolder:toMaxClock:onlySelected:skipAutoLoopedRegions:`
- `DfDocument` selectors include:
  - `arrangeModel`
  - `songStartClock`
  - `songEndClock`
  - `findRegionWithID:outRegion:`
  - `iterateRegionsOfFolderWithID:withTarget:selector:pUser:pData:`

These names line up well with the serializer strings from the GarageBand binary:

- `CMSeqData::serializeHeader`: `theLeftCornerOffset`, `theFlagsAndColor`, `sTrackCnt`, `sScoreCnt`, `noteRangeLow`
- `CMSeqData::serializeUntilScore`: `noteRange`, `sflags3`, `numColumns`, `legacysname`, `groupFlags`, `theLength`, `signat`, `theSeqType`, `scoreflags`, `scoreglobal`, `theAlias`, `recordingNr`, `theGInstID`
- `CClip::serialize`: `_folderID`, `_loopCount`, `_loopIndex`, `_volumeOffset`, `_speed`, `_flags`, `_repeat`, `_transpose`, `_fineTune`, `_playFrom`, `_quantization`, `_playFromOffset`, `_loopEndOffset`, `_loopOffset`, `_compress`, `_gateLength`, `_recordingMode`, `_recordingCycleMode`, `_automaticLengthRecordingQuantization`, `_playMode`, `_playQuantizationMode`, `tmpID`, `reversed`, `tmpLength`

The likely trim/crop candidates are therefore:

- region clocks: `m_StartClock`, `m_EndClock`, `m_LoopEndClock`
- left-edge placement/trim: `m_LeftCornerOffset`
- clip serialization fields: `_playFrom`, `_playFromOffset`, `_loopEndOffset`, `_loopOffset`, `tmpLength`

### Loader/bootstrap status

I attempted to get GarageBand itself to deserialize the `.band` bundle so the trim fields could be read directly from `DfRegion` objects instead of guessed from raw bytes.

Progress:

- Directly loading `DfDocument` under a plain `NSApplication` crashes because the app expects `isTerminating`.
- Switching to `CLgApplication` removes that crash.
- Under bare `CLgApplication`, `DfDocument initWithContentsOfURL:ofType:error:` returns cleanly but fails to open the file:
  - `doc = 0x0`
  - error = `The file couldn’t be opened.`
  - console spam = `Sequencer engine timed out after 800 milliseconds`
- `CLgApplication` has a `_unilibAppManager` ivar of type `CLgUnilibAppManager`.
- I successfully created a `CLgUnilibAppManager`, attached it to `CLgApplication`, and manually called:
  - `appManager_applicationWillFinishLaunching`
  - `appManager_applicationDidFinishLaunching`
  - `applicationWillFinishLaunching:`
  - `applicationDidFinishLaunching:`

Current failure:

- Full bootstrap past that point crashes with `-[__NSCFDictionary isNewDocumentInProgress]: unrecognized selector`

So the live-object path is not solved yet. There is definitely more launch/document-manager setup involved than simply instantiating `CLgApplication` and `CLgUnilibAppManager`.

More precise bootstrap results:

- `mode=none`:
  - `DfDocument initWithContentsOfURL:ofType:error:` returns `doc=0x0`
  - error = `The file couldn't be opened`
  - repeated log = `Sequencer engine timed out after 800 milliseconds`
- `mode=mgr_only`:
  - attaching a `CLgUnilibAppManager` changes the failure from a clean open error into an unarchiver crash
  - crash = `-[NSKeyValueDependency isNewDocumentInProgress]: unrecognized selector`
- `mode=appmgr_will`:
  - crash = `-[__NSCFString isNewDocumentInProgress]: unrecognized selector`
- `mode=appmgr_did`:
  - crash = `-[__NSCFDictionary isNewDocumentInProgress]: unrecognized selector`
- `mode=notif_did`:
  - crash = `-[__NSCFString isNewDocumentInProgress]: unrecognized selector`
- `mode=all`:
  - crash = `-[__NSCFString isNewDocumentInProgress]: unrecognized selector`

Interpretation:

- the problem is no longer "cannot find/open the `.band` file" once `_unilibAppManager` exists
- the failure moves into object unarchiving
- something in the document-manager graph that should answer `isNewDocumentInProgress` is being decoded as the wrong object type
- that strongly suggests the missing piece is a properly wired doc-manager context, not a misunderstanding of the raw region bytes

Follow-up on that bootstrap thread:

- I had originally instantiated `CLgUnilibAppManager` directly.
- Switching to the real subclass `CLgAppManager` changed the behavior:
  - `mgr_only`, `appmgr_will`, and `notif_will` no longer produced the bogus `isNewDocumentInProgress` unarchiver crash
  - they simply returned `doc=0x0` with `The file couldn't be opened`
- `appmgr_did` and `notif_did` then failed earlier in app startup with:
  - `-[NSDocumentController downloadingContentOrAsking]: unrecognized selector`

That led to another concrete missing piece:

- GarageBand defines `CLgDocumentController`
- `CLgDocumentController` implements `downloadingContentOrAsking`
- if a fresh process instantiates `CLgDocumentController` before anything touches `NSDocumentController`, the shared document controller becomes `CLgDocumentController` instead of plain `NSDocumentController`

With both of those pieces in place:

- pre-create `CLgDocumentController`
- attach `CLgAppManager` to `CLgApplication`
- call `appManager_applicationDidFinishLaunching`

the old selector crashes disappear. The loader then advances further into broader GarageBand startup and begins timing out instead of crashing immediately. I saw:

- `docController=CLgDocumentController shared=CLgDocumentController`
- `mode appmgr_did mgr=CLgAppManager`
- `calling DfDocument init`
- `Quick Help Error: CFBundleHelpBookName missing of invalid type.`
- longer startup activity, including `Dolby Atmos Renderer Plugin` logs when exercising the fuller `all` path

That is materially closer to a real in-process load than the earlier attempts, but it is still not enough to reach usable `DfRegion` objects from the harness.

### Doc-manager findings

Runtime introspection exposed the document-manager classes that the failing unarchiver path seems to expect:

- `CLgUnilibAppManager` ivars:
  - `idleTimer`
  - `modalIdleTimer`
  - `_windowControllers`
  - `_newDocumentInProgress`
  - `_openDocumentInProgress`
  - `_suppressOpenPanel`
- `CLgUnilibAppManager` methods:
  - `isNewDocumentInProgress`
  - `setNewDocumentInProgress:`
  - `isOpenDocumentInProgress`
  - `setOpenDocumentInProgress:`
  - `createUnilibDocManager:`
- `CLgUnilibDocManager` exists and is the superclass of `CLgDocManager`
- `CLgDocManager` methods:
  - `initWithSongDocument:`
  - `docPtr`
  - `documentFileData`
  - `documentSongDataForSave:`
  - `setDocumentFileDataFromURL:usedAutoSave:error:`
- `CLgSongDocumentBase` ivars:
  - `_unilibDocManager : @"CLgUnilibDocManager"`
  - `_layoutManager : @"CLgLayoutManager"`
- `CLgSongDocumentBase` methods:
  - `unilibDocManager`
  - `setUnilibDocManager:`
- `CLgSongDocument` methods:
  - `docManager`
  - `documentLogic`
  - `song`
  - `songID`
  - `initWithContentsOfURL:ofType:withAlternativeIndex:error:`
  - `initWithType:error:`
  - `setDocumentFileDataFromURL:usedAutoSave:error:`

The important structural conclusion is that `CLgSongDocument` does have an explicit `_unilibDocManager` slot, so the trim/crop state is likely reachable through a proper `CLgSongDocument` + `CLgDocManager` initialization path if I can find the right sequence.

Additional document-controller finding:

- `CLgDocumentController` is the GarageBand-specific `NSDocumentController` subclass
- instance methods include:
  - `downloadingContentOrAsking`
  - `makeDocumentWithContentsOfURL:ofType:withAlternativeIndex:error:`
  - `openDocumentAtURL:withAlternativeIndex:`
  - `showBackupSelectionUIForDocumentAtURL:alternativeIndex:error:`
- creating `[[CLgDocumentController alloc] init]` before calling `sharedDocumentController` makes the shared singleton a `CLgDocumentController`

That explains why the earlier `CLgAppManager` bootstrap crashed on `downloadingContentOrAsking`: the process still had the default `NSDocumentController` singleton instead of GarageBand's controller subclass.

### Record-level trim investigation

On the raw-file side, the track and section records now look more like a schema-driven object graph than anonymous blobs.

Relevant records for `record_number=4` / `record_number=100`:

- `qeSM type=3 sub=22 rec=4 len=304`
- `qSvE type=1 sub=22 rec=4 midi=62 len=16`
- `qeSM type=3 sub=23 rec=4 len=312`
- `karT type=5 sub=23 rec=4 len=57` repeated five times
- `qSvE type=1 sub=23 rec=4 midi=49 len=96`
- `qeSM type=3 sub=23 rec=100 len=304`
- `qSvE type=1 sub=23 rec=100 midi=24 len=16128`

The repeated `karT` records for `sub=23 rec=4` look like a field table for the companion `qSvE` record. Their slot numbers are:

- `0x58`
- `0x60`
- `0x68`
- `0x70`
- `0x7c`

The matching `qSvE sub=23 rec=4` payload contains those same slot values, and one of them is already understood:

- slot `0x60` points to child `record_number=100`

So the current working theory is:

- `karT` defines which logical properties exist on this serialized object
- `qSvE` stores the actual slot/value cells
- one or more of the remaining slots on `rec=4` are likely the clip/region placement fields needed to explain trim and crop

I still do not have the names for slots `0x58`, `0x68`, `0x70`, or `0x7c`, but the file now clearly exposes them as discrete fields rather than undifferentiated bytes.

### Current state of the trim problem

What is known:

- The raw note stream lives in GarageBand song-clock space and needs the structural `38400` tick bar-1 offset removed.
- GarageBand has explicit region/clip fields whose names strongly suggest clip trimming and loop offsets.
- `DfRegion` exposes clock and left-corner fields that should describe region placement independent of note contents.

What is still missing:

- A successful loader path that gives a live `DfDocument` / `DfRegion` for this file.
- A definitive byte-level mapping from this project's serialized records to `m_LeftCornerOffset`, `_playFromOffset`, `_loopEndOffset`, or related trim fields.
- Proof of which serialized object carries the crop/trim for `Bluebird`.

Status at the point I stopped:

- I do have a better understanding of the required app scaffolding than before.
- I do not yet have the trim/crop bytes mapped.
- I am not close enough to call the unresolved part solved. The work is preserved, but another pass is still needed to either:
  - finish the GarageBand bootstrap until `DfRegion` objects are readable, or
  - use a controlled GarageBand-generated comparison project to pin the remaining slot/value mappings in the raw records.

That is the next target. The remaining work is to either:

- reach the live `DfRegion` objects through the correct GarageBand bootstrap, or
- map those field names back to bytes in `qeSM` / `qSvE` / related records and verify them against this project directly.

## Dead Ends And Failures So Far

1. Rebasing the extracted notes to the first note tick made the MIDI look cleaner, but it is only a heuristic. It does not answer where GarageBand says the region starts and ends in song time, so it is not acceptable as the final fix.
2. The top-level XML [projectData](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.band/projectData) contains a smaller `DfLogicModelLogicSong` blob, but this project's useful note-bearing section still comes from [Alternatives/000/ProjectData](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.band/Alternatives/000/ProjectData).
3. Searching the `karT` UUID bytes inside the project and the GarageBand app bundle did not produce symbolic field names, so those UUIDs alone were not enough to label the slots.
4. `MACore.framework` exports `TClock`, `TLength`, `WClock`, and `WLength`, but disassembly showed the simple clock/length constructors are identity wrappers. That ruled out one possible hidden conversion layer, but did not yet expose the serialized field order.
5. The first round of manual hex dumps used a `32`-byte record header. The actual on-disk record header is `36` bytes, so those old byte offsets were not trustworthy. The extractor itself was already correct because it used the full `HEADER_FORMAT`.
6. Loading `DfDocument` through a hand-rolled `CLgApplication` setup still does not open this project cleanly. Bare `CLgApplication` returns `The file couldn't be opened`, and fuller bootstrap attempts crash in document-manager plumbing before I can inspect `DfRegion`.

## Working Command

Install the two parser/writer dependencies:

```bash
python3 -m venv /tmp/gb-midi
source /tmp/gb-midi/bin/activate
pip install bitstring MIDIUtil
```

Run the extractor:

```bash
python scripts/extract_garageband_midi.py songs/lulu/drums_garageband.band --output-dir songs/lulu
```

Expected output for this repo:

```text
Selected source: /Users/edward/Projects/drum-align/songs/lulu/drums_garageband.band/Alternatives/000/ProjectData
Wrote /Users/edward/Projects/drum-align/songs/lulu/drums_garageband.mid | section='Bluebird' notes=478 cc=51 raw_first_note_tick=38400 applied_tick_offset=38400 tempo=120.0 time_signature=4/4
```

## Result

The working source of truth for this project is the alternate project data, not the top-level XML wrapper. The extracted MIDI file should be:

[songs/lulu/drums_garageband.mid](/Users/edward/Projects/drum-align/songs/lulu/drums_garageband.mid)

Note: the repo's `.gitignore` ignores `songs/`, so this MIDI file exists on disk locally but will not appear in `git status`.

## Interpretation

The lower apparent loudness is probably not a note-velocity decoding bug. This section carries strong note velocities already, but the GarageBand project also stores track processing and mix state that the MIDI export does not recreate.

The timing issue is now explained structurally. GarageBand stores song events in an internal `WClock` space whose zero point is `38400` ticks before bar `1`. The extractor now translates from that GarageBand clock space into normal MIDI bar-1-at-zero time instead of trimming from the first note.
