---
title: Installation
description: Download Terrano for Windows or Linux, or run it from source, with optional GPU acceleration.
---

## Download (recommended)

Terrano ships as a standalone program: no Python or other installs needed.

1. Download the zip for your system from the releases page:
   - `terrano-windows.zip` for Windows 10 / 11 (64-bit)
   - `terrano-linux.zip` for Linux (glibc 2.35 or newer, e.g. Ubuntu 22.04+)
2. Unzip it anywhere, for example `C:\Tools\terrano`.
3. Run `terrano.exe` (Windows) or `./terrano` (Linux).

With an NVIDIA GPU (driver 525 or newer), generation, erosion and painting run on the GPU, several times
faster than on the CPU. No CUDA install is needed: the release bundles what it uses. Without one, Terrano
runs on the CPU automatically.

:::tip
**Help → About Terrano** shows whether the GPU is in use. Start Terrano with `--no-cuda` to force the CPU.
:::

## Requirements

- A graphics card with **OpenGL 3.3** for the 3D views (any GPU from the last decade).
- 8 GB of RAM; 16 GB or more for 4 km maps at high resolution.
- **BeamNG.drive** installed, to browse its assets and to test your levels. Terrano finds the game and your
  user folder automatically; if it doesn't, set them in **Edit → Preferences**.

## Run from source

For developers, or to get the newest changes:

```sh
git clone https://github.com/chamuth/terrano.git
cd terrano
pip install -r packaging/requirements.txt          # PyQt6, vispy, numpy, scipy, pillow, moderngl
pip install cupy-cuda12x                           # optional: GPU acceleration on NVIDIA
python main.py
```

Python 3.13 is what the release builds use. Run commands from the repository root.
