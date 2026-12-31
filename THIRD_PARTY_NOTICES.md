# Third-Party Notices

Soleneth incorporates, bundles, or depends on third-party software and components. Each component remains the property of its respective owner and is governed by its own license terms.

## Bundled Installer Prerequisites

The following prerequisites are bundled unmodified in the Soleneth Windows installer with their original vendor digital signatures intact:

- **Microsoft Edge WebView2 Runtime** (Microsoft Corporation) — Evergreen Bootstrapper bundled unmodified with its original Microsoft Authenticode signature. Subject to the Microsoft Edge WebView2 Runtime license terms.
- **Microsoft Visual C++ Redistributable (x64)** (Microsoft Corporation) — bundled unmodified with its original Microsoft Authenticode signature. Subject to the Microsoft Visual C++ Redistributable license terms.
- **ViGEmBus v1.22.0** (Nefarius Software Solutions e.U., BSD-3-Clause / MIT) — optional virtual gamepad driver bundled unmodified with its original vendor signature. Source and licensing: [nefarius/ViGEmBus](https://github.com/nefarius/ViGEmBus).

## Bundled Third-Party Runtime Tool

- **Intel PresentMon** (Intel Corporation, MIT License) — bundled unmodified at `assets/bin/PresentMon.exe` with its original Intel Corporation Authenticode signature for real-time frame-time and FPS telemetry.

## Python Runtime Dependencies

All Python runtime dependencies used by Soleneth remain the property of their respective authors and are governed by their respective open-source licenses as declared in [`requirements.txt`](./requirements.txt) (and `pyproject.toml`, if applicable).
