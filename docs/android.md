# Android

A game that `scripts/port.sh` translated can also be built as an Android app (an APK) for a phone or tablet. The app is the
same window runner as `ps2run` on the PC (`host/main.cpp`, `host/window.cpp`, ...), started by SDL's Java activity, with
the translated game and the runtime compiled for ARM64 by the Android NDK. Pictures go through wgpu-native's Vulkan backend.

Like `build/native-<name>/ps2run`, the APK holds the game's own code translated to C++: build it from your own disc for
your own phone, and do not share it.

## What you need

- the game ported on the PC first: `bash scripts/port.sh <name> <image> --native-only` (the Android build uses
  `generated/<name>`; the exploring runs on the PC decide which code and vector programs are compiled in)
- Android Studio's SDK with NDK 27.2.12479018 and CMake 3.22.1 (SDK Manager), and a JDK 17 or newer
- wgpu-native for Android: `sh scripts/fetch_wgpu_android.sh` (aarch64 for phones, x86_64 for the emulator)

## Build

```
cd android
./gradlew assembleRelease -Pps2Game=<name> -Pps2Title="<title>"
```

The app's icon is `games/<name>/icon.png` when there is one (for example the cover, cut to the picture; `games/` is never
committed): the build makes it square by stretching its edge rows or columns and makes an adaptive icon of it. Without it the
app has Android's plain icon.

The APK is `android/app/build/outputs/apk/release/app-release.apk`, signed with the debug key (fine for installing it
yourself; `-Pps2Keystore=... -Pps2KeyAlias=... -Pps2KeyPassword=...` signs it with your own). `-Pps2Abis=arm64-v8a,x86_64`
adds the Android emulator. The game code is always compiled optimised and with `-ffp-contract=off` (ARM always has FMA,
which would change the vector units' results: scripts/cxx.sh).

## On the phone

1. `adb install -r app-release.apk`
2. The disc image: start the app once, then either choose the image with the file picker it shows (the app keeps the
   permission), or copy it into the app's folder:
   `adb push game.iso /sdcard/Android/data/ps2native.<name>/files/<name>.iso`
3. The same folder holds the memory card (`<name>.ps2`), `keys.ini`, quick saves, reports and `log.txt`; the log also
   goes to logcat: `adb logcat -s ps2native`. Every 5 seconds a `[speed]` line gives the frames per second, and with the frame
   skip (below) how many of their pictures were shown, as `38.2 fps (14 shown)`. A new memory
   card starts formatted and empty (on every platform), so the game saves on it without asking to format it first
   (`PS2_MEMCARD_BLANK=1` gives the unformatted card of a new console card instead).

On the screen are touch controls, a PS2 controller (host/touch.cpp; the model is OpenTricky's on-screen pad): a stick appears
where the left thumb lands on the left half (pushed far it also presses the d-pad, for menus that read only that), triangle
circle cross square on the right, L1 L2 and R1 R2 in the top corners, SELECT and START at the top and beside them a button
that opens the quick menu (save, load, look; a tap on an entry chooses it, a tap beside them goes back). Every press lasts at
least 2 frames of the game, so that a tap shorter than a frame still reaches it, and no longer (THPS4 repeats a held direction
in its menus and ollies when cross is let go). A game controller (Bluetooth or USB, any controller SDL knows) or a
keyboard (`keys.ini`) works too; the touch controls hide while one is used and come back at the next touch. On a computer
`PS2_TOUCH=1` shows them, with the left mouse button as the finger.

A DualSense (PS5) or DualShock 4 works as the PS2 controller it looks like: cross, circle, square and triangle where they are,
L2 and R2 pressed as far as the trigger is, Create/Share as Select, the PS button opens the quick menu, and the game's rumble
goes to it. Its light bar is blue in port 1 and red in port 2, and on a computer (where SDL's HIDAPI driver runs it, Bluetooth
included) a press on the touchpad is Select as well. Android makes the touchpad a mouse pointer; the app ignores its presses, so
they do not press the on-screen buttons.

The app asks for the screen's fastest refresh (GameActivity.java): a PAL game's 50 pictures a second on a 60 Hz screen show
every fifth picture twice as long, ten jerks a second; at 120 Hz they stay 17 or 25 ms. `PS2_REFRESH=60` asks for 60 Hz instead.

The picture look starts as "sharp" on Android: a cubic (Catmull-Rom) enlargement that keeps text and edges crisp without the
blocky pixels of "crisp". On a phone it enlarges from a texture the picture is copied into first, with the graphics chip's own
bilinear lookups (`PS2_BLIT_FAST=0` turns that off): 2.5 to 3 ms a picture on a Mali-G68 at 2340x1080, against 1.5 for crisp and
22 to 27 ms for the same look read pixel by pixel. The looks with smoothed edges still cost it 4.5 ms or more a picture. A
keys.ini written by an older build keeps the look it names (`look = crisp`); F2 or the quick menu changes it.

A phone's graphics chip is usually what limits a game here, so on Android the frame skip is on (`PS2_FRAMESKIP=0` turns it
off, `PS2_FRAMESKIP=1` turns it on elsewhere; runtime/src/gs/gs.cpp): while the game is more than half a frame behind the
clock, the next picture is not drawn and not shown, at most three in a row; uploads, copies and palettes still go to graphics
memory. The game's own frames are not held up by the pictures left out. On the Galaxy A54 a THPS4 level costs the Mali-G68
about 41 ms a picture (drawing 30, texture uploads 8, which also run for the pictures left out): the game runs at 47 to 50 of
its 50 frames a second there, and 12 to 17 pictures a second are shown. An Arm Mali draws in tiles of 4 x 4 pixels instead of
8 x 8 (gpu.cpp; `PS2_TILE` sets it). `PS2_PRESENT_LOG=1` writes a `[waits]` line every 60 frames with what the emulation thread
waited for (the window thread, the sound, the vector unit thread).

For tests, the launcher takes extras: `args` (more options) and `env` (PS2_ variables), for example
`adb shell "am start -n ps2native.<name>/ps2native.app.LauncherActivity -e env 'PS2_SCALE=2'"`.

## Profiling

The app is `profileable` (AndroidManifest.xml), so the phone's own sampler sees the release build over adb, without root:

```
adb shell "simpleperf record --app ps2native.<name> -f 2000 --duration 20 -o /data/local/tmp/perf.data"
adb pull /data/local/tmp/perf.data
python <ndk>/simpleperf/binary_cache_builder.py -i perf.data -lib <dir with the unstripped libmain.so>
<ndk>/simpleperf/bin/<host>/simpleperf report -i perf.data --symfs binary_cache --sort comm,symbol
```

The unstripped library is `android/app/build/intermediates/cxx/Release/*/obj/arm64-v8a/libmain.so`; `--sort vaddr_in_file` with
`llvm-addr2line -i` on it finds the hot lines of the translated code. In THPS4 that showed the game waiting for a flag in
a loop of a few instructions for two thirds of the emulation thread, which the waiting-loop skip now passes over
(runtime/src/hw.cpp, spin_turn).

## What is different from the PC

- No compiler on the phone: code or vector programs the PC build did not see are not translated while playing. Vector
  programs run in the interpreter; game code the build does not have stops the game, as in the browser build. Let the
  exploring runs on the PC go far, or play on the PC first and port again (`--no-explore`), before building the APK.
- When the app goes to the background Android takes the window away; SDL pauses the app, and on return the picture goes
  to the new window (`ps2::detach_window`, host/window.cpp).
- The Android emulator's Vulkan driver (gfxstream, `vulkan.ranchu.so`) crashes on the first GS work. In the emulator use
  the software renderer: `-e env 'PS2_GS=cpu PS2_SDL_RENDERER=1'`.
