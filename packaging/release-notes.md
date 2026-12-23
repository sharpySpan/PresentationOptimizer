Back-to-back presentations without the set-up time: one folder, put the files in order, press Start.

## Download

| Computer | File |
|---|---|
| Mac with Apple chip (M1 and newer), macOS 12+ | `Showrunner-macOS-AppleSilicon.dmg` |
| Mac with Intel chip, macOS 12+ | `Showrunner-macOS-Intel.dmg` |
| Windows 10/11 (no admin rights needed) | `Showrunner-Windows-Setup.exe` |
| Linux (Intel/AMD) | `Showrunner-linux-x86_64.tar.gz` → unpack, run `./install.sh` |
| Linux on ARM (Ubuntu 24.04 or newer) | `Showrunner-linux-aarch64.tar.gz` → unpack, run `./install.sh` |

**First launch.** The app isn't signed by Apple or Microsoft yet:
- **Mac:** open it once; when macOS refuses, go to **System Settings → Privacy & Security** and click **Open Anyway** (older macOS: right-click the app → **Open**).
- **Windows:** SmartScreen → **More info** → **Run anyway**.

**Nothing to set up.** Install, open, and put the presentations in *Documents → Showrunner Presentations* (or drag them onto the list). If the computer has no PowerPoint or Keynote, Showrunner downloads the free LibreOffice converter by itself the first time it starts (~350 MB, one time only, no admin rights needed).

## New in 1.4.0
- **Animations play.** Builds from PowerPoint, and from Keynote on a Mac: appear, fade, fly in, wipe, zoom, spin, motion paths, bullet by bullet, and exits. → plays the next one, ← undoes it, and the console shows what comes next. Slide transitions play too; the special ones (Morph, Magic Move) become a fade.
- **A playing video no longer covers what lies on top of it.** Titles, pictures and stickers over a video stay over it.
- **Keystone.** Beamer at an angle? Drag the four corners until the picture is straight, before or during the show. Remembered per beamer.
- **Fonts.** Missing fonts are downloaded from Google Fonts by themselves, plus about 65 popular ones in the background for days without internet. Fonts that aren't free get the closest free look-alike.
- **Figma.** *Add link…* opens Figma and Google Slides links straight in presentation view, .fig and .deck files say what to export, and PDFs with pages of different sizes fit the screen.
- One damaged picture in a deck no longer switches off the font and text corrections for the whole deck.
- Decks are prepared again once after updating.

## New in 1.3.7
- Videos filmed upright on a phone now play upright. On Windows they played sideways and stretched as soon as they started, because the phone only marks such a video as "turn 90°" and that mark was ignored. These videos are now turned during preparation. Decks are prepared again once after updating.

## New in 1.3.6
- Videos cropped in PowerPoint now play cropped: only the part inside the crop shows, filling the video's frame. Before, the whole uncropped video was squeezed into the frame. Rotated and flipped videos and GIFs play turned and flipped, and nothing hangs over the edge of the slide any more. Decks are prepared again once after updating.
- Fixed a rare freeze when a show started while a presentation was still being prepared (seen on Linux).

## New in 1.3.4
- Titles from Canva no longer break in the middle of a word ("Projectio / ns") when LibreOffice prepares the slides. Canva's embedded fonts are now used (they were replaced by a wider stand-in), and text boxes get a little room for LibreOffice's slightly wider letter spacing. Decks are prepared again once after updating.
- Fonts that are neither in the file nor on this computer are now named in the deck's warnings (they are drawn in a stand-in font, so text can look different or wrap).
- Windows: the LibreOffice that Showrunner downloads now finds its own fonts (Carlito, Caladea, Liberation, DejaVu, ...), so decks in Calibri, Cambria, Arial or Times keep their exact line breaks even where those fonts are missing.

## New in 1.3.3
- → now starts every video set to *When Clicked On*, one by one, also muted ones. In 1.3.0/1.3.1 muted videos were skipped, so on some slides → started the videos and on others it went straight to the next slide.

## New in 1.3.1
- **Fixed: the show could freeze** (seen on macOS, possible everywhere) when the slide changed while a video or sound had just jumped (a trimmed start, a loop). Media control now never waits on Qt's media threads while Python is busy.
- Videos that keep playing across slides no longer risk locking up on macOS.
- 1.3.0 was never published; everything below is new in this release too.

## New in 1.3.0
**Videos and sound play the way the presentation was set up in PowerPoint**
- Volume and mute per video: muted videos (Canva exports mute most of them) stay silent instead of being levelled up to full loudness.
- Start: *Automatically* (with its delay), *On Click* (in the animation order, with → or the clicker) and *When Clicked On* (with → as well, or by clicking the video on the beamer).
- Loop until Stopped, Play Across Slides (background music), Hide While Not Playing, Play Full Screen, Trim, Fade In / Fade Out.
- Slides set to advance by themselves (Transitions → After, recorded narrations) do so; the last slide waits for the presenter.
- The console marks muted 🔇, looping 🔁 and still-playing-from-an-earlier-slide ↪ clips.
- Online videos (YouTube) get a clear warning while preparing: download the video and insert the file instead.

## New in 1.2.2
**Screens - beamer and laptop**
- Mirroring is recognised for what it is: "EPSON PJ shows the same picture as this computer", with the
  one-click switch to *Extend* (Windows asks the display system directly; works on Linux too)
- The laptop's own screen is found by asking Windows/macOS, not by guessing from its name (fixes e.g.
  a Dutch Mac), and the list shows how each screen is connected and its real resolution: "EPSON PJ (1920×1080, HDMI)"
- During a show, by themselves: beamer switched from mirror to extend (the console appears), cable pulled
  and plugged back in, resolution or arrangement changed, beamer made the main screen - the slides go back
  to the beamer you picked and never cover the console
- Sharp slides on a 4K TV / 200% scaling, also when moved between screens
- The console and the set-up window fit small (1366×768) laptop screens: long file names wrap, the
  settings scroll and the Start button always stays in view

## New in 1.2.1
- Choosing the beamer: screens get clear names (laptop screen / extra screen), *Identify screens* shows a big
  number on each one, *Swap* flips beamer and console, and picking the same screen twice is no longer possible
- Beamer mirroring the laptop (only one screen found): Showrunner says so and switches to *Extend* with one click
  (Windows) or opens the display settings (Mac); starting a show on one screen asks first
- The console now defaults to the laptop's own screen, even when Windows made the beamer the main screen
- Linux: the converter download tries other mirrors when one fails

## New in 1.2.0
**Fixes**
- "No such file or directory … pymupdf/layout/…" when preparing presentations in the installed app
- Files still being copied into the folder (USB stick, network) are prepared once the copy has finished
- A file replaced during preparation is prepared again; an outdated `Name.pdf` next to a newer `Name.pptx` is no longer shown
- A broken or missing video/sound in a deck no longer makes the whole talk unplayable
- PowerPoint can't hang Showrunner anymore (hidden activation/repair dialogs, password-protected decks)
- If PowerPoint/Keynote is installed but can't convert, LibreOffice is fetched as a backup
- iPhone (HEVC) and other video formats are converted to H.264, so they play on every computer
- The converter download uses the computer's own certificates and proxy (works on school networks)
- The show never freezes while a late file is being prepared; press S to skip it meanwhile
- Beamer unplugged or plugged in mid-show: the windows move to the right screens
- Runs on macOS 12 and newer (was 14); Windows installs without admin rights
- Quitting while converting no longer crashes; unexpected errors show a message and go to `showrunner.log`

**New**
- Animated GIFs play on the slide (every PDF export freezes them)
- Preparing is about 3× faster: several presentations are converted at once
- Linux on ARM; every installer is started and self-tested before it's published

## What it does
- Zero set-up: watched folder, slide converter fetched automatically, screens picked automatically
- `Name.pptx` + `Name.pdf`: the PDF is shown (looks exactly like the original), notes and sound come from the .pptx
- Setup screen with a preview of every file; order by drag, name, date or random
- Beamer shows the slides; the monitor shows a console with speaker notes, next slide, timer and running order
- All audio and video levelled to the same loudness, master volume 0–200%, **Alt+S** to mute
- Arrow keys and presentation clickers work in both windows
