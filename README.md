# Soleneth

Soleneth is a Windows voice-first desktop assistant, video game co-pilot, project research workspace, and tabletop RPG Game Master — currently in **Alpha**.

**Maintainer / Author:** Michael T. Retholtz (Mike) — [soleneth.com](https://soleneth.com)

## Download & Verification

Download the latest Windows installer (`Soleneth-Setup.exe`) from the [GitHub Releases](https://github.com/Retholtz/Soleneth/releases/tag/Installer) page — or use the [direct download link](https://github.com/Retholtz/Soleneth/releases/download/Installer/Soleneth-Setup.exe). Each release includes its matching **SHA-256 checksum** and a **live VirusTotal scan link** right alongside the download. For verification instructions and security details, see [SECURITY.md](./SECURITY.md).

- The direct installer link is a versionless permalink and is updated as needed.
- The installer bundles the required prerequisites (**Microsoft Edge WebView2 Runtime**, **Microsoft Visual C++ Redistributable (x64)**, and **ViGEmBus**).
- On launch, a popup displays the newest version and will download and install updates automatically if confirmed.

## Getting Started

Once installed, visit [Google AI Studio API Keys](https://aistudio.google.com/api-keys) to create an API key. After your API key is created and funded, enter it in Soleneth's **Settings** and the program is ready to go.

## Manual Prerequisites (Portable `.zip` / Alternate Install)

If the setup file is not working or if you prefer to run the portable `.zip` archive, install the following prerequisites:

- [ ] **Microsoft Edge WebView2 Evergreen Bootstrapper** (~2 MB) — [Download from Microsoft](https://go.microsoft.com/fwlink/p/?LinkId=2124703)
- [ ] **Microsoft Visual C++ Redistributable (v14 / 2015–2022+, x64)** (`vc_redist.x64.exe`) — [Download from Microsoft](https://aka.ms/vc14/vc_redist.x64.exe)
- [ ] **ViGEmBus Driver (v1.22.0)** (`ViGEmBus_1.22.0_x64_x86_arm64.exe`) — [Download from nefarius/ViGEmBus Releases](https://github.com/nefarius/ViGEmBus/releases/download/v1.22.0/ViGEmBus_1.22.0_x64_x86_arm64.exe)

## Security & Third-Party Notices

- Vulnerability reporting, checksum verification, SmartScreen guidance, and module signing details: [`SECURITY.md`](./SECURITY.md)
- Bundled prerequisites, third-party runtime tools, and open-source dependency notices: [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md)

## License

Soleneth is free, non-commercial open-source software released under the MIT License. See [`LICENSE`](./LICENSE) for the full license text.
