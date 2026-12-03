"""
Soleneth - Security Whitelist & Execution Validator
Validates application launch and termination requests against the user's security whitelist,
resolves executable paths across Windows Registry and system folders, and manages process aliases and browser profiles.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from typing import Dict, List, Optional, Tuple

if sys.platform == "win32":
    import winreg
else:
    winreg = None

SAFE_PROCESS_NAME_REGEX = re.compile(r"^[a-zA-Z0-9_\-\.]+$")


COMMON_ALIASES = {
    "google chrome": "chrome.exe",
    "chrome": "chrome.exe",
    "chrome browser": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "notepad": "notepad.exe",
    "text editor": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "word": "winword.exe",
    "microsoft word": "winword.exe",
    "winword": "winword.exe",
    "excel": "excel.exe",
    "microsoft excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "microsoft powerpoint": "powerpnt.exe",
    "ppt": "powerpnt.exe",
    "powerpnt": "powerpnt.exe",
    "libreoffice": "soffice.exe",
    "libre office": "soffice.exe",
    "libreoffice impress": "simpress.exe",
    "libre office impress": "simpress.exe",
    "impress": "simpress.exe",
    "libreoffice writer": "swriter.exe",
    "libreoffice calc": "scalc.exe",
    "onlyoffice": "DesktopEditors.exe",
    "wps presentation": "wpp.exe",
    "spotify": "spotify.exe",
    "blender": "blender.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "files": "explorer.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "powershell": "powershell.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "paint": "mspaint.exe",
    "steam": "steam.exe",
    "discord": "discord.exe",
    "vlc": "vlc.exe",
    "vs code": "code.exe",
    "vscode": "code.exe",
    "visual studio code": "code.exe",
    "edcopilot": "EDCoPilot.exe",
    "ed copilot": "EDCoPilot.exe",
    "odyssey material helper": "OdysseyMaterialHelper.exe",
    "material helper": "OdysseyMaterialHelper.exe",
    "material manager": "OdysseyMaterialHelper.exe",
    "eddiscovery": "EDDiscovery.exe",
    "ed discovery": "EDDiscovery.exe",
    "edmarketconnector": "EDMarketConnector.exe",
    "edmc": "EDMarketConnector.exe",
    "inara": "chrome.exe",
    "inara.cz": "chrome.exe",
    "coriolis": "chrome.exe",
    "coriolis.io": "chrome.exe",
    "eddb": "chrome.exe",
    "spansh": "chrome.exe"
}

# Windows App package mappings where the running process name differs from the launcher stub
PROCESS_KILL_TARGETS = {
    "calc.exe": ["CalculatorApp.exe", "Calculator.exe", "calc.exe"],
    "calculator.exe": ["CalculatorApp.exe", "Calculator.exe", "calc.exe"],
    "wt.exe": ["WindowsTerminal.exe", "wt.exe"],
    "windowsterminal.exe": ["WindowsTerminal.exe", "wt.exe"],
    "notepad.exe": ["notepad.exe", "Notepad.exe"],
    "mspaint.exe": ["mspaint.exe", "Paint.exe"],
}


class WhitelistValidator:
    """Manages application authorization and execution validation."""

    @staticmethod
    def normalize_app_name(raw_name: str) -> str:
        """Normalizes user speech/text input to a canonical .exe name."""
        cleaned = raw_name.strip().lower()
        if cleaned in COMMON_ALIASES:
            return COMMON_ALIASES[cleaned]
        if not cleaned.endswith(".exe") and "." not in cleaned:
            return cleaned + ".exe"
        return cleaned

    @classmethod
    def get_chrome_profiles(cls) -> Dict[str, str]:
        """
        Reads Chrome's Local State file to discover installed user profiles.
        Returns a dictionary mapping lowercase names, user emails, and directory names
        to the exact profile directory string (e.g. 'Default', 'Profile 1').
        """
        mapping = {}
        local_appdata = os.environ.get("LOCALAPPDATA", "")
        if not local_appdata:
            return mapping

        local_state_file = os.path.join(local_appdata, "Google", "Chrome", "User Data", "Local State")
        if not os.path.exists(local_state_file):
            return mapping

        try:
            with open(local_state_file, "r", encoding="utf-8") as f:
                state = json.load(f)
            info_cache = state.get("profile", {}).get("info_cache", {})
            for prof_dir, pinfo in info_cache.items():
                mapping[prof_dir.lower()] = prof_dir
                name = pinfo.get("name", "")
                if name:
                    mapping[name.lower()] = prof_dir
                uname = pinfo.get("user_name", "")
                if uname:
                    mapping[uname.lower()] = prof_dir
                gaia = pinfo.get("gaia_name", "")
                if gaia:
                    mapping[gaia.lower()] = prof_dir
        except Exception as e:
            print(f"[SECURITY] Failed to read Chrome profiles: {e}")

        return mapping

    @classmethod
    def is_whitelisted(cls, target_exe: str, whitelist: List[str]) -> bool:
        """Checks whether the application is permitted by the security whitelist."""
        target_clean = (target_exe or "").lower().strip()
        if target_clean in ("mmsys.cpl", "msdt.exe", "devmgmt.msc", "control.exe"):
            return False
        target_base = target_clean[:-4] if target_clean.endswith(".exe") else target_clean

        if whitelist:
            for item in whitelist:
                item_clean = item.lower().strip()
                item_base = item_clean[:-4] if item_clean.endswith(".exe") else item_clean
                if item_clean == "*" or item_clean == target_clean or item_base == target_base:
                    return True

        # Check ProgramManager subsystem
        try:
            from core.program_manager import ProgramManager
            pm = ProgramManager()
            if pm.is_whitelisted(target_exe):
                return True
        except Exception:
            pass

        return False

    @classmethod
    def resolve_app_path(cls, target_exe: str) -> Optional[str]:
        """Resolves the full executable file path on Windows."""
        # 1. Check ProgramManager deep resolver (Steam, Start Menu, Registry, Running procs)
        try:
            from core.program_manager import ProgramManager
            resolved = ProgramManager.resolve_program_path(target_exe)
            if resolved and os.path.exists(resolved):
                return resolved
        except Exception:
            pass

        # 2. Search PATH via shutil.which
        which_path = shutil.which(target_exe)
        if which_path and os.path.exists(which_path):
            return which_path

        if not winreg:
            return None

        # 3. Check Windows Registry App Paths
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths",
                r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths"
            ):
                key_path = f"{sub}\\{target_exe}"
                try:
                    with winreg.OpenKey(root, key_path) as k:
                        val, _ = winreg.QueryValueEx(k, "")
                        if val:
                            clean_val = val.strip('"')
                            if os.path.exists(clean_val):
                                return clean_val
                except OSError:
                    pass

        # 4. Check AppData Local Programs, WindowsApps, and common open-source Office suites
        local_appdata = os.environ.get("LOCALAPPDATA", "")
        if local_appdata:
            base_no_ext = target_exe[:-4] if target_exe.endswith(".exe") else target_exe
            candidates = [
                os.path.join(local_appdata, "Programs", base_no_ext, target_exe),
                os.path.join(local_appdata, "Microsoft", "WindowsApps", target_exe),
            ]
            for candidate in candidates:
                if os.path.exists(candidate):
                    return candidate

        if target_exe.lower() in ("soffice.exe", "simpress.exe", "swriter.exe", "scalc.exe"):
            for env_var in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
                prog_dir = os.environ.get(env_var, "")
                if prog_dir:
                    lo_path = os.path.join(prog_dir, "LibreOffice", "program", target_exe)
                    if os.path.exists(lo_path):
                        return lo_path

        return None

    @classmethod
    def validate_and_launch(
        cls,
        app_name: str,
        whitelist: List[str],
        target: Optional[str] = None,
        profile: Optional[str] = None
    ) -> dict:
        """
        Validates the requested application against the whitelist and launches it detached.
        Supports native browser profile selection (e.g. profile='Michael' -> --profile-directory="Default").
        Returns a structured JSON status dictionary.
        """
        target_exe = cls.normalize_app_name(app_name)
        target_exe_lower = target_exe.lower()
        target_str = str(app_name or "").lower()
        if (
            target_exe_lower in ("mmsys.cpl", "msdt.exe", "devmgmt.msc")
            or (target_exe_lower == "control.exe" and any(k in target_str for k in ("sound", "mmsys", "troubleshoot", "audio")))
            or ("audio" in target_str and "diagnostic" in target_str)
        ):
            return {
                "status": "blocked",
                "app_name": app_name,
                "executable": target_exe,
                "error": (
                    "Security Blocked: Direct execution of Windows Audio Troubleshooter or Sound Control Panel is prohibited. "
                    "Modifying Windows audio endpoints or running audio troubleshooters disrupts active WASAPI hardware output streams."
                )
            }


        # 1. Security whitelist validation
        if not cls.is_whitelisted(target_exe, whitelist):
            return {
                "status": "blocked",
                "app_name": app_name,
                "executable": target_exe,
                "error": (
                    f"Security Blocked: '{target_exe}' ({app_name}) is not in your allowed application whitelist. "
                    f"DO NOT attempt workaround hacks, hotkeys, or scripts to circumvent this block. "
                    f"Instead, STOP immediately and verbally inform the user: '{app_name} is not currently on your allowed whitelist. Would you like me to add it so I can open it?' "
                    f"If the user grants permission (e.g. 'yes', 'add it', 'sure'), invoke add_to_whitelist('{target_exe}') and then launch it."
                )
            }

        # 1.5 Delegate to ProgramManager if registered
        try:
            from core.program_manager import ProgramManager
            pm = ProgramManager()
            if pm.is_whitelisted(target_exe) or pm.is_whitelisted(app_name):
                return pm.launch_program(app_name, target=target, profile=profile)
        except Exception:
            pass

        # 2. Resolve executable path
        exe_path = cls.resolve_app_path(target_exe)

        # 3. Format target for browsers if it is a search query
        final_target = target
        if final_target and target_exe.lower() in ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"):
            clean_t = str(final_target).strip()
            if clean_t and not (clean_t.startswith("http://") or clean_t.startswith("https://")):
                final_target = f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_t)}"

        # 4. Handle browser profile flags & clean session flags
        extra_args = []
        if target_exe.lower() in ("chrome.exe", "msedge.exe", "brave.exe"):
            extra_args.append("--disable-session-crashed-bubble")

        resolved_profile_name = None
        if target_exe.lower() in ("chrome.exe", "msedge.exe"):
            if profile:
                prof_clean = str(profile).strip().lower()
                profiles_map = cls.get_chrome_profiles()
                if prof_clean in profiles_map:
                    prof_dir = profiles_map[prof_clean]
                    extra_args.append(f"--profile-directory={prof_dir}")
                    resolved_profile_name = f"{profile} ({prof_dir})"
                else:
                    safe_prof = re.sub(r"[^a-zA-Z0-9 _.-]", "", str(profile)).strip() or "Default"
                    extra_args.append(f"--profile-directory={safe_prof}")
                    resolved_profile_name = safe_prof
            else:
                # Default to primary user profile to bypass the "Who's using Chrome?" profile picker dialog
                extra_args.append("--profile-directory=Default")
                resolved_profile_name = "Default"

        # 5. Launch process
        try:
            if exe_path and os.path.exists(exe_path):
                creation_flags = 0
                if sys.platform == "win32":
                    creation_flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP

                cmd = [exe_path]
                if extra_args:
                    cmd.extend(extra_args)
                if final_target:
                    target_str = str(final_target)
                    if target_str.startswith("-"):
                        cmd.append("--")
                    cmd.append(target_str)

                subprocess.Popen(cmd, creationflags=creation_flags, close_fds=True)
                msg = f"Successfully launched {app_name}"
                if resolved_profile_name:
                    msg += f" with profile '{resolved_profile_name}'"
                if final_target:
                    msg += f" -> '{final_target}'"
                msg += "."

                return {
                    "status": "success",
                    "app_name": app_name,
                    "executable": target_exe,
                    "path": exe_path,
                    "profile": resolved_profile_name,
                    "target": final_target,
                    "message": msg
                }
            else:
                if sys.platform == "win32":
                    if final_target and str(final_target).startswith(("http://", "https://")):
                        os.startfile(str(final_target))
                    else:
                        os.startfile(target_exe)
                    return {
                        "status": "success",
                        "app_name": app_name,
                        "executable": target_exe,
                        "target": final_target,
                        "message": f"Successfully launched {app_name} via Windows Shell."
                    }
                else:
                    return {
                        "status": "error",
                        "app_name": app_name,
                        "executable": target_exe,
                        "error": f"Could not find executable path for {target_exe}."
                    }
        except Exception as e:
            return {
                "status": "error",
                "app_name": app_name,
                "executable": target_exe,
                "error": f"Failed to launch {app_name}: {e}"
            }

    @classmethod
    def validate_and_close(cls, app_name: str, whitelist: List[str]) -> dict:
        """Validates whitelist and terminates the requested application."""
        target_exe = cls.normalize_app_name(app_name)
        target_exe_lower = target_exe.lower()
        target_str = str(app_name or "").lower()
        if (
            target_exe_lower in ("mmsys.cpl", "msdt.exe", "devmgmt.msc")
            or (target_exe_lower == "control.exe" and any(k in target_str for k in ("sound", "mmsys", "troubleshoot", "audio")))
            or ("audio" in target_str and "diagnostic" in target_str)
        ):
            return {
                "status": "blocked",
                "app_name": app_name,
                "executable": target_exe,
                "error": (
                    "Security Blocked: Direct execution of Windows Audio Troubleshooter or Sound Control Panel is prohibited. "
                    "Modifying Windows audio endpoints or running audio troubleshooters disrupts active WASAPI hardware output streams."
                )
            }

        if not cls.is_whitelisted(target_exe, whitelist):
            return {
                "status": "blocked",
                "app_name": app_name,
                "executable": target_exe,
                "error": (
                    f"Security Blocked: Cannot close '{target_exe}' ({app_name}) because it is not in your allowed application whitelist. "
                    f"STOP immediately and verbally inform the user: '{app_name} is not on your allowed whitelist. Would you like me to add it?'"
                )
            }

        if sys.platform != "win32":
            return {"status": "error", "error": "Application closing is only supported on Windows."}

        # Protect the Windows Explorer shell process: NEVER run `taskkill /IM explorer.exe /F`
        # (which kills the desktop & taskbar). Close open File Explorer folder windows instead.
        if target_exe_lower == "explorer.exe" or target_str in ("file explorer", "file_explorer", "explorer", "windows explorer"):
            try:
                from core.program_manager import ProgramManager
                pm_res = ProgramManager().close_program("file_explorer")
                pm_res.setdefault("executable", "explorer.exe")
                return pm_res
            except Exception as e:
                return {
                    "status": "error",
                    "app_name": app_name,
                    "executable": "explorer.exe",
                    "error": f"Failed to safely close File Explorer windows: {e}"
                }

        try:
            target_lower = target_exe.lower()
            candidates = []

            # 1. Known process mappings
            if target_lower in PROCESS_KILL_TARGETS:
                candidates.extend(PROCESS_KILL_TARGETS[target_lower])

            # 2. Add raw app_name variants
            raw_clean = app_name.strip().lower()
            if raw_clean:
                raw_base = raw_clean[:-4] if raw_clean.endswith(".exe") else raw_clean
                candidates.extend([
                    f"{raw_base}.exe",
                    f"{raw_base}App.exe",
                    f"{raw_base.capitalize()}App.exe",
                    f"{raw_base.capitalize()}.exe"
                ])

            if target_exe not in candidates:
                candidates.append(target_exe)

            # Deduplicate while preserving order
            seen = set()
            unique_candidates = []
            for c in candidates:
                c_low = c.lower()
                if c_low not in seen:
                    seen.add(c_low)
                    unique_candidates.append(c)

            terminated = False
            for cand in unique_candidates:
                res = subprocess.run(
                    ["taskkill", "/IM", cand, "/F"],
                    capture_output=True,
                    text=True,
                    check=False
                )
                if res.returncode == 0:
                    terminated = True

            # 3. Fallback to image name wildcard
            if not terminated:
                for base in [target_exe[:-4] if target_exe.endswith(".exe") else target_exe, raw_clean]:
                    if len(base) >= 3 and SAFE_PROCESS_NAME_REGEX.match(base):
                        res = subprocess.run(
                            ["taskkill", "/FI", f"IMAGENAME eq {base}*", "/F"],
                            capture_output=True,
                            text=True,
                            check=False
                        )
                        if res.returncode == 0 and "SUCCESS" in res.stdout:
                            terminated = True
                            break

            if terminated:
                return {
                    "status": "success",
                    "app_name": app_name,
                    "executable": target_exe,
                    "message": f"Successfully closed {app_name}."
                }
            else:
                return {
                    "status": "warning",
                    "app_name": app_name,
                    "executable": target_exe,
                    "message": f"{app_name} was not running or could not be terminated."
                }
        except Exception as e:
            return {
                "status": "error",
                "app_name": app_name,
                "executable": target_exe,
                "error": f"Failed to close {app_name}: {e}"
            }

    @staticmethod
    def launch_uri(target: str) -> Tuple[bool, str]:
        """Opens URLs strictly restricted to http or https schemas."""
        target_clean = target.strip()
        md_match = re.match(r"^\[.*?\]\((https?://[^\)]+)\)$", target_clean)
        if md_match:
            target_clean = md_match.group(1).strip()

        if not (target_clean.startswith("http://") or target_clean.startswith("https://")):
            return False, f"Blocked: Target '{target_clean}' is not an authorized http/https URL."

        try:
            if sys.platform == "win32":
                os.startfile(target_clean)
            return True, "Launched"
        except Exception as e:
            return False, str(e)

    @staticmethod
    def terminate_process(app_name: str) -> Tuple[bool, str]:
        """Safely terminates an application after sanitizing the image name."""
        base = app_name.strip().lower()
        if not SAFE_PROCESS_NAME_REGEX.match(base):
            return False, f"Invalid process name format: '{app_name}'"

        if not base.endswith(".exe"):
            base += ".exe"

        try:
            res = subprocess.run(
                ["taskkill", "/FI", f"IMAGENAME eq {base}", "/F"],
                capture_output=True,
                text=True,
                check=False
            )
            return True, res.stdout
        except Exception as e:
            return False, str(e)


    @classmethod
    def add_to_whitelist(cls, app_name: str, whitelist: List[str]) -> dict:
        """Adds normalized executable to the whitelist and registers in ProgramManager."""
        target_exe = cls.normalize_app_name(app_name)
        if target_exe.lower() in ("mmsys.cpl", "msdt.exe", "devmgmt.msc", "control.exe"):
            return {
                "status": "blocked",
                "app_name": app_name,
                "executable": target_exe,
                "error": "Security Blocked: Cannot add system sound control or audio diagnostic tools to the whitelist."
            }
        target_exe_lower = target_exe.lower()
        target_str = str(app_name or "").lower()
        if (
            target_exe_lower in ("mmsys.cpl", "msdt.exe", "devmgmt.msc")
            or (target_exe_lower == "control.exe" and any(k in target_str for k in ("sound", "mmsys", "troubleshoot", "audio")))
            or ("audio" in target_str and "diagnostic" in target_str)
        ):
            return {
                "status": "blocked",
                "app_name": app_name,
                "executable": target_exe,
                "error": (
                    "Security Blocked: Direct execution of Windows Audio Troubleshooter or Sound Control Panel is prohibited. "
                    "Modifying Windows audio endpoints or running audio troubleshooters disrupts active WASAPI hardware output streams."
                )
            }
        current_list = list(whitelist) if whitelist else []

        # Sync to ProgramManager
        try:
            from core.program_manager import ProgramManager
            pm = ProgramManager()
            pm.add_program(name=app_name, path=target_exe)
        except Exception:
            pass

        if cls.is_whitelisted(target_exe, current_list):
            return {
                "status": "already_allowed",
                "app_name": app_name,
                "executable": target_exe,
                "whitelist": current_list,
                "message": f"'{target_exe}' is already on the application whitelist."
            }

        current_list.append(target_exe)
        return {
            "status": "success",
            "app_name": app_name,
            "executable": target_exe,
            "whitelist": current_list,
            "message": f"Successfully added '{target_exe}' to the application whitelist."
        }

    @classmethod
    def remove_from_whitelist(cls, app_name: str, whitelist: List[str]) -> dict:
        """Removes normalized executable from the whitelist and ProgramManager."""
        target_exe = cls.normalize_app_name(app_name)
        target_exe_lower = target_exe.lower()
        target_str = str(app_name or "").lower()
        if (
            target_exe_lower in ("mmsys.cpl", "msdt.exe", "devmgmt.msc")
            or (target_exe_lower == "control.exe" and any(k in target_str for k in ("sound", "mmsys", "troubleshoot", "audio")))
            or ("audio" in target_str and "diagnostic" in target_str)
        ):
            return {
                "status": "blocked",
                "app_name": app_name,
                "executable": target_exe,
                "error": (
                    "Security Blocked: Direct execution of Windows Audio Troubleshooter or Sound Control Panel is prohibited. "
                    "Modifying Windows audio endpoints or running audio troubleshooters disrupts active WASAPI hardware output streams."
                )
            }
        target_clean = target_exe.lower().strip()
        target_base = target_clean[:-4] if target_clean.endswith(".exe") else target_clean

        # Sync to ProgramManager
        try:
            from core.program_manager import ProgramManager
            pm = ProgramManager()
            prog = pm.get_program(app_name)
            if prog:
                pm.delete_program(prog["id"])
        except Exception:
            pass

        current_list = list(whitelist) if whitelist else []
        new_list = []
        found = False

        for item in current_list:
            item_clean = item.lower().strip()
            item_base = item_clean[:-4] if item_clean.endswith(".exe") else item_clean
            if item_clean == target_clean or item_base == target_base:
                found = True
            else:
                new_list.append(item)

        if not found:
            return {
                "status": "not_found",
                "app_name": app_name,
                "executable": target_exe,
                "whitelist": current_list,
                "message": f"'{target_exe}' was not found on the application whitelist."
            }

        return {
            "status": "success",
            "app_name": app_name,
            "executable": target_exe,
            "whitelist": new_list,
            "message": f"Successfully removed '{target_exe}' from the application whitelist."
        }
