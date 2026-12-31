# Security Policy

## Reporting a Vulnerability

Please do **not** disclose security vulnerabilities publicly in standard GitHub Issues.

To report a suspected vulnerability privately, please use one of the following channels:

- **GitHub Security Advisory:** [Open a private advisory](https://github.com/Retholtz/Soleneth/security/advisories/new)
- **Email:** support@soleneth.com

Please include as much helpful detail as possible—such as the affected version, steps to reproduce, and potential impact—so the issue can be investigated and addressed promptly.

## Binary Integrity & Verification

Official Soleneth Windows installers and release archives are distributed exclusively through [GitHub Releases](https://github.com/Retholtz/Soleneth/releases), accompanied by published **SHA-256** checksums and **VirusTotal** scan links.

<<<<<<< HEAD
Soleneth's Windows binaries are built for transparent open-source distribution, with Authenticode code signing via Certum Open Source is in progress for official releases.
=======
Soleneth's Windows binaries are built for transparent open-source distribution, with Authenticode code signing provided via **Certum Open Source**.
>>>>>>> a38af047ef6a02eb983b8697e56449e4619f9e08

You can verify a downloaded installer's checksum in PowerShell:

```powershell
Get-FileHash .\Soleneth-Setup.exe -Algorithm SHA256
```

Compare the resulting hash against the SHA-256 checksum published on the corresponding GitHub Release page before running the installer.

## Windows SmartScreen & Antivirus Notice

Newly released open-source Windows installers may trigger Microsoft Defender SmartScreen prompts or heuristic antivirus warnings until sufficient download reputation accumulates.

If you see a warning on an official release:

1. Confirm you downloaded the file from the official [GitHub Releases](https://github.com/Retholtz/Soleneth/releases) page.
2. Verify the file's **SHA-256** checksum and review the **VirusTotal** scan link published with the release.
3. Alternatively, you can inspect the source code and build Soleneth directly from source.

## Module Signing & Extension Verification

Community and game extensions/modules are cryptographically verified using **Ed25519** digital signatures and **SHA-256** integrity hashes before loading. This helps confirm that third-party modules originate from a trusted source and have not been tampered with.
