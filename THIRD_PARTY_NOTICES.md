# Third-party notices

Terrano is licensed under the GNU General Public License v3.0 (see `LICENSE`). The release builds bundle the libraries below, each under its own licence; the full licence texts are available from each project's home page.

| Component | Version | Licence | Home page |
|---|---|---|---|
| PyQt6 | 6.10.2 | GPL-3.0 | https://www.riverbankcomputing.com/software/pyqt/ |
| Qt 6 (PyQt6-Qt6) | 6.10.2 | LGPL-3.0 | https://www.qt.io/ |
| PyQt6-sip | 13.11.0 | BSD-2-Clause | https://www.riverbankcomputing.com/software/sip/ |
| VisPy | 0.16.1 | BSD-3-Clause | https://vispy.org/ |
| NumPy | 2.4.2 | BSD-3-Clause (and bundled 0BSD, MIT, Zlib, CC0-1.0 parts) | https://numpy.org/ |
| SciPy | 1.17.0 | BSD-3-Clause (and bundled parts under their own licences) | https://scipy.org/ |
| Pillow | 12.1.0 | MIT-CMU (HPND) | https://python-pillow.org/ |
| ModernGL | 5.13.0 | MIT | https://github.com/moderngl/moderngl |
| glcontext | 3.1.0 | MIT | https://github.com/moderngl/glcontext |
| CuPy (GPU builds) | 13.6.0 | MIT | https://cupy.dev/ |
| fastrlock (GPU builds) | 0.8.3 | MIT | https://github.com/scoder/fastrlock |
| NVIDIA CUDA runtime and NVRTC (GPU builds) | 12.9 | NVIDIA CUDA Toolkit EULA (redistributable components) | https://docs.nvidia.com/cuda/eula/ |
| Python runtime | 3.13 | PSF License | https://www.python.org/ |

The executables are built with [PyInstaller](https://pyinstaller.org/), whose bootloader (the `terrano` executable itself) is GPL-2.0-or-later with an exception that allows distributing it with programs under any licence.

## GT7 tone mapping

`src/preview/post.py` contains a port of Polyphony Digital's GT7 tone mapping sample (`gt7_tone_mapping.cpp`, version 1.0, 2025-08-10, from the SIGGRAPH 2025 course "Physically Based Shading in Theory and Practice"):

```
MIT License

Copyright (c) 2025 Polyphony Digital Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES
OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## BeamNG.drive

Terrano reads and exports content for BeamNG.drive but contains none of its assets. Models, textures and materials named by the nodes and examples are loaded from the user's own BeamNG.drive installation. BeamNG.drive is a trademark of BeamNG GmbH; Terrano is not affiliated with or endorsed by BeamNG GmbH.
