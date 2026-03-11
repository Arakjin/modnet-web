# MODNet Chromium virtual camera

This repo now uses Chromium as the primary inference host:

`physical webcam -> Chromium/WebGPU MODNet -> direct X11 window capture -> v4l2loopback`

## Primary entrypoint

```bash
chmod +x run.sh
./run.sh
```

Do not run the whole app with `sudo`. The launcher will use `sudo` only for `modprobe` if `/dev/video10` needs to be created.

`run.sh` now:

- serves the MODNet page locally
- launches Chromium in app mode with WebGPU-oriented flags
- captures the Chromium app window directly over X11
- writes that captured video into `/dev/video10`

By default Chromium now launches in kiosk mode to reduce window chrome and borders.

## Why Chromium

Standalone Chromium on this machine can initialize WebGPU, while the Qt WebEngine host could not. The native app path remains in the repo as a fallback experiment, but it is no longer the main runtime path.

## Requirements

- `chromium`
- `python3`
- `ffmpeg` with `x11grab` and `v4l2`
- `v4l2loopback`
- `xprop`
- a model file in the repo root named one of:
  `modnet.onnx`, `model.onnx`, or `modnet-webcam-portrait-matting.onnx`

## Defaults

- Output device: `/dev/video10`
- Output size: `1280x720`
- Output frame rate: `30`
- `v4l2loopback` `exclusive_caps`: `0`
- Chromium flags:
  `--ozone-platform=x11 --enable-features=Vulkan --enable-unsafe-webgpu --enable-webgpu-developer-features --ignore-gpu-blocklist`

Override defaults with environment variables:

```bash
VIDEO_NR=12 WIDTH=1920 HEIGHT=1080 FPS=60 ./run.sh
```

If OBS or another app does better with exclusive caps on your setup:

```bash
EXCLUSIVE_CAPS=1 ./run.sh
```

To force a specific model file:

```bash
MODEL_FILE=model.onnx ./run.sh
```

To override Chromium flags completely:

```bash
CHROMIUM_FLAGS="--ozone-platform=x11 --enable-features=Vulkan --enable-unsafe-webgpu" ./run.sh
```

To switch window style for debugging:

```bash
WINDOW_MODE=app ./run.sh
WINDOW_MODE=fullscreen ./run.sh
```

## Camera selection

The page still contains the in-browser camera selector. If you need to pick a non-default webcam interactively, launch with controls visible:

```bash
SHOW_CONTROLS=1 SHOW_STATUS=1 ./run.sh
```

Use the Chromium page UI to pick the input camera, then hide/restart without controls for a clean capture window if needed.

## GUI launch on KDE Plasma

You can install the desktop launcher and run it from the app menu or KRunner:

```bash
chmod +x install-desktop-entry.sh
./install-desktop-entry.sh
```

That installs [`modnet-native-camera.desktop`](/home/panu/projects/modnet-web/modnet-native-camera.desktop) into `~/.local/share/applications/`.

## Notes

- This path intentionally forces Chromium onto X11/XWayland so the host can capture the app window directly without using the screencast portal.
- Because capture is done from a real window, Chromium cannot be fully hidden/background-only in this design.
- If `/dev/video10` does not exist yet, the launcher tries to load `v4l2loopback` with `modprobe`. That may trigger `sudo`.
- OBS and other apps can consume the V4L2 device directly.
- The old portal-based bridge remains in the repo as fallback tooling, but it is no longer the primary path.
