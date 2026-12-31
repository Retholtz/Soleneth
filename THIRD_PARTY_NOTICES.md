# Third-Party Notices

Soleneth incorporates, bundles, or depends on third-party software and components. Each component remains the property of its respective owner and is governed by its own license terms.

## Bundled Installer Prerequisites

The following prerequisites are bundled unmodified in the Soleneth Windows installer with their original vendor digital signatures intact:

- **Microsoft Edge WebView2 Runtime** (Microsoft Corporation) — Evergreen Bootstrapper bundled unmodified with its original Microsoft Authenticode signature. Subject to the Microsoft Edge WebView2 Runtime license terms.
- **Microsoft Visual C++ Redistributable (x64)** (Microsoft Corporation) — bundled unmodified with its original Microsoft Authenticode signature. Subject to the Microsoft Visual C++ Redistributable license terms.
- **ViGEmBus v1.22.0** (Nefarius Software Solutions e.U., BSD-3-Clause) — virtual gamepad driver bundled unmodified with its original vendor signature. Source and licensing: [nefarius/ViGEmBus](https://github.com/nefarius/ViGEmBus).

## Bundled Third-Party Runtime Tool

- **Intel PresentMon** (Intel Corporation, MIT License) — bundled unmodified at `assets/bin/PresentMon.exe` with its original Intel Corporation Authenticode signature for real-time frame-time and FPS telemetry. Source and licensing: [GameTechDev/PresentMon](https://github.com/GameTechDev/PresentMon).

## Python Runtime Dependencies

All Python runtime dependencies used by Soleneth remain the property of their respective authors and are governed by their respective open-source licenses as declared in [`requirements.txt`](./requirements.txt) (and `pyproject.toml`, if applicable).

---

## Full License Texts for Bundled Open-Source Binaries

### ViGEmBus (BSD 3-Clause License)

```text
BSD 3-Clause License

Copyright (c) 2016-2020, Nefarius Software Solutions e.U.
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### Intel PresentMon (MIT License)

```text
Copyright (C) 2017-2024 Intel Corporation

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```
