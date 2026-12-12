# Dashboard UI design and implementation handoff

An operator can answer two different questions: **“What is happening now?”** and **“Where was this employee during a particular day?”** Home puts recent counts first and historical search second. **Cameras** is for watching live video; a camera selected in a search is a report filter, never a shortcut to a feed.

This is a design, not a list of shipped pages. The six illustrations below are crops of the [original Excalidraw board](reference/UI.excalidraw.png). The written decisions supersede the board where noted. API names below are implemented unless marked **needed**. See the [service contract](../api.md) and [recorder tables and views](../recorder.md).

## Screen map

| Sidebar destination | First screen | Next step |
|---|---|---|
| Home | System stats, then search | People results → person detail; Camera or Zone results → stats only |
| Cameras | Live camera grid | Select tile → single live camera → Draw Zone |
| Configure | Camera list, status, RTSP configuration | Add/remove camera; assign labels and attendance role |
| Register faces | Select a live camera and a visible face | Confirm employee and enrollment |
| Video uploads | Select file and check service capabilities | Upload → start playback/analysis → stop |

Keep the destination highlighted and give detail screens a named back link. At desktop width use a left navigation rail and a flexible content column as in the sketches. On smaller screens collapse navigation, stack stat blocks, and reduce the grid to one column before making video unreadable. Keep a camera's ID visible even if its label is missing.

## 1. Home: live blocks above search

![Home wireframe with left navigation, employee search and system statistics](reference/home.png)

**Revision to the sketch:** put the stat blocks at the top, then filters and report results. Filters never silently change the live blocks. Label them **Live · latest snapshot** with the sample time; label the report **Today** (or selected dates). Default to one update per second, not a fixed five-second window.

| Block | Display rule |
|---|---|
| Cameras | Configured count and online count, e.g. **6 of 8 online**. Read the standing `session` camera list and `camera` state changes; don’t count cameras by the number of presence rows. |
| Known | Show first. Use the last analysed frame of each in-scope camera in the sampled second. Count distinct matched employee labels in those frames, once per employee even if two cameras see them. |
| Unknown | Show second. Count faces with no matched label in the same frames. This includes faces not yet identified; these are camera-local tracks, not deduplicated identities across cameras. |

For snapshot purposes use the last frame **with a result**, including tracker-filled frames, not just frames that ran the detector. For a recording, select by video time, not message arrival. A delivered frame with no faces means zero; no result in the sampled second means **No data** for that camera (partial coverage for a system total). Do not carry old faces forward or sum/peak across frames.

**API boundary:** `GET /presence` summarises the whole second, not its last frame. A viewer already consuming frame results can count boxes for the frame it displays. For an overview that has opted out of frame results, a lightweight server-side snapshot with camera, frame/time and counts (and server-side deduplication for the system total) is **needed**, not an existing endpoint. The recorder can keep using `/presence` unchanged.

**Search panel:** choose People, Cameras or Zones; default to People. Offer Today or a custom date range (site timezone), employee name/ID, camera ID/label and camera polygon. A polygon option includes its camera label so two “Door” zones cannot be confused. Apply runs the report; Reset restores Today and clears optional filters. Show active filters above the table and preserve them when returning from detail. Disable irrelevant controls rather than silently ignoring them.

**As built, 11 December 2026 (simpler than the paragraph above, after a sketch from the client side):** one row. A **Person name** box (name or employee ID; Enter searches) and a button that reads **Now**. The button opens a panel with **Now** and a calendar; a picked day closes it and the button shows that day. No future days. **Now** shows only where the person is ("Here now: camera …, zone …", or "Last seen …" with the time), no history, and asks again every 10 seconds. A picked day, today too, shows that day's stays: camera, zone, from, to, duration, and the estimated time spent. Several matches list the people to choose from. A person's own page has the address `#/people/<employee ID>` for now and `#/people/<employee ID>/<YYYY-MM-DD>` for a day, so a link to it shows the same report to whoever opens it. It needs the service started with `FP_SEARCH` ([recorder.md](../recorder.md#person-search)); without it the page says reporting is unavailable. Not built: the Cameras and Zones reports, a range of days, Apply and Reset, camera and zone filters, and the people table of section 2 (one person at a time is shown instead). A report's times show in the time zone the search counts its days in (the database's, `TZ_SITE` in the supplied Compose file), and the table names it. The dashboard's other times show in `fp_site_tz`, or in the browser's own zone when nothing set it (it was UTC until 11 December 2026, which showed every time wrong outside UTC).

**Minimal layout:** show the Known, Unknown and camera coverage values together on a plain surface. A dash means no observation, never zero; keep its explanation beside the snapshot. Put **View live cameras** below the counts. For reports, show the selected mode’s primary field first; keep the other fields and date range under **More filters**. Show the applied scope even when filters are collapsed. On phones the menu opens on demand and the metrics become label/value rows.

## 2. People results and person detail

![Filtered people table showing name or ID and first and last times](reference/people-results.png)

Show one row per **employee and local calendar day** in the selected range: date, display name, employee ID, first and last sighting. Search by name or ID; use ID to distinguish duplicate names. Default to Today. Dates and times must display in the stated site timezone, not the browser’s implicit timezone.

- With no attendance roles configured, use **First seen / Last seen** at any matching camera. Do not call this time in/out of the building.
- Reserve camera roles **Entry** and **Exit**, separate from free-form labels such as “Lobby” or “Floor 1”. For each configured role, use only sightings on matching role cameras for that side of the report; label the column **First entry sighting** or **Last exit sighting**. If a role is configured but there is no matching sighting, show `—`, not an inferred entry/exit. An unconfigured side keeps its ordinary sighting label.
- Date, camera and polygon filters restrict the report. Display that scope so filtered times cannot be mistaken for whole-site attendance. Recorder stays have an **exclusive end**; for one-second source data the last observed second is the end minus one second. Do not interpret stay duration as proof of continuous observation.

![Person detail wireframe with registered photos and time spent per camera zone](reference/person-detail.png)

Selecting a row opens that employee and day with the original range still available. Header: name, ID, selected day and first/last times. Below it: **Registered photos** (available angles only), then a table of **day, camera ID/label, polygon ID/name, first seen, last seen, time spent**. For multiple days group by date. No photo means a neutral placeholder; an unauthorized viewer gets no photo. Never fetch or send an embedding to render a portrait.

**Duration rule:** identify a zone by **(stable camera ID, region number)**. Clip recorded stays to the requested local day/range, union overlapping intervals for that person and polygon, then sum duration. Show region `0` as **Outside drawn zones**. Do not merge identically named polygons across cameras. The recorder can join nearby sightings into stays; label the number **Estimated time spent**. `zone_time_daily` groups by database *site zone*, not by drawn polygon; it is not the backing query for this screen.

## 3. Camera and zone reports: tables only

![Filtered camera stats table showing camera ID, label, recognised and unknown columns](reference/camera-results.png)

**Cameras results:** one row per matching camera with ID, display label, distinct recognised employees and **unknown visits** for the selected period. **Zones results:** one row per camera polygon with camera ID/label, polygon ID/name and the same metrics. A polygon belongs to one camera; a summary for multiple polygons can show the number of distinct cameras. Do not start a video subscription on either report.

For report purposes, an unknown visit is a recorded `unknown_visits` interval overlapping the filter range, not one identified stranger and not the `faces` peak stored on that row. Count each visit row once per report group. If an employee filter is active, unknown visits cannot be attributed to that employee: show **Not applicable** rather than zero. Keep these historical metrics distinct from Home’s live snapshot.

## 4. Live cameras and polygon editor

![Live camera grid, with a camera ID under each tile](reference/live-grid.png)

The grid has two columns at the desktop layout shown; four tiles in the example is not a camera limit. Each tile shows feed, ID, optional label, and a text badge (connecting/online/offline). An offline tile keeps its place. Subscribe only for visible tiles, and unsubscribe when leaving the view. If video is unavailable, keep the status and explain why; never present a frozen image as live.

**A tab out of view (11 December 2026).** The browser does not draw a tab that is not in view, but its video keeps arriving. The player (`fp-video.js`) keeps two seconds of it at most, and when it is drawn again it goes on at the newest key frame and shows only the newest frame until nothing waits; before, every frame that came meanwhile was decoded and shown in a rush. After 15 s out of view the page sends `video` off for its cameras, which frees the GPU's encoder, and asks again when it is back. Results, counts and this device's camera go on.

![The Cameras screen as built: this device's camera, and an IP camera that does not answer](screens/cameras-grid.png)

The pictures of the built screens were taken on 11 December 2026 with a drawn scene in place of a camera: this repository holds no pictures of faces.

![Single camera view with a large feed, camera stats and Draw Zone action](reference/live-camera.png)

Selecting a tile opens a large aspect-correct feed with **Back to cameras**, **Draw Zone**, and the same snapshot stats scoped to that camera. In drawn mode request video with `{"op":"video","cam":0,"on":true}` on `/ws`; consume binary `FPV1` chunks. `cam` is the current slot, not the stable camera ID. Rebuild the mapping from the latest standing `session` on reconnect/list change. Send `{"op":"results","on":false}` when this connection does not need frame-level boxes. Raw-mode overlays and click-to-enroll require results on. On reconnect, restore the current page’s subscriptions, not every previously watched camera.

**Draw Zone page (changed 11 December 2026, owner's rules):** a zone is a **rectangle**, and zones of one camera **cannot overlap**. Drag on the picture to draw one; the rectangle shows while it is drawn (an SVG layer over the video, so it shows in drawn mode too), solid for the one being drawn and dashed for saved ones, each with its name. Left, Top, Width and Height in percent can be typed instead of dragging. A rectangle that crosses a saved zone turns to the error colour, the line under the form names the zone it crosses, and **Save zone** stays off; edges may touch. The smallest zone is 2% of the picture each way. A table under the picture lists the camera's zones with their position and **Remove**, which asks first. There is no edit: remove the zone and draw it again. A zone of another shape, made by another client, is drawn as it is, counts by the rectangle around it, and can be removed. New zones take the lowest free ID (1 to 255).

![Draw Zone as built: two saved zones and a third being drawn](screens/zone-drawing.png)

![Draw Zone as built: a rectangle across a saved zone is refused](screens/zone-overlap.png)

The client sends **`op:"zones"`**, not `zones_set`. It replaces the **entire zone list for one camera**, so the page sends the untouched zones with it, and the list without a zone to remove one. A rectangle goes as its four corners:

```json
{"op":"zones","cam":0,"zones":[{"id":1,"name":"Door","pts":[[0.1,0.2],[0.6,0.2],[0.6,0.8],[0.1,0.8]]}]}
```

`zones_set` is a **server event** carrying the shared definitions in standing mode; `zones` with `cam` and `count` confirms application. If another viewer changes the list during an edit, require reload/review rather than overwriting it unnoticed. The bridge can apply zones in memory without saving them across service restarts; label that **Applied for this session** unless persistence is enabled and no save error is reported.

## 5. Screens not drawn on the board

**Configure.** List stable ID, label(s), attendance role, state and edit actions. The RTSP address is write-only: show “Configured”, never credentials or a prefilled URL. With a camera list (`standing:true`) that is editable use `camera_add`/`camera_remove` (IP cameras only); changing an existing address requires remove/add, not an atomic edit. Warn before confirming that the camera list restarts the pipeline for all viewers. Wait for `cameras_saved` and refreshed `session`. When `editable:false`, show read-only inventory. Role/tag editing needs a metadata API; do not report success after a local-only change.

**Add a camera without a camera list (11 December 2026).** When `GET /config` says `standing:false`, Configure's **Add a camera** offers three sources: **IP camera (RTSP address)**, **This device's camera**, and **Test clip on the server** (shown when `GET /clips` lists any). The Cameras screen links to it. The page owns one session for them: `{"op":"start","sources":[{"id":"device-camera"},null,null,null,null,null,null,null]}`, eight slots, slot 0 kept for this device's camera and seven for the others. An IP camera or clip goes to the lowest free slot with `{"op":"camera","cam":k,"url":…,"id":…}` (or `"clip"`), or into the `start` itself when it is the first camera. **Remove** clears the camera's zones and sends `{"op":"camera","cam":k,"url":null}`; removing the last camera sends `stop`. Only `rtsp://` and `rtsps://` addresses are taken, because the service reads no other kind; the form says so for anything else. The address is never shown again. These cameras **run while the page stays open and are not saved**; a camera the service refuses or cannot reach shows its state and the service's reason in the table. `zoom` belongs to the session and is fixed at its start: 0.5 when the first camera is this device's, 1 otherwise. The page's `start` ends a session another client started.

![Configure as built: the camera table and Add a camera](screens/configure-add-camera.png)

**This device's camera.** Pick it in **Add a camera**, or press **Use this camera** on Register faces. The page asks the browser for the camera, then sends 1280x720 H.264 frames into slot 0 once the session is `ready` (`device-camera.js`, the same steps as the camera test page). Used again in the same session, its frame numbers go on where they stopped, as a slot's numbers have no gaps. Not offered when `standing:true` (the service runs its own camera list and takes no other session), without https or localhost, or in a browser without WebCodecs.

**Register faces.** Registration uses this device's camera (owner's decision, 11 December 2026). With no camera live the screen offers **Use this camera** itself. With the device camera live it shows the picture, **Employee ID**, **Name** and **Start capture**: one person looks into the camera, and up to 8 faces are taken while the head turns, each sent as `{"op":"enroll","cam":0,"track":…,"label":…,"name":"<employee ID>","combine":true}` under the lowest free label (0 to 299), `person_name` with the first. The service keeps their mean as the person's one row. A further face is taken when the face in view scores between 0.30 and 0.70 against the row and 1.2 s have passed; the capture ends at 8 faces, at **Done**, or after 60 s. The screen says what it waits for ("No face in view", "One person only, please", "Hold still…", "n of 8. Turn your head slowly"). Registering an employee ID again sends `forget` for its old label first. This is the capture of the camera test page's `/enroll`, with the same numbers. Adding or removing another camera leaves the session and the names alone; removing the last camera, or closing the page, ends the session: the name is still there afterwards only when the service keeps faces in a database (`FP_DB` and `FP_FACE_KEY`), which loads them again at the next start. **It does not work while the service runs a camera list** (`FP_CAMERAS`): the service then takes no other session, and the screen falls back to the path below.

With a camera list, the older path: choose camera → enable frame results → select a visible track → enter/confirm employee ID → enroll → wait for `enrolled` or `enroll_failed`. Match clicks to the displayed frame, not the newest result. Use a free numeric gallery label; confirm before replacing an existing one. Explain session-only enrollment if persistence is unavailable. Restore the previous frame-results preference on exit. The board’s multi-angle photo collection is a desired person-detail feature, not an existing upload/enrollment endpoint.

**Video uploads.** Include the sidebar destination. Read `GET /config`; if `uploads:false`, show **Unavailable while fixed cameras are running** and do not offer a submit button. Otherwise show file picker, accepted extensions and configured size limit. POST raw bytes to `/upload` with `X-FP-Upload: 1`, `X-FP-Name` and the file length (browser supplies `Content-Length`). Use the returned `upload` ID in a client-owned WebSocket `start` source. Warn that starting a session replaces an existing client-owned run. Show uploading → starting → playing/analyzing, with a Stop control. Playback loops; do not invent a “completed analysis”, percentage analysed, permanent file library or download report. Surface upload errors and offline/undecodable sources separately. See [upload and session contracts](../api.md).

## Integration boundaries and acceptance

| Can wire now | Needed before promising the full screen |
|---|---|
| Live camera inventory/state from standing `session` and `camera`; frame results, video and events on `/ws`; whole-second summaries via `/presence` | Lightweight last-frame snapshots for stats-only clients; display-label/tag/role read-write API, historical polygon names, and an inventory source when no standing list is configured |
| Recorder stores `sightings` and `unknown_visits` keyed by camera and region | Reporting API with server-side filters, site timezone and pagination; person/day attendance, polygon durations, camera/zone aggregates. `/presence` keeps ~10 minutes, not daily history. Separate live and uploaded sources; current uploads are not durable report jobs. |
| Enroll from a track; optional encrypted templates | Authenticated, authorized people/photo access and multi-angle management. The bridge has no login; hiding controls in the browser is not authorization. Do not expose the bridge to untrusted users. |

Every report needs loading, no matches, missing history and retryable error states. Where a required API is absent, show **Reporting unavailable**, not empty counts. Keep table headings, keyboard focus, selection and status text available without relying on color.

**Acceptance examples**

1. If the last frame of the second contains two known employees and one unmatched face, show **Known 2 · Unknown 1** even if four unknown faces appeared earlier in that second. E1 matched in two cameras' sampled frames counts once in the system Known block. If all feeds stop, show **No data**, not zero.
2. Filtering for camera Gate and Today shows a stats table and opens no video. Choosing Gate from **Cameras** opens its feed. Returning from a person detail restores the search filters.
3. With no attendance roles, a 09:05 sighting is **First seen**, not entry. With Entry configured, a 09:05 lobby sighting and 09:10 entry sighting yield **First entry sighting 09:10**. No exit observation yields `—` when Exit is configured.
4. Gate/1 and Lobby/1 remain distinct polygons. Saving a second Gate polygon preserves the first; cancelling leaves both the service and other viewers unchanged.
5. A stay spanning local midnight contributes only its overlap to each day. An unavailable reporting service, a day with no matches, and a live camera with zero faces have visibly different states.
6. In standing mode upload submission is disabled. An interactive enrollment connection can receive frame results while a playback-only viewer receives none; neither changes `/presence`.

## Inferred decisions (not specified in the wireframes)

- Use People / Cameras / Zones as search modes, retain filters on Back, default to Today in a configured site timezone, and keep live totals visibly separate from historical results.
- Treat one second as a refresh cadence, not an accumulation window. Count the people in the sampled frames; do not claim unknown identities are deduplicated across cameras.
- Fall back per attendance role, not per missing observation; keep free-form tags separate from the reserved role. Use per-camera polygon keys even when user-visible names match.
- Treat blank space and handwritten strokes as sketch notation, not required styling. Use responsive layout, text status badges and accessible controls; limit live subscriptions to visible feeds.
- Use live-track enrollment and temporary upload playback where supported. Show explicit unavailable states for missing historical/photo/metadata capabilities instead of inventing endpoints or silently substituting demo data.
