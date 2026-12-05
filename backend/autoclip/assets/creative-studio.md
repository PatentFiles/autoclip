# AutoClip Creative Studio

Open **New project**. The workspace tabs keep their current inputs as you switch between them. Use the left and right arrow keys when the tab row has keyboard focus.

## Clips

Upload a file or use a saved source. Set **Find highlights by** to **Dialogue and transcript** for interviews or **Visual action and scene changes** for a performance, sports footage, gameplay, or a scene with no dialogue. Visual analysis uses scene boundaries and motion. Switch **Add captions to clips** off for clean video. A new visual project with captions off skips speech transcription. For an existing spoken clip, changing the caption style to **None** preserves its words for later edits.

## Podcast

Start a session and add the camera and mic recordings. The primary recording sets the episode time range. Assign each isolated microphone to the camera showing that speaker. Use **Shared mix** for one room mic and choose the primary camera or timed angle changes. Camera scratch audio helps align separate recordings. Enter a start offset in seconds for a silent camera or an ambiguous recording. A positive offset means the track started after the primary recording.

Choose the silence and camera-cut settings, then render. Play the finished video, download it, or use it as the source of a highlights project. Audio-only sessions export an M4A and an audio-only timeline. The OpenTimelineIO file contains the edit decisions and references the local source recordings. Keep the originals alongside the edit if you take it to another workstation.

## Scene animation

Open **New project ? Scene animation ? Generate animation**. Upload a source or select a scene already in the library. Choose your time range, style, and model. Describe the characters, materials, colors and setting you want to see. Wan VACE samples new video frames using the source movement as a visual guide. A new performance, character design, or small prop can differ from the source. The final edit uses the source soundtrack. The separate **Frame effects** tool applies a local effect to the existing video.

**Render setup** shows the GPU, its memory, and what each model requires. Install current ComfyUI and start it on this machine on port 8188. Pick the existing ComfyUI models folder in AutoClip to download a verified model bundle. Model weights are optional, can be large, and are shared between workflows. The app offers direct file links and checks named nodes and weights before rendering.

Wan2.1 T2V 1.3B's reference workflow uses 8.19 GB VRAM. ComfyUI's native offloaded Wan2.2 5B workflow targets 8 GB; Wan's upstream 5B example uses 24 GB. VACE has no published universal VRAM threshold. Resolution, shot length, precision, free memory, and offloading determine whether a render fits. The model download size shown in AutoClip is disk space.

**Higgsfield** is an optional paid engine. Create API credentials at https://open.higgsfield.ai/api-keys and save the ID and secret on this computer. Selecting cloud video edits sends only the muted selected footage and prompt. Your original audio is mixed locally. Review the estimated USD cost before confirming. Available credits and provider model access are checked upon submission. A canceled remote request can already have incurred charges. Check the Higgsfield request dashboard if an acknowledgement is interrupted.

## Music video

Open **New project ? Music video**. Bring in a song, choose a look and framing, and describe the artist, location and visual concept. Creating a storyboard runs locally, including beat and section analysis. Review the shot timing and edit prompts before generation. Try a shot first to judge the look. The renderer creates new video for each shot and assembles the finished soundtrack and picture at 24 fps. Completed shots can be reused when rendering resumes. Download the finished MP4 or save it to the clip library. The cloud text-to-video engine receives the shot descriptions. The song stays on this computer.

## Thumbnails

Open **Thumbnails**, select a suggested frame or scrub to an exact moment, then choose an original or styled picture and add an optional headline. Export the JPEG and choose it as cover artwork when preparing a release.

## Duplicate review

Open **Clip library → Duplicate review** and choose **Scan vault**. While the app is running it also checks periodically. A match can come from identical exported bytes, a shared source and time range, or similar frames across the clip. Open either card to view it in the editor. **Keep both** remembers the decision for those versions. Upload previews include known matches. Channel Monitoring holds a matched clip at a destination that already has the other version queued or delivered. Deliberate cross-posts can still be prepared in the upload queue.

## Campaign applications and reminders

In **Clipping campaigns**, save the marketplace brief and indicate if it requires an application. **Manage applications** stores answers and status for each eligible publishing account. Copy your answers, apply on the linked marketplace and record the creator’s decision. AutoClip checks approval again immediately before delivery. If approval changed, the queue holds the post. After correcting the record, use **Release approved delivery** to put it back in the queue.

For an unsubmitted public post, confirm its actual publication time to see its submission deadline. Synchronous publication receipts can supply an estimated start. With AutoClip open, a banner shows approaching deadlines for the active profile, and **Enable desktop reminders** can show browser notifications. Submitting a public link and earning a reward both take place on the marketplace. Record the submission in AutoClip to clear its reminder.
