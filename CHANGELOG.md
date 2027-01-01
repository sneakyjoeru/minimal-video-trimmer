# Changelog

All notable changes to **Minimal Video Trimmer**. Newest first.

## v1.0.87 — 2027-01-02

### Changed
- **Saved sound peaks survive a restart**: the peaks were kept in a temp
  folder removed at exit, so every launch analysed the whole recording again
  (119 s for a 57 GB file). They now live in the per-user cache
  (Windows `%LOCALAPPDATA%`, macOS `~/Library/Caches`, Linux `~/.cache`), capped
  at 256 MB with the oldest removed first. Measured on the 57 GB recording:
  119 s on the first open, **0.02 s** on every open after it and in a fresh
  process.
- The saved format (v4) also keeps each track's peaks and the mixed envelope,
  so a cached open no longer recomputes them in Python (2.2 s -> 0.03 s).
- First-time analysis stays disk-bound: a pass over the 57 GB file alone takes
  116 s, the complete extraction 120 s.

## v1.0.86 — 2027-01-02

Measured on a 57 GB / 3.5 h recording, 3440x1440 at 60 fps with six tracks, in
a full-size window.

### Fixed
- **Parts of the sound were repeated during playback**: when the picture was
  late, the sound was rewound to it (2-3 times in 20 s, by up to 2.9 s). The
  sound is never moved back any more; the picture follows it and skips frames
  when it is late. Sound and picture are about 10 ms apart, before 330-400 ms.
- **The picture started 3-6 s after Play**, now 1-2 s, and the sound starts
  together with it. The preview and single frames no longer open the GPU
  decoder first, which took longer than it saved.
- **The timeline redrew itself without pause**, which slowed the preview down
  (since v1.0.79).
- The crash fix of v1.0.82 raised another error in the log on every re-sync.

### Changed
- The preview is limited to the pixel count of 1920x1080. When the computer
  cannot hold the frame rate for two seconds, it continues with a smaller
  picture instead of falling behind.
- The waveform loads more slowly while something is playing.

## v1.0.85 — 2027-01-01

### Fixed
- **Opening a long recording froze the window**: the duration check read every
  packet of the file on the UI thread. It now reads only the last 20 seconds
  (measured on a 57 GB / 3.5 h recording: 120.6 s -> 0.6 s).
- **The waveform took almost three disk passes' worth of time**: every refresh
  rebuilt all peaks from the start. Refreshes are incremental now (same
  recording, six tracks: 327 s -> 121 s, identical peaks).
- **The Windows builds of v1.0.83 and v1.0.84 reported themselves as v1.0.81**,
  kept offering an update, and lacked the v1.0.82 audio re-sync crash fix: they
  were built from a partly outdated source copy. The Linux file of v1.0.84 was
  the v1.0.83 build. This release replaces both.

## v1.0.84 — 2027-01-01

### Fixed
- **Opening a huge recording took forever**: two full-file passes ran at once —
  the waveform decode and the keyframe scan — saturating one disk. The keyframe
  scan now chains after the waveform finishes, and the title bar shows a moving
  `analysing audio… m:ss` clock so a multi-minute decode reads as progress, not
  a hang (owner: a 57 GB / 3.5 h recording).

## v1.0.83 — 2026-12-28

### Fixed
- **Timeline navigation on big recordings**: every click/drag ran a full ffmpeg
  seek-to-keyframe spawn on the GUI thread (293–545 ms per still on a
  3440×1440@60 file). Scrubs now serve from the window cache first; one-frame
  decodes use the platform GPU decoder when the probe says it helps.

## v1.0.82 — 2026-12-28

### Fixed
- **Crash on audio drift re-sync during playback**: `AudioTrack.sync()` compared
  `self._player.playbackState()` against the bare class name `QMediaPlayer`,
  which is only imported inside the lazy `_qt()` helper — every re-sync after
  a >800 ms drift raised `NameError: name 'QMediaPlayer' is not defined` and
  killed the playback frame pump (`_on_engine_playhead` -> `_present_engine_frame`
  -> `sync`). Observed repeatedly on the installed Windows build 2026-12-20
  21:51-21:52 (`video-trimmer-error.log`). The comparison now goes through the
  player instance (`self._player.PlayingState`).

## v1.0.81 — 2026-12-12

### Fixed
- **Dock replacements (SideBar) never showed the running app**: the macOS
  bundle was a *onefile* app, so LaunchServices held two entries for the same
  bundle id — the bootloader (`type=BackgroundOnly`) and the extracted child
  whose executable lives under `/var/folders` with no bundle. A Dock
  replacement keying on the bundle id or the executable's bundle found the
  background entry and skipped the app. The macOS build is now a **onedir**
  app bundle: one process, executable inside the bundle, a textbook regular
  foreground app. Startup also stops unpacking the payload on every launch.

## v1.0.80 — 2026-12-12

### Fixed
- **macOS called the app "damaged and can't be opened"**: the bundle's
  Info.plist is rewritten after PyInstaller embeds its ad-hoc signature
  (display name, real version), which invalidates the seal
  (`codesign --verify --deep --strict` → "invalid Info.plist"). The build
  now re-signs the whole bundle ad-hoc after the plist postproc, and the
  macOS self-update re-signs after swapping Contents. First launch from a
  browser download still needs right-click → Open once (no notarisation).

## v1.0.79 — 2026-12-12

### Fixed
- **Fullscreen playback repaint cost**: the timeline's lanes, waveform and
  labels are now rendered into a cached layer that only rebuilds on resize,
  zoom, new audio or region/marker edits; playback repaints blit it and draw
  just the playhead, badge and edge fade. The per-column Python loop used to
  run 60 times a second on the GUI thread.
- **The update button could offer the running version**: clicking it now
  re-checks and, when the "new" release equals the running one, says so and
  skips the swap instead of looping. The tooltip names the running version.

### Added
- `--version` prints the build number without opening a window; the
  self-update scripts log it after the swap, so a stale copy is provable from
  `%TEMP%\mvt-update.log` (Windows) or `~/mvt-update.log` (macOS/Linux).

## v1.0.78 — 2026-12-12

### Fixed
- **Playback in a smaller window showed grey streak bands**: a resize while
  stopped left the engine holding the new height with the old width, so the
  next play spawned a pipe ffmpeg filled at one width and the reader sliced
  at another. Width now follows height in `retarget_height` AND in `_spawn`
  (the single chokepoint for every pipe), and the pipe scales to an explicit
  `W:H` so any rounding difference shows up as drift, not sheared rows.
- **Catch-up pacing dropped a frame and duplicated another**: the extra
  frames presented after a GUI stall reused the main frame variable, so the
  main frame was never emitted and the last extra was emitted twice.
- **The target-size maths used the whole source duration**: on a trimmed
  clip the derived bitrate was sized for the full file and the output came
  out around half the target (owner: "Target size failed. Video is 40mb").
  The dialog now derives from the kept clip length.

### Added
- **GPU decode for playback**: `d3d11va` on Windows, `videotoolbox` on macOS,
  probed once per run with a plain-software fallback — 1440p60 HEVC no longer
  decodes on the CPU during playback.
- The preview scales each frame ONCE (per frame, per size) instead of once
  per paint; the stripe backdrop stays cached.
- **Edge fade when zoomed in**: the waveform melts into the backdrop over
  20 px at the view edges, except at the video's own start/end.

## v1.0.77 — 2026-12-12

### Changed
- **Playback resolution follows the window**: the preview pipe decodes at the
  preview widget's height (480–1080, capped at the source height) instead of
  a fixed 480p, and resizes live (250 ms debounce) when the window is
  maximised or restored — a maximised 1440p window no longer upscales 480p
  twice and crawls with individually visible frames (owner 2026-12-12).
- The stripe backdrop behind the preview is cached per widget size instead of
  being repainted line by line on every frame.

## v1.0.76 — 2026-12-12

### Added
- **The version rides in the window title** (`Minimal Video Trimmer v1.0.76`),
  so "which build am I running" is answerable at a glance.

### Fixed
- **The Windows self-update leaves a log** (`%TEMP%\mvt-update.log`) and swaps
  with robocopy instead of xcopy: UNC destinations, long paths and locked
  files no longer fail silently — an update that "did nothing" now says why.

## v1.0.75 — 2026-12-12

### Fixed
- **The waveform freeze**: `abs(-32768)` is 32768, which overflows the int16
  peak array, so one full-scale negative sample killed the decode worker and
  the timeline froze at whatever had streamed so far — the "flat tail" on a
  real 4-track OBS replay. Magnitudes are now clamped to 32767 everywhere
  (stream snapshots, sidecar read/write, single-process fallback).
- **The macOS self-update**: the package is a zip, which BSD tar cannot read;
  the swap now uses `ditto`, logs to `~/mvt-update.log`, and restarts through
  LaunchServices (`open`), so the Dock and SideBar see the running app.
- **The renderer default on macOS**: an auto-saved "CPU (libx264)" from the
  pre-1.0.73 placeholder refill pinned the CPU forever; the GPU-first default
  now applies unless the user explicitly picked the CPU (the `activated`
  signal marks a real pick).
- **The update check starts with the window**, three seconds after the UI is
  up — no video needed — and retries while the window is hidden.
- **The Target size field** is wide enough to show its "off (source bitrate)"
  text without the spin arrows covering it.

## v1.0.74 — 2026-12-12

### Fixed
- **The flat tail after the audio data is named**: when the container spans
  further than the audio packets (an OBS replay cut mid-write), a dashed
  "audio ends" line marks the spot, so the quiet remainder reads as silence
  instead of a broken waveform.
- **The packet-end duration fallback**: when an ffprobe build emits packet
  rows the two-field parse cannot read, a single-field retry runs, so the
  timeline stops at the last packet instead of the container's claim.
- **The macOS self-update swap**: the macOS zip carries the `.app` bundle;
  the swap now replaces the bundle's `Contents` folder (the old flat copy
  landed `Contents` under `Contents/MacOS` and left the old version running,
  so the update button kept offering the same release).

## v1.0.73 — 2026-12-12

### Added
- **Target file size in the Precision cut window**: type a size in MB and the
  video bitrate is derived from the duration (the audio share subtracted);
  below 51 MB the audio bitrate drops a little to stay inside the budget.
  Edit either bitrate and the size follows, so all three stay in sync while
  the window is open; the choice is remembered across restarts.

### Fixed
- **The renderer selector defaults to the GPU**: with no remembered choice the
  first detected GPU encoder is selected instead of sitting on CPU, and the
  remembered choice is restored even though the CPU entry is in the list. On
  macOS an HEVC source with the VideoToolbox pick now uses the
  hevc_videotoolbox argument set — the h264 `-rc vbr` spelling failed the
  encode and the silent CPU retry made macOS look like it never used the GPU.
- **The waveform never ends up silently empty**: when the parallel per-track
  decoders all return no samples, one single-process retry runs with the
  ffmpeg stderr kept; if that fails too the reason shows in the window title.

## v1.0.72 — 2026-12-12

### Changed
- **Waveform overlay instead of lanes**: the first audio track fills the
  envelope as before; every further track draws on top of it as a coloured
  contour line (top AND bottom), no fill. All tracks share ONE auto-gain, so
  their volume differences stay visible — with per-track gains every track
  normalised to the same height and the contours stacked on a single row.
  Track names label the base and each overlay in its own colour.

### Fixed
- **The Precision cut applies the audio track selection on an UNCUT file.**
  Rendering a file with no removed ranges took the byte-identical copy fast
  path, which silently ignored the dialog's track checkboxes and Merge — the
  output was the source, audio unchanged (owner report 2026-12-11: the track
  checks arrived, the rendered audio looked the same as before). A selection
  that differs from "all tracks", or Merge over 2+ tracks, now forces the
  filtered re-encode; an unchanged selection still uses the instant copy.

## v1.0.71 — 2026-12-11

### Added
- **The waveform draws one lane per audio track** (up to six, decoded in
  parallel): a 4-track OBS replay shows Desktop / Game / Mic / Discord
  envelopes at once, each in its own colour and labelled with its name,
  instead of a single blue band from track 0 alone. A single-track source
  keeps the old one-lane look. The peaks cache (`.vwv` sidecar, v3) stores
  every lane, so the second open stays instant.

## v1.0.70 — 2026-12-11

### Added
- **Audio tracks are first-class.** A multi-track source (an OBS replay records
  Desktop / Game / Mic / Discord…) now lists every track by name in the
  Precision cut dialog: check the ones to keep, and with two or more checked
  *Merge selected into one track* sums them into a single audio track (a
  limiter keeps loud combinations from clipping). The keyframe cut keeps every
  track as in the source.
- **The waveform mixes all audio tracks** (up to six), so a 4-track replay
  shows everything audible together instead of track 0 alone.

### Fixed
- **The timeline no longer runs past the data.** A recording whose clusters stop
  early can carry a longer duration in the container header (field case: 359.7 s
  claimed while every stream ended at 149.2 s), and 58 % of the timeline drew as
  flat silence. The duration now follows the last packet timestamps; the header
  only wins when it agrees with them.

## v1.0.69 — 2026-12-03

### Fixed
- **Only the drawn ✕/≡ badges react to clicks.** The hit box was 20 px wide and
  spanned the whole bottom band, so a click meant to place the playhead next to
  a marker could delete that marker — after which “Delete region” marked a span
  between the remaining markers and a whole marker group turned red. The hit
  box is now the exact 16 px badge.
- **Display/model agreement is now asserted in the sweeps**: after every random
  operation each non-deleted marker interval must paint the plain background —
  a stale region, a stale hatch or a phantom deletion fails the test.

## v1.0.68 — 2026-12-03

### Fixed (deep marker-state research)
- **Merging now really happens.** A marker dropped onto (or within one frame
  of) its neighbour merges into it; the dragged marker disappears at the
  neighbour's position and the removals are rebuilt from the survivors.
- **A micro-drag changes nothing.** Pressing the grip and releasing on the same
  frame used to move a neighbour's region edge (or delete the marker); it is
  now a strict no-op.
- **The drag handler wrote the wrong slot.** `marker_moved` indexes the SORTED
  marker list, but the window kept an unsorted copy — the dragged frame could
  overwrite a different marker.
- **Regions are normalised after every mutation**: each deleted region spans
  exactly one interval between consecutive markers; every region edge is an
  existing marker; a marker placed inside a removal slices it; deleting a span,
  removing a marker, undo and merges all rebuild/refresh the hatch and
  triangles.
- **A marker placed exactly on an existing marker is a no-op.**
- **Undo refreshes the hatch/triangles** — they used to stay stale after
  Ctrl+Z.

### Tested
- 15 workflow tests incl. 4 random sweeps x 200 ops (add, duplicate add, drag,
  micro-drag, merge, remove marker, delete/restore, undo) with a screenshot
  every 20 ops; every step asserts markers unique/sorted, region edges are
  markers, no overlaps, hatch inside removals, triangles never in kept
  material, and the render is non-blank.

## v1.0.67 — 2026-12-03

### Fixed
- **Markers dragged into each other merge instead of corrupting the regions.**
  One marker disappears, the deleted spans are rebuilt from the surviving
  markers, and every region edge is always an existing marker — no floating
  region, no overlap, no “click in the middle deletes the wrong span”.
- **Removing a marker rebuilds the deletions** the same way, so a region can no
  longer keep an edge that no longer exists.

### Tested
- Randomised sweep (120 random operations: place, drag, merge, remove markers,
  delete/restore/undo) with a screenshot every 24 steps: after EVERY step the
  markers are unique and sorted, every region edge is a marker, regions never
  overlap, hatched spans are inside removed regions and triangles never sit in
  kept material. Screenshots verified and deleted afterwards.

## v1.0.66 — 2026-12-03

### Fixed
- **The region warning wins over the generic timeline hint.** Hovering a
  removal the fast cut cannot remove shows “This region is too short …” instead
  of “Click/drag to seek · wheel to zoom …”, and the normal hint comes back
  when the cursor leaves the region.

## v1.0.65 — 2026-12-03

### Fixed
- **No more half-painted removals after marker moves.** The red hatch is now
  drawn after the waveform (so it shows over the peaks) and each span is
  intersected with the frames that are STILL deleted before painting, so a
  moved marker can never leave a stale half-filled region.
- **Hatch matches the video-background shading**: 4 px stripes with a 9 px
  step, antialiased, in the region's own darkened red.

### Tested
- New `tests/test_workflows.py` sweeps the real window: place/move/remove
  markers, delete/restore/undo regions, delete three regions in a row then
  remove the middle markers, a region that the fast cut cannot remove, and a
  real mouse drag of a middle marker far right and back — each step asserts the
  regions, the hatched spans and the triangles stay consistent and that no
  deletion is left unmarked.

## v1.0.64 — 2026-12-03

### Fixed
- **The “cannot be removed by the fast cut” hatch is now subtle and stays
  inside its region**: thin 1 px diagonal lines in the region's own dark red at
  low alpha, clipped to that span — no bright lines, no spill into the
  neighbouring kept audio.

## v1.0.63 — 2026-12-03

### Added
- **A removal the fast cut cannot remove is marked red-hatched, with a
  tooltip.** When the keyframe grid cannot split a removal (a single keyframe
  inside it), the instant cut keeps that span — it is now drawn with a red
  diagonal hatch from top-left to bottom-right instead of a purple triangle,
  and hovering it explains: “This region is too short for the keyframe grid —
  the fast (keyframe) cut cannot remove it. Use the Precision cut.”

## v1.0.62 — 2026-12-03

### Fixed
- **The keyframe preview follows the purple triangles again.** 1.0.61 made it
  play the kept spans only, which turned it into plain playback. Each segment
  is now exactly the instant cut's range: it starts on the keyframe inside the
  preceding deletion and stops on the keyframe inside the following one.
  (With a 5 s keyframe grid, an instant cut cannot split inside a 3 s removal —
  so the removed span between two bounding keyframes is part of the preview,
  which is exactly what the file will contain.)

## v1.0.61 — 2026-12-03

### Fixed
- **The keyframe preview no longer plays removed material, at all.** It now
  plays the kept spans only; the forced GOP snap of an instant cut (which can
  only start on a keyframe) is what the purple triangles show, not something
  the preview replays. Verified against the tester's real file (5 s keyframe
  grid) and a property test over random layouts.
- **A keyframe sitting exactly on a removed region's far edge is ignored**: it
  used to make the cut keep the whole removal (region played back while only
  one triangle was drawn).

## v1.0.60 — 2026-12-03

### Fixed
- **A removal with no keyframe inside it is no longer played through.** The cut
  boundaries are confined to the removed regions around each kept span: the
  start uses the last keyframe inside the preceding removal, the end the first
  keyframe inside the following removal, and when a removal holds no keyframe
  the boundary falls back to the removal edge instead of reaching past it into
  kept material. This is why the last segment kept playing beyond its keyframe.
- The purple triangles are now derived from the same function as the cut, so
  the picture cannot disagree with the actual output.

## v1.0.59 — 2026-12-03

### Fixed
- **The keyframe icon survives every seek now.** The engine's respawn emits
  `stopped`→`playing` asynchronously, so a synchronous flag around `play()`
  could never guard it — `stopped` no longer clears the mode at all; only a
  real finish or an explicit pause does.
- **A seek during the keyframe preview resumes at the segment's keyframe**, not
  at the marker position (keyframe segments start on their keyframe, always).

## v1.0.58 — 2026-12-03

### Fixed
- **Both keyframes of an instant cut now sit INSIDE the removed regions.** When
  a marker landed exactly on a keyframe, the cut used that boundary keyframe —
  which lies in the kept span — so the purple triangle appeared in material you
  keep. The cut and the triangles now step outward to the keyframe inside the
  removed span on both sides; a keyframe in a kept region is never drawn.
- Provisional triangles still appear instantly before the keyframe scan
  finishes, placed just inside the removed span.

## v1.0.57 — 2026-12-03

### Added
- **Keyframe interval (seconds) in the Precision cut dialog**, defaulting to the
  source's own GOP when the keyframe scan has run; it becomes `-g <frames>` in
  the encode (`0` = the encoder's default) and is remembered.
- **The chosen encoder/GPU is remembered across restarts.**

## v1.0.56 — 2026-12-03

### Fixed
- **The purple keyframe icon survives a playhead move during the preview.**
  Seeking respawns the video pipe, which emits `stopped`→`playing`; the mode
  was cleared on the transient `stopped`, so the pause icon fell back to the
  plain one. The mode is now kept across respawns and cleared only on a real
  stop/finish.

## v1.0.55 — 2026-12-03

### Fixed
- **The keyframe preview keeps its pause icon while it plays.** The engine's
  respawn emits a `stopped`/`playing` pair on every seek, which reset the
  transport icon; the mode is now remembered and re-applied.

### Added
- **Hold Space for half a second** to start the keyframe preview, exactly like
  holding the play button; a tap still toggles normal playback.

## v1.0.54 — 2026-12-03

### Fixed
- **Keyframe preview finally plays video in removed regions.** Its ranges
  legitimately begin inside removed spans, but the engine's deleted-region
  skip reinterpreted them and never spawned the pipe — that was the "no video,
  audio from 0" you saw when the playhead sat between a keyframe and a marker.
  The keyframe engine now trusts its explicit ranges.
- **Audio seeks clamp to the media duration**, so a position past the end can
  no longer wrap back to the start.

## v1.0.53 — 2026-12-03

### Fixed
- **Keyframe playback starts on the keyframe**, not at the marker/playhead
  inside the span: the preview's first frame is the same keyframe the instant
  cut starts on (the purple triangle), so what you see matches the file you get.
  The seek-during-playback fix from 1.0.52 is unchanged.

## v1.0.52 — 2026-12-03

### Fixed
- **Seeking during playback lands on a frame the current engine can play.**
  A seek into a removed span left the video pipe empty — picture stuck, sound
  still running, the button flipping back to the idle state. The seek target is
  now resolved into the engine's own ranges (keyframe mode included); when
  nothing playable remains ahead, playback stops cleanly instead of half
  running.

## v1.0.51 — 2026-12-03

### Fixed
- **Keyframe playback starts at the playhead.** It used the segment's first
  keyframe, so pressing play mid-file jumped to the start of a long segment —
  audio began there while the picture showed nothing. The segment END stays
  keyframe-snapped; the start is the playhead (clamped into the segment, with a
  guard against a degenerate tail).

## v1.0.50 — 2026-12-03

### Changed
- **Marker ✕/≡ badges moved to the bottom of the marker line** (they used to
  sit at the top of the timeline); hit-testing follows them.

### Fixed
- **Clicking a cut button while its green tick is up opens the finished file's
  folder** — both buttons now do this, and the Precision button no longer opens
  the settings dialog during that 3-second window.

## v1.0.49 — 2026-12-03

### Fixed
- **Window margins restored**: only the gaps *between* the rows are 4 px; the
  default margins are back, so the play and cut buttons keep their distance
  from the window border (they had been pulled too close).

## v1.0.48 — 2026-12-03

### Changed
- **Fixed 150 px timeline band** (was a stretchy 120–170): leftover space no
  longer appears above or below the peaks — the preview takes every spare pixel.
- **4 px gaps** between the preview, the button row, the timeline and the bottom
  row, with 4 px window margins.

## v1.0.47 — 2026-12-03

### Changed
- **No space left at the top of the timeline**: the time badge sits at y=0 of
  the timeline region, and the waveform, marker lines and playhead head start
  immediately below it (28 px strip). The band is capped tighter (120–170 px)
  so the preview keeps the spare height.

## v1.0.46 — 2026-12-03

### Changed
- **Timeline keeps a compact band** (140–190 px): the window's spare height now
  goes to the preview instead of being split into empty space above and below
  the peaks. Alignment is unchanged — badge strip on top, then peaks, marker
  lines and the playhead head on one line.

## v1.0.45 — 2026-12-03

### Changed
- **Tighter timeline top strip**: the reserved area for the time badge is 34 px
  instead of 56, so the dead space between the badge and the button row is
  gone; peaks, marker lines and the playhead head all stay on the same line at
  the strip's bottom, and the minimum timeline height dropped to 140 px.

## v1.0.44 — 2026-12-02

### Fixed
- **Layout aligned for real**: the peaks, the marker lines and the playhead
  head all start at the same line — the bottom of the reserved time-badge
  strip — so the playhead head ends exactly at the marker's top, never below
  the top of the peaks. The badge lives entirely above that line.
- **The v1 badge animation is back**: click grows the badge to ~1.45× while it
  fades out; after the animation it stays hidden until the cursor leaves and
  returns.

## v1.0.43 — 2026-12-01

### Changed
- **Timeline grew a reserved strip for the time badge**: the playhead head and
  the marker badges start at the same line, below the strip, and the badge
  lives entirely inside it (min timeline height 160 px).
- **No animation after the badge click** — it copies, hides, and returns only
  after the cursor leaves and comes back.

## v1.0.42 — 2026-12-01

### Fixed
- **The playhead time badge is back as it was.** It is painted inside the
  timeline (the reliable v1 approach), sits ABOVE the playhead head, copies the
  time on click with the grow-and-fade animation, and does not re-appear until
  the cursor leaves and returns. The flaky floating tool window is retired.

## v1.0.41 — 2026-12-01

### Fixed
- **The updater no longer closes the app by itself.** Clicking “Update to vX”
  queues the job and the button reverts to “Install ffmpeg” immediately; the
  updater script downloads the release right away, then WAITS until the app is
  closed, swaps the files and starts the new build.

## v1.0.40 — 2026-12-01

### Fixed
- **Cancel during a cut actually cancels.** The Precision button doubled as
  Cancel but a click re-opened the settings dialog instead of stopping ffmpeg;
  it now requests the cancel, the label stays “Cancelling…”, and a user cancel
  shows no error dialog.
- Changelog/version test reads UTF-8 on every platform.

## v1.0.39 — 2026-12-01

### Fixed / faster
- **The playhead time popup now reliably appears**: an 80 ms poll enforces it
  from the hover position instead of relying on signal transitions, and it is
  parented so it never leaks or faults on close.
- **Timeline clicks no longer block the GUI**: the source is probed once per
  load (was an ffprobe spawn per click), scrub positions inside a window paint
  from the cache, and a miss starts ONE background worker whose newest result
  is painted by a timer — the exact-frame ffmpeg never runs on the GUI thread.

## v1.0.38 — 2026-12-01

### Fixed
- **A HEVC/OBS recording that reports an absurd frame rate no longer hangs the
  app.** `probe` now rejects implausible rates (that file claims
  `r_frame_rate=100000/1` for a 30 fps video, which inflated the frame count to
  5.5 million), prefers the average rate and falls back to `nb_frames /
  duration`. On the tester's file: 5,528,564 frames → **1,659**, timeline
  builds instantly, keyframe cut 0.2 s, precision cut 4.7 s.

## v1.0.37 — 2026-12-01

### Fixed
- **The playhead time popup is back.** It is a real tool window now (the
  `Qt.ToolTip` flavour was auto-hidden by the platform in 1.0.36), raised above
  the timeline when it appears, and it still copies the time on click.

## v1.0.36 — 2026-12-01

### Fixed
- **Version reporting**: the binary carries the release number now
  (`app/version.py`, checked against the changelog by a test), so the app can no
  longer think an older build is installed and offer to upgrade itself.
- **Timeline navigation has priority after a file loads**: the keyframe scan,
  the scrub prefetch and the update check run at low OS priority and start only
  after the waveform is up, so scrubbing gets the disk and CPU first.

## v1.0.35 — 2026-12-01

### Fixed
- **Time-popup click animation restored**: the popup now grows to ~1.45× while
  fading out, anchored at its centre (the previous version shrank it and walked
  it to the top-right). It is a frameless tool window above the timeline, so
  the fade is a real window-opacity animation.

## v1.0.34 — 2026-12-01

### Fixed
- **macOS build started again.** The Finder “Open with” event wiring is now
  optional and wrapped: a platform class/plugin problem can never stop the
  window from opening. New `--startup-check` builds the window headlessly and
  prints `startup ok` (verified on macOS: `startup ok`, exit 0).
- **Precision cut into mp4 no longer fails on subtitles**: ASS/PGS streams are
  dropped for non-matroska targets instead of being copied, which aborted the
  muxer with “Invalid argument” and an empty file.
- **The CPU fallback really uses H.264.** An HEVC source retried with the same
  encoder key resolved back to libx265, so the retry failed identically.

## v1.0.33 — 2026-12-01

### Added
- **Open-with support**: the app takes a video path and registers itself per
  user (`--register-openwith`): Windows `HKCU\Software\Classes\Applications`
  + `OpenWithProgids` for the common video extensions, Linux desktop entry with
  `Exec="…" %f` (video MIME types), macOS via the bundle and `QFileOpenEvent`.
- **Time popup above the timeline** on the playhead's x; it stays reachable
  while the cursor moves to it, copies the time on click and does not pop back
  up until the cursor leaves.
- **Yellow self-update button**: when a newer GitHub release exists the
  Install-ffmpeg button becomes `Update to vX` (yellow text); pressing it
  downloads the build, hands over to a script that waits for the app to exit,
  swaps the files and restarts it. The check runs after a video is loaded, so
  launch stays instant.
- **Precision-cut settings window**: resolution, fps, video and audio bitrate,
  source defaults, persisted presets, Original button, Render above the button.

### Changed
- **Keyframe triangles are placed once at the real keyframe positions** — no
  more left-to-right crawl while the scan streams in.
- **Keyframe playback uses the real keyframe boundaries** on both sides of a
  segment, and **the next segment is prebuffered** so the jump has no stall.
- A cut retries on `libx264` when a GPU encoder writes nothing, the error text
  names the reason, and the precision format follows the source container.

## v1.0.32 — 2026-12-01

### Changed
- **The playhead time badge sits above the playhead head** (the head circle
  moved below the badge zone) and **a click plays a short grow-and-fade
  animation** while the time is copied.

## v1.0.31 — 2026-12-01

### Added
- **Time badge above the playhead.** Hover near the playhead line and a small
  badge shows the current time (`h:mm:ss.mmm`); clicking it copies that time.
- **Jump-to-time field right of Undo.** Paste the copied time (or type one:
  `h:mm:ss.mmm`, `mm:ss`, plain seconds — hours supported) and press Enter to
  move the playhead there; an unparsable value is marked red and ignored.

## v1.0.30 — 2026-12-01

### Changed
- **Smoother timeline scrubbing via window prefetch (not GPU).** Measured on a
  1080p H.264 file: one still per scrub position costs 337 ms, hardware decode
  makes it *worse* (633–1093 ms, device init dominates), while decoding a 2 s
  window of frames in ONE process costs 28 ms per still. The preview now keeps
  a small LRU of frames around the playhead, so positions inside it paint
  without spawning ffmpeg (measured 0 ms per position vs 245 ms).

## v1.0.29 — 2026-11-30

### Fixed
- **A hardware encoder that writes nothing no longer wastes the cut.** When the
  selected GPU encoder fails (empty output, “Nothing was written into output
  file… Conversion failed!”, seen with NVENC on a tester's laptop) the cut is
  retried once with `libx264`, so the file is still produced.
- **The error message now names the reason** (e.g. “OpenEncodeSessionEx
  failed”, “Nothing was written…”) instead of only ffmpeg's tail.

## v1.0.28 — 2026-11-30

### Fixed
- **Precision-cut progress no longer sits at 0%.** The encoder path never fed
  the progress callback (only the stream-copy path did), so the button showed
  `Cancel (0%)` for the whole encode; it now follows ffmpeg's `-progress`.

### Added
- **Press the cut button again during the 3-second “Done” tick** and the
  folder containing the finished file opens instead of starting another cut.

## v1.0.27 — 2026-11-30

### Fixed
- Precision cut keeps the source container (webm → VP9/Opus).

## v1.0.26 — 2026-11-30

### Fixed
- **Precision cut keeps the source's format.** A `.webm` source is re-encoded
  to VP9 + Opus *inside webm* instead of failing with "Invalid argument"
  (webm cannot carry H.264/AAC); `.mp4` stays `.mp4`, `.mkv` stays `.mkv`.
  Matroska is used only as the fallback when the format cannot hold the chosen
  codecs.

## v1.0.25 — 2026-11-30

### Fixed
- **Sound stops at the last kept span.** With a removed region at the end of
  the file the engine stayed in "playing" with no pipe after the final segment,
  so the audio kept running past the cut; the engine now reports `finished`
  when no kept range remains, and the window stops the audio and resets the
  transport icon on that signal.

## v1.0.24 — 2026-11-30

### Changed
- **One play button.** The separate keyframe-preview button is gone: a short
  click plays the frame-accurate result, **holding the button for half a
  second** plays the keyframe-cut preview (the tooltip says so, and while it
  runs the icon turns purple).

## v1.0.23 — 2026-11-30

### Changed
- **Install ffmpeg** moved to the far right of the button line.

### Fixed
- **The Precision window shows the source's real bitrates.** The video bitrate
  is the stream's own rate (or file rate minus audio when the container hides
  it) and the audio rate comes from the stream entry, instead of falling back
  to a constant 1000/128 — verified against ffprobe on freshly encoded files.
- **Seeking during playback no longer freezes the window.** Every seek killed
  the old pipe and waited up to 2 s for ffmpeg plus 3 s joining the reader, all
  on the GUI thread; the child is now polled briefly (≈200 ms measured for a
  seek while playing) and the reader join is capped at half a second.

## v1.0.22 — 2026-11-30

### Fixed
- **Playing from the middle no longer restarts at the beginning.** The video
  pipe was spawned at the start of the kept segment and ffmpeg decoded
  everything up to the playhead, so a mid-file play looked like it jumped to
  the start while the audio (which is seeked properly) stayed correct. The pipe
  is now seeked to the playhead itself. Both play buttons use the playhead; a
  marker stays a mark and does not move it.

## v1.0.20 — 2026-11-30

### Fixed
- **Settings window opens on the right screen**: its position is clamped into
  the available geometry of the screen the Precision button is on (macOS put it
  on another display).
- **Purple triangles mark real keyframes**: both boundaries of every kept range
  (the keyframe before its start and the keyframe after its end), and keyframe
  detection now parses ffprobe's one-value-per-line output, so the times are
  right on every platform.
- **Dragging a marker moves its deleted regions** — a marker is a cut
  boundary, so the regions that started/ended on it follow, and the keyframe
  preview is recomputed.
- **No hang when everything is deleted**: pressing play with no kept ranges
  shows a message instead of starting an engine with nothing to read (black
  picture, sound playing, frozen UI).

## v1.0.19 — 2026-11-30

### Added
- **Precision cut settings window.** The Precision cut button now opens a
  window with the final vertical resolution (width follows the aspect ratio),
  frame rate, video bitrate and audio bitrate. It opens with the source's own
  values, remembers your edits across videos and app restarts, and its
  **Original** button restores "match the source". The window is placed so its
  **Render** button sits right above the Precision cut button.

## v1.0.18 — 2026-11-30

### Fixed
- **Preview shows a picture the moment you press play.** Starting playback in
  the middle of a file played the audio while the preview stayed blank until
  the video pipe delivered its first frame; the frame at the start position is
  now extracted and painted first (and while paused, seeking paints it too).
- **GPU list no longer hides a laptop's discrete GPU.** Every encoder the
  installed ffmpeg reports is offered; before, only encoders that passed a
  128×72 test encode appeared, so an Optimus laptop showed only QSV + CPU.
- **Play with the playhead inside a removed span** starts at the next kept
  segment instead of presenting nothing.

## v1.0.17 — 2026-11-30

### Fixed
- **Keyframe cut is fast again on long files.** The concat-list approach made
  ffmpeg walk a 2-hour AV1 recording from the start for every kept range
  (minutes); each range is now extracted with an INPUT seek (`-ss` before
  `-i`, index seek) and the small parts are concatenated, which is the
  LosslessCut approach — seconds instead of minutes, still zero re-encoding.

### Added
- **Install ffmpeg** button (right of Undo): downloads the newest portable
  ffmpeg/ffprobe into the app's own folder (`<app>/ffmpeg/bin`), which the
  tool search already covers — no admin rights and the system PATH is left
  untouched.
- **Trim span in the file name**: the output is now
  `<name>.trim start HH.MM.SS.mmm--end HH.MM.SS.mmm.<ext>` (dots, not colons —
  `:` is illegal in Windows file names), so several cuts of one video no longer
  overwrite each other.

## v1.0.16 — 2026-11-30

### Fixed
- **Precision cut on codecs the encoder generation lacks** (e.g. an AV1 source
  on an ffmpeg without `av1_nvenc`): the plan is now checked against the
  encoders this ffmpeg actually has and falls back to the vendor's H.264
  instead of asking for a codec that does not exist.

## v1.0.15 — 2026-11-30

### Changed
- **Only a single click moves the playhead.** Pressing and dragging no longer
  sets the position: a drag pans the zoomed view (left or middle button) and
  nothing else, a click seeks, and a clean double-click drops a marker.
- Middle-button drag pans the timeline from anywhere.

## v1.0.14 — 2026-11-30

### Changed
- **Nothing but `Add file…` is active until a video is open**: Set marker,
  Delete/Restore region, both play buttons, Undo and both cut buttons are
  disabled without media (the GPU selector stays usable).
- **Waveform peaks are auto-gained**: the loudest peak in view fills the lane
  (capped at 8×) so quiet material is readable at any zoom.

## v1.0.13 — 2026-11-30

### Changed
- **Precision cut preserves the audio**, per track: FLAC/PCM stays lossless
  FLAC (up to 6 channels untouched, 7.1 supported), AAC/AC-3/E-AC-3 keep codec
  and bitrate, MP3/Opus/Vorbis keep theirs; exotic codecs fall back to AAC.
  Subtitles and container metadata ride along (`-map 0:s? -c:s copy`,
  `-map_metadata 0`). Video uses bounded CRF, so the output stays smaller than
  the source while keeping quality.
- **Keyframe cut** remains a pure stream copy — nothing is re-encoded, every
  stream (including subtitles) is cut untouched at keyframes.
- README rewritten with a step-by-step usage guide.

## v1.0.12 — 2026-11-30

### Added
- **App icon**: a piece of film tape with a pink play triangle, generated by
  `tools/make_icon.py` (pure-Python PNG → ICO/ICNS) and used for the window,
  the Windows `.exe` and the macOS bundle.

## v1.0.11 — 2026-11-30

### Fixed
- **AMF/hardware H.264 re-encode failed** (“Conversion failed!”) when the source
  was 10-bit or a non-8-bit format: hardware H.264 encoders now always get
  `nv12`/`yuv420p`, and 10-bit is only requested for HEVC encoders.
- **Keyframe cut ranges are keyframe-bounded.** Each kept span starts on the
  keyframe at/just before it and ends on the keyframe at/after it — that extra
  material falls inside the removed regions around the clip — and the same
  ranges drive the keyframe preview play button, so preview equals result.

## v1.0.10 — 2026-11-30

### Fixed
- **macOS hardware encoding on Apple silicon.** The encoder list now includes
  `hevc_videotoolbox` alongside `h264_videotoolbox` (M-series do both in
  hardware), the VideoToolbox probes try `-pix_fmt nv12` and `-allow_sw 0`,
  and the entries are offered whenever ffmpeg reports the encoder on macOS —
  a sandboxed probe failing no longer hides working hardware.

## v1.0.9 — 2026-11-29

### Fixed
- Keyframe playback starts at the current playhead position (and resumes at the
  next kept segment when the playhead sits inside a removed span), not from the
  beginning of the clip.

## v1.0.8 — 2026-11-29

### Changed
- Keyframe-cut affordances are **purple**: the second play button (keyframe
  preview) now has its own purple play/pause icon, and the cut markers on the
  timeline are purple triangles pointing up along the bottom edge — they sit
  where the instant cut will really start (inside the removed span).
- **Precision cut** sits to the left of **Keyframe cut**.

## v1.0.7 — 2026-11-29

### Added
- **Two play modes**: the normal play/`Space` previews the frame-accurate
  (precision) result, the second play button previews the KEYFRAME cut — each
  kept segment starts at the keyframe before the cut, so you see exactly what
  the instant cut keeps.
- **Cut status on the button**: an hourglass icon and “Working… (click to
  cancel)” while a cut runs, then a green tick with “Done” for three seconds.
  Clicking the running button cancels instead of starting a second cut.

## v1.0.6 — 2026-11-29

### Added
- **Keyframe-cut preview**: small pink triangles along the bottom of the
  timeline show where a keyframe cut will actually start (the keyframe at or
  just before each kept range), so the difference from a precision cut is
  visible before you press the button.

### Changed
- GPU selector is wider and taller — device names are readable instead of
  being clipped.

## v1.0.5 — 2026-11-29

### Added
- **Two finalize modes.**
  - **Keyframe cut** (instant): stream copy, no re-encode, every stream keeps
    the source parameters. Cuts snap to the nearest keyframe, so a fraction of
    a second can shift at each cut.
  - **Precision cut**: frame-accurate re-encode that keeps as much of the
    source as possible — same codec family (H.264 stays H.264, HEVC stays
    HEVC), same pixel format, resolution, fps and container, with the video
    bitrate capped at 90 % of the source's and audio never above its rate, so
    a shorter clip is always a smaller file. Slower than a keyframe cut.
  Both buttons explain this in their tooltips.

## v1.0.4 — 2026-11-29

### Added
- **Right-click on the timeline** deletes the segment between the closest
  markers; right-click on a red (skipped) segment restores it. The Delete-region
  button tooltip says so.
- **Window size and screen position are remembered** through the OS settings
  store (Windows registry / macOS plist / `~/.config` ini) — nothing is written
  next to the executable.

## v1.0.3 — 2026-11-29

### Changed
- **Finalize no longer re-encodes.** The trim + concatenation runs as a stream
  copy (concat list with `inpoint`/`outpoint`, `-c copy`): codec, resolution,
  fps, bitrate and every audio track come out exactly as they went in, and a
  10-second trim of a 20-second file is roughly half the size instead of
  near-original. A whole-file trim is a byte-identical copy. CPU stays near
  zero while finalizing.
  Trade-off of a lossless cut: cut points land on the nearest preceding
  keyframe, so a fraction of a second around a cut can shift; the filtered
  encoder path remains only as a fallback for sources ffmpeg cannot copy.
- **Play/pause button redrawn with QPainter** (a triangle / two bars) instead of
  font glyphs, which rendered inconsistently and looked broken.

## v1.0.2 — 2026-11-29

### Changed
- **GPU detection starts with the window** and keeps running in the background
  while you work; the encoder selector shows `CPU (libx264)` until the probes
  finish, and opening a file never starts a second round.
- **Faster start-up.** The window is built and shown before anything else: the
  QtMultimedia import and the audio player are created on first playback, and
  the ffmpeg/ffprobe check runs after the window is up (a dialog appears only
  if something is actually missing).

### Fixed
- Worker results (GPU list, streamed waveform) reach the GUI through timers
  instead of cross-thread signals — a queued slot on a window being closed
  could take the process down with an access violation.

## v1.0.1 — 2026-11-29

### Changed
- **GPU detection is lazy.** Nothing is probed while the window opens; detection
  starts once a file is loaded, runs once, and the encoder selector offers
  `CPU (libx264)` from the first moment, so editing is never blocked.
- macOS build script selftests the renamed bundle (`minimal-video-trimmer.app`).

## v1.0.0 — 2026-11-29

First public release: ready-to-run packages for Windows, macOS and Linux.

### Core editing
- Frame preview on top, waveform timeline below, three marker/segment buttons.
- Source-length timeline that never shrinks; only the mouse wheel zooms and
  zooming out stops at "whole file fits the window"; drag pans the zoomed view.
- Draggable/clickable playhead that takes the colour of the region under it.
- Markers: up to 256, hotkeys **X / S / I**, double-click adds one, each marker
  has a `✕` badge (delete) and a `≡` grip (drag it along the timeline).
- Regions: `Delete region` marks the span between the closest markers (clip
  start/end count as markers) as skipped; `Restore region` brings it back for
  playback *and* the final cut. Only skipped segments are coloured.
- `Ctrl+Z` / Undo over region and marker changes.

### Playback
- Gap-skipping playback with exactly one ffmpeg child; wall-clock catch-up
  pacing; `Space` play/pause; `←/→` one frame; `↑/↓` one second.
- Sound during playback via QtMultimedia, drift-corrected and throttled so it
  can never freeze the UI (silent-but-working without an audio backend).
- Preview drawn from the playback pipe (no re-scrub per frame), explicit
  `bytesPerLine` so rows are never sheared.
- Loading a new file resets the playback engine; drawing the timeline no longer
  blocks the UI.

### Finalize
- `<name>.trim.<ext>` written atomically via `.part`; every audio track mapped
  and re-encoded to AAC 256k; progress on the button from a main-thread timer;
  a second click cancels the encode instead of starting another one.
- Encoder selection lists one entry per GPU with the real device name (WMI on
  Windows), plus the CPU fallback; `--checktools` prints a per-encoder verdict
  and every directory searched for ffmpeg.

### Packaging & platform fixes
- Windows: folder (`--onedir`) build — a single-file exe cannot reliably read
  its own embedded archive from a network share; all ffmpeg/ffprobe children run
  with `CREATE_NO_WINDOW` (no console windows, ever).
- ffmpeg lookup beyond the process PATH: Windows registry PATH (stale Explorer
  sessions), the app's own folder, winget/chocolatey/scoop/`C:\ffmpeg`, and
  `/opt/homebrew/bin` + `/usr/local/bin` on macOS (Finder launches).
- Waveform cache lives in a temp dir removed on exit — nothing is written next
  to your videos.
- Crash hardening: unhandled exceptions and slot errors go to
  `video-trimmer-error.log` instead of dying silently.
