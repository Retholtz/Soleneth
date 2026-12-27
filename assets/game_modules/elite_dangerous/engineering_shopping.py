"""
Elite Dangerous Engineering Shopping List Calculator & Live Material Diff Engine.

- Maps pinned ship/suit/weapon blueprints + grade ranges (grade_from..grade_to)
  + optional experimental effects to required materials using standard average
  roll counts per grade (G1: 1, G2: 2, G3: 3, G4: 4, G5: 5).
- Aggregates duplicate materials across all pinned blueprints.
- Tracks live inventory across Raw, Manufactured, Encoded, and Odyssey MicroResources
  from `Materials`, `ShipLocker`, `MaterialCollected`, `MaterialDiscarded`,
  `MaterialTrade`, and `EngineerCraft` journal events.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_ROLLS_PER_GRADE: Dict[int, int] = {
    1: 1,
    2: 2,
    3: 3,
    4: 4,
    5: 5,
}


def _norm_key(raw: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(raw or "").strip().lower())


def _mat_entry(name: str, category: str, grade: int) -> Dict[str, Any]:
    return {"name": name, "category": category, "grade": int(grade)}


# Canonical material metadata (display names + journal internal token aliases)
_RAW_MATERIAL_CATALOG: List[Tuple[str, str, int, Tuple[str, ...]]] = [
    # Raw G1-G4
    ("Carbon", "Raw", 1, ("carbon",)),
    ("Iron", "Raw", 1, ("iron",)),
    ("Nickel", "Raw", 1, ("nickel",)),
    ("Phosphorus", "Raw", 1, ("phosphorus",)),
    ("Sulphur", "Raw", 1, ("sulphur", "sulfur")),
    ("Arsenic", "Raw", 2, ("arsenic",)),
    ("Chromium", "Raw", 2, ("chromium",)),
    ("Germanium", "Raw", 2, ("germanium",)),
    ("Manganese", "Raw", 2, ("manganese",)),
    ("Vanadium", "Raw", 2, ("vanadium",)),
    ("Zinc", "Raw", 2, ("zinc",)),
    ("Zirconium", "Raw", 2, ("zirconium",)),
    ("Cadmium", "Raw", 3, ("cadmium",)),
    ("Mercury", "Raw", 3, ("mercury",)),
    ("Molybdenum", "Raw", 3, ("molybdenum",)),
    ("Niobium", "Raw", 3, ("niobium",)),
    ("Tin", "Raw", 3, ("tin",)),
    ("Tungsten", "Raw", 3, ("tungsten",)),
    ("Antimony", "Raw", 4, ("antimony",)),
    ("Polonium", "Raw", 4, ("polonium",)),
    ("Ruthenium", "Raw", 4, ("ruthenium",)),
    ("Selenium", "Raw", 4, ("selenium",)),
    ("Technetium", "Raw", 4, ("technetium",)),
    ("Tellurium", "Raw", 4, ("tellurium",)),
    ("Yttrium", "Raw", 4, ("yttrium",)),
    # Manufactured G1-G5
    ("Basic Conductors", "Manufactured", 1, ("basicconductors",)),
    ("Chemical Storage Units", "Manufactured", 1, ("chemicalstorageunits",)),
    ("Compact Composites", "Manufactured", 1, ("compactcomposites",)),
    ("Crystal Shards", "Manufactured", 1, ("crystalshards",)),
    ("Grid Resistors", "Manufactured", 1, ("gridresistors",)),
    ("Heat Conduction Wiring", "Manufactured", 1, ("heatconductionwiring",)),
    ("Mechanical Scrap", "Manufactured", 1, ("mechanicalscrap",)),
    ("Salvaged Alloys", "Manufactured", 1, ("salvagedalloys",)),
    ("Tempered Alloys", "Manufactured", 1, ("temperedalloys",)),
    ("Worn Shield Emitters", "Manufactured", 1, ("wornshieldemitters",)),
    ("Chemical Processors", "Manufactured", 2, ("chemicalprocessors",)),
    ("Conductive Components", "Manufactured", 2, ("conductivecomponents",)),
    ("Filament Composites", "Manufactured", 2, ("filamentcomposites",)),
    ("Flawed Focus Crystals", "Manufactured", 2, ("flawedfocuscrystals",)),
    ("Galvanising Alloys", "Manufactured", 2, ("galvanisingalloys", "galvanizingalloys")),
    ("Heat Dispersion Plate", "Manufactured", 2, ("heatdispersionplate",)),
    ("Heat Resistant Ceramics", "Manufactured", 2, ("heatresistantceramics",)),
    ("Hybrid Capacitors", "Manufactured", 2, ("hybridcapacitors",)),
    ("Mechanical Equipment", "Manufactured", 2, ("mechanicalequipment",)),
    ("Shield Emitters", "Manufactured", 2, ("shieldemitters",)),
    ("Chemical Distillery", "Manufactured", 3, ("chemicaldistillery",)),
    ("Conductive Ceramics", "Manufactured", 3, ("conductiveceramics",)),
    ("Electrochemical Arrays", "Manufactured", 3, ("electrochemicalarrays",)),
    ("Focus Crystals", "Manufactured", 3, ("focuscrystals",)),
    ("Heat Exchangers", "Manufactured", 3, ("heatexchangers",)),
    ("High Density Composites", "Manufactured", 3, ("highdensitycomposites",)),
    ("Mechanical Components", "Manufactured", 3, ("mechanicalcomponents",)),
    ("Phase Alloys", "Manufactured", 3, ("phasealloys",)),
    ("Precipitated Alloys", "Manufactured", 3, ("precipitatedalloys",)),
    ("Shielding Sensors", "Manufactured", 3, ("shieldingsensors",)),
    ("Chemical Manipulators", "Manufactured", 4, ("chemicalmanipulators",)),
    ("Compound Shielding", "Manufactured", 4, ("compoundshielding",)),
    ("Conductive Polymers", "Manufactured", 4, ("conductivepolymers",)),
    ("Configurable Components", "Manufactured", 4, ("configurablecomponents",)),
    ("Heat Vanes", "Manufactured", 4, ("heatvanes",)),
    ("Polymer Capacitors", "Manufactured", 4, ("polymercapacitors",)),
    ("Proto Light Alloys", "Manufactured", 4, ("protolightalloys",)),
    ("Refined Focus Crystals", "Manufactured", 4, ("refinedfocuscrystals",)),
    ("Thermic Alloys", "Manufactured", 4, ("thermicalloys",)),
    ("Proprietary Composites", "Manufactured", 4, ("proprietarycomposites",)),
    ("Biotech Conductors", "Manufactured", 5, ("biotechconductors",)),
    ("Core Dynamics Composites", "Manufactured", 5, ("coredynamicscomposites",)),
    ("Exquisite Focus Crystals", "Manufactured", 5, ("exquisitefocuscrystals",)),
    ("Imperial Shielding", "Manufactured", 5, ("imperialshielding",)),
    ("Improvised Components", "Manufactured", 5, ("improvisedcomponents",)),
    ("Military Grade Alloys", "Manufactured", 5, ("militarygradealloys",)),
    ("Military Supercapacitors", "Manufactured", 5, ("militarysupercapacitors",)),
    ("Pharmaceutical Isolators", "Manufactured", 5, ("pharmaceuticalisolators",)),
    ("Proto Heat Radiators", "Manufactured", 5, ("protoheatradiators",)),
    ("Proto Radiolic Alloys", "Manufactured", 5, ("protoradiolicalloys",)),
    # Encoded G1-G5
    ("Anomalous Bulk Scan Data", "Encoded", 1, ("anomalousbulkscandata", "bulkscandata")),
    ("Atypical Disrupted Wake Echoes", "Encoded", 1, ("atypicaldisruptedwakeechoes", "disruptedwakeechoes")),
    ("Distorted Shield Cycle Recordings", "Encoded", 1, ("distortedshieldcyclerecordings", "shieldcyclerecordings")),
    ("Exceptional Scrambled Emission Data", "Encoded", 1, ("exceptionalscrambledemissiondata", "scrambledemissiondata")),
    ("Specialised Legacy Firmware", "Encoded", 1, ("specialisedlegacyfirmware", "legacyfirmware")),
    ("Unusual Encrypted Files", "Encoded", 1, ("unusualencryptedfiles", "encryptedfiles")),
    ("Anomalous FSD Telemetry", "Encoded", 2, ("anomalousfsdtelemetry", "fsdtelemetry")),
    ("Inconsistent Shield Soak Analysis", "Encoded", 2, ("inconsistentshieldsoakanalysis", "shieldsoakanalysis")),
    ("Irregular Emission Data", "Encoded", 2, ("irregularemissiondata", "archivedemissiondata")),
    ("Modified Consumer Firmware", "Encoded", 2, ("modifiedconsumerfirmware", "consumerfirmware")),
    ("Tagged Encryption Codes", "Encoded", 2, ("taggedencryptioncodes", "encryptioncodes")),
    ("Unidentified Scan Archives", "Encoded", 2, ("unidentifiedscanarchives", "scanarchives")),
    ("Classified Scan Databanks", "Encoded", 3, ("classifiedscandatabanks", "scandatabanks")),
    ("Cracked Industrial Firmware", "Encoded", 3, ("crackedindustrialfirmware", "industrialfirmware")),
    ("Open Symmetric Keys", "Encoded", 3, ("opensymmetrickeys", "symmetrickeys")),
    ("Strange Wake Solutions", "Encoded", 3, ("strangewakesolutions", "wakesolutions")),
    ("Unexpected Emission Data", "Encoded", 3, ("unexpectedemissiondata", "emissiondata")),
    ("Untypical Shield Scans", "Encoded", 3, ("untypicalshieldscans", "shieldpatternanalysis")),
    ("Aberrant Shield Pattern Analysis", "Encoded", 4, ("aberrantshieldpatternanalysis",)),
    ("Atypical Encryption Archives", "Encoded", 4, ("atypicalencryptionarchives", "encryptionarchives")),
    ("Classified Scan Fragment", "Encoded", 5, ("classifiedscanfragment", "classifiedscanfragments")),
    ("Decoded Emission Data", "Encoded", 4, ("decodedemissiondata",)),
    ("Divergent Scan Data", "Encoded", 4, ("divergentscandata",)),
    ("Eccentric Hyperspace Trajectories", "Encoded", 4, ("eccentrichyperspacetrajectories", "hyperspacetrajectories")),
    ("Security Firmware Patch", "Encoded", 4, ("securityfirmwarepatch",)),
    ("Abnormal Compact Emissions Data", "Encoded", 5, ("abnormalcompactemissionsdata", "compactemissionsdata")),
    ("Adaptive Encryptors Capture", "Encoded", 5, ("adaptiveencryptorscapture", "adaptiveencryptors")),
    ("Datamined Wake Exceptions", "Encoded", 5, ("dataminedwakeexceptions", "dataminedwake")),
    ("Modified Embedded Firmware", "Encoded", 5, ("modifiedembeddedfirmware", "embeddedfirmware")),
    ("Peculiar Shield Frequency Data", "Encoded", 5, ("peculiarshieldfrequencydata", "shieldfrequencydata")),
    # Odyssey MicroResources
    ("Aerogel", "Odyssey", 1, ("aerogel",)),
    ("Carbon Fibre Plating", "Odyssey", 1, ("carbonfibreplating",)),
    ("Chemical Superbase", "Odyssey", 1, ("chemicalsuperbase",)),
    ("Circuit Board", "Odyssey", 1, ("circuitboard",)),
    ("Electromagnet", "Odyssey", 1, ("electromagnet",)),
    ("Epoxy Adhesive", "Odyssey", 1, ("epoxyadhesive",)),
    ("Graphene", "Odyssey", 1, ("graphene",)),
    ("Ion Battery", "Odyssey", 1, ("ionbattery",)),
    ("Manufacturing Instructions", "Odyssey", 1, ("manufacturinginstructions",)),
    ("Memory Chip", "Odyssey", 1, ("memorychip",)),
    ("Microelectrode", "Odyssey", 1, ("microelectrode",)),
    ("Micro Hydraulics", "Odyssey", 1, ("microhydraulics",)),
    ("Micro Thrusters", "Odyssey", 1, ("microthrusters",)),
    ("Optical Fibre", "Odyssey", 1, ("opticalfibre",)),
    ("Oxygenic Bacteria", "Odyssey", 1, ("oxygenicbacteria",)),
    ("Rdx", "Odyssey", 1, ("rdx",)),
    ("Scrambler", "Odyssey", 1, ("scrambler",)),
    ("Titanium Plating", "Odyssey", 1, ("titaniumplating",)),
    ("Transmitter", "Odyssey", 1, ("transmitter",)),
    ("Tungsten Carbide", "Odyssey", 1, ("tungstencarbide",)),
    ("Weapon Schematic", "Odyssey", 1, ("weaponschematic",)),
    ("Suit Schematic", "Odyssey", 1, ("suitschematic",)),
    ("Power Regulator", "Odyssey", 1, ("powerregulator", "degradedpowerregulator")),
    ("Audio Logs", "Odyssey", 1, ("audiologs",)),
    ("Biometric Data", "Odyssey", 1, ("biometricdata",)),
    ("Combatant Performance", "Odyssey", 1, ("combatantperformance",)),
    ("Ballistics Data", "Odyssey", 1, ("ballisticsdata",)),
    ("Spectral Analysis Data", "Odyssey", 1, ("spectralanalysisdata",)),
    ("Weapon Test Data", "Odyssey", 1, ("weapontestdata",)),
    ("Health Monitor", "Odyssey", 1, ("healthmonitor",)),
    ("Radioactivity Data", "Odyssey", 1, ("radioactivitydata",)),
    ("Air Quality Reports", "Odyssey", 1, ("airqualityreports",)),
    ("Surveillance Equipment", "Odyssey", 1, ("surveillanceequipment",)),
]

MATERIAL_META: Dict[str, Dict[str, Any]] = {}
for _disp, _cat, _gr, _aliases in _RAW_MATERIAL_CATALOG:
    _rec = _mat_entry(_disp, _cat, _gr)
    MATERIAL_META[_norm_key(_disp)] = _rec
    for _al in _aliases:
        MATERIAL_META[_norm_key(_al)] = _rec


# Ship blueprint recipes: (module_key, blueprint_key) -> {grade_int: {material_name: per_roll_qty}}
_SHIP_RECIPES: Dict[Tuple[str, str], Dict[int, Dict[str, int]]] = {
    ("frame shift drive", "increased range"): {
        1: {"Atypical Disrupted Wake Echoes": 1},
        2: {"Atypical Disrupted Wake Echoes": 1, "Chemical Processors": 1},
        3: {"Phosphorus": 1, "Chemical Processors": 1, "Strange Wake Solutions": 1},
        4: {"Manganese": 1, "Chemical Distillery": 1, "Eccentric Hyperspace Trajectories": 1},
        5: {"Arsenic": 1, "Chemical Manipulators": 1, "Datamined Wake Exceptions": 1},
    },
    ("frame shift drive", "faster boot"): {
        1: {"Grid Resistors": 1},
        2: {"Grid Resistors": 1, "Heat Conduction Wiring": 1},
        3: {"Selenium": 1, "Heat Dispersion Plate": 1, "Anomalous FSD Telemetry": 1},
        4: {"Cadmium": 1, "Heat Exchangers": 1, "Strange Wake Solutions": 1},
        5: {"Tellurium": 1, "Heat Vanes": 1, "Datamined Wake Exceptions": 1},
    },
    ("frame shift drive", "shielded"): {
        1: {"Worn Shield Emitters": 1},
        2: {"Carbon": 1, "Shield Emitters": 1},
        3: {"Vanadium": 1, "Shield Emitters": 1, "Heat Dispersion Plate": 1},
        4: {"Tungsten": 1, "Shielding Sensors": 1, "Heat Exchangers": 1},
        5: {"Yttrium": 1, "Compound Shielding": 1, "Heat Vanes": 1},
    },
    ("thrusters", "dirty"): {
        1: {"Specialised Legacy Firmware": 1},
        2: {"Specialised Legacy Firmware": 1, "Mechanical Equipment": 1},
        3: {"Chromium": 1, "Mechanical Components": 1, "Cracked Industrial Firmware": 1},
        4: {"Selenium": 1, "Configurable Components": 1, "Security Firmware Patch": 1},
        5: {"Cadmium": 1, "Pharmaceutical Isolators": 1, "Cracked Industrial Firmware": 1},
    },
    ("thrusters", "clean"): {
        1: {"Atypical Disrupted Wake Echoes": 1},
        2: {"Nickel": 1, "Heat Conduction Wiring": 1},
        3: {"Nickel": 1, "Heat Dispersion Plate": 1, "Classified Scan Databanks": 1},
        4: {"Tin": 1, "Heat Exchangers": 1, "Decoded Emission Data": 1},
        5: {"Antimony": 1, "Heat Vanes": 1, "Abnormal Compact Emissions Data": 1},
    },
    ("thrusters", "strengthened"): {
        1: {"Tempered Alloys": 1},
        2: {"Iron": 1, "Mechanical Scrap": 1},
        3: {"Zirconium": 1, "Mechanical Equipment": 1, "Galvanising Alloys": 1},
        4: {"Molybdenum": 1, "Mechanical Components": 1, "Phase Alloys": 1},
        5: {"Ruthenium": 1, "Military Grade Alloys": 1, "Thermic Alloys": 1},
    },
    ("power plant", "armoured"): {
        1: {"Worn Shield Emitters": 1},
        2: {"Carbon": 1, "Shield Emitters": 1},
        3: {"Vanadium": 1, "Shield Emitters": 1, "Heat Dispersion Plate": 1},
        4: {"Tungsten": 1, "Shielding Sensors": 1, "Heat Exchangers": 1},
        5: {"Zirconium": 1, "Compound Shielding": 1, "Proto Heat Radiators": 1},
    },
    ("power plant", "overcharged"): {
        1: {"Sulphur": 1},
        2: {"Sulphur": 1, "Conductive Components": 1},
        3: {"Selenium": 1, "Electrochemical Arrays": 1, "Heat Conduction Wiring": 1},
        4: {"Cadmium": 1, "Polymer Capacitors": 1, "Conductive Polymers": 1},
        5: {"Tellurium": 1, "Military Supercapacitors": 1, "Proto Heat Radiators": 1},
    },
    ("power plant", "low emissions"): {
        1: {"Iron": 1},
        2: {"Iron": 1, "Heat Conduction Wiring": 1},
        3: {"Manganese": 1, "Heat Dispersion Plate": 1, "Anomalous Bulk Scan Data": 1},
        4: {"Niobium": 1, "Heat Exchangers": 1, "Classified Scan Databanks": 1},
        5: {"Polonium": 1, "Heat Vanes": 1, "Abnormal Compact Emissions Data": 1},
    },
    ("power distributor", "charge enhanced"): {
        1: {"Specialised Legacy Firmware": 1},
        2: {"Grid Resistors": 1, "Modified Consumer Firmware": 1},
        3: {"Sulphur": 1, "Hybrid Capacitors": 1, "Cracked Industrial Firmware": 1},
        4: {"Cadmium": 1, "Polymer Capacitors": 1, "Security Firmware Patch": 1},
        5: {"Selenium": 1, "Exquisite Focus Crystals": 1, "Modified Embedded Firmware": 1},
    },
    ("power distributor", "engine"): {
        1: {"Basic Conductors": 1},
        2: {"Grid Resistors": 1, "Conductive Components": 1},
        3: {"Chromium": 1, "Electrochemical Arrays": 1, "Cracked Industrial Firmware": 1},
        4: {"Molybdenum": 1, "Conductive Polymers": 1, "Security Firmware Patch": 1},
        5: {"Technetium": 1, "Military Supercapacitors": 1, "Modified Embedded Firmware": 1},
    },
    ("power distributor", "weapon"): {
        1: {"Flawed Focus Crystals": 1},
        2: {"Hybrid Capacitors": 1, "Flawed Focus Crystals": 1},
        3: {"Germanium": 1, "Focus Crystals": 1, "Electrochemical Arrays": 1},
        4: {"Niobium": 1, "Refined Focus Crystals": 1, "Polymer Capacitors": 1},
        5: {"Yttrium": 1, "Exquisite Focus Crystals": 1, "Military Supercapacitors": 1},
    },
    ("power distributor", "system"): {
        1: {"Distorted Shield Cycle Recordings": 1},
        2: {"Shield Emitters": 1, "Inconsistent Shield Soak Analysis": 1},
        3: {"Zinc": 1, "Shielding Sensors": 1, "Untypical Shield Scans": 1},
        4: {"Tin": 1, "Compound Shielding": 1, "Aberrant Shield Pattern Analysis": 1},
        5: {"Ruthenium": 1, "Imperial Shielding": 1, "Peculiar Shield Frequency Data": 1},
    },
    ("shield generator", "reinforced"): {
        1: {"Distorted Shield Cycle Recordings": 1},
        2: {"Worn Shield Emitters": 1, "Inconsistent Shield Soak Analysis": 1},
        3: {"Phosphorus": 1, "Shield Emitters": 1, "Untypical Shield Scans": 1},
        4: {"Manganese": 1, "Shielding Sensors": 1, "Aberrant Shield Pattern Analysis": 1},
        5: {"Antimony": 1, "Imperial Shielding": 1, "Peculiar Shield Frequency Data": 1},
    },
    ("shield generator", "thermal"): {
        1: {"Heat Conduction Wiring": 1},
        2: {"Nickel": 1, "Heat Dispersion Plate": 1},
        3: {"Vanadium": 1, "Heat Exchangers": 1, "Inconsistent Shield Soak Analysis": 1},
        4: {"Cadmium": 1, "Heat Vanes": 1, "Untypical Shield Scans": 1},
        5: {"Tellurium": 1, "Proto Heat Radiators": 1, "Peculiar Shield Frequency Data": 1},
    },
    ("shield generator", "enhanced low power"): {
        1: {"Basic Conductors": 1},
        2: {"Conductive Components": 1, "Distorted Shield Cycle Recordings": 1},
        3: {"Chromium": 1, "Conductive Ceramics": 1, "Inconsistent Shield Soak Analysis": 1},
        4: {"Niobium": 1, "Conductive Polymers": 1, "Aberrant Shield Pattern Analysis": 1},
        5: {"Yttrium": 1, "Biotech Conductors": 1, "Peculiar Shield Frequency Data": 1},
    },
    ("shield booster", "heavy duty"): {
        1: {"Distorted Shield Cycle Recordings": 1},
        2: {"Nickel": 1, "Shield Emitters": 1},
        3: {"Zirconium": 1, "Shielding Sensors": 1, "Untypical Shield Scans": 1},
        4: {"Niobium": 1, "Compound Shielding": 1, "Aberrant Shield Pattern Analysis": 1},
        5: {"Antimony": 1, "Imperial Shielding": 1, "Peculiar Shield Frequency Data": 1},
    },
    ("shield booster", "resistance"): {
        1: {"Distorted Shield Cycle Recordings": 1},
        2: {"Carbon": 1, "Conductive Components": 1},
        3: {"Chromium": 1, "Conductive Ceramics": 1, "Inconsistent Shield Soak Analysis": 1},
        4: {"Tungsten": 1, "Conductive Polymers": 1, "Aberrant Shield Pattern Analysis": 1},
        5: {"Ruthenium": 1, "Imperial Shielding": 1, "Peculiar Shield Frequency Data": 1},
    },
    ("armour", "heavy duty"): {
        1: {"Carbon": 1},
        2: {"Carbon": 1, "Shield Emitters": 1},
        3: {"Vanadium": 1, "High Density Composites": 1, "Galvanising Alloys": 1},
        4: {"Tungsten": 1, "Proprietary Composites": 1, "Thermic Alloys": 1},
        5: {"Polonium": 1, "Core Dynamics Composites": 1, "Military Grade Alloys": 1},
    },
    ("hull reinforcement package", "heavy duty"): {
        1: {"Carbon": 1},
        2: {"Carbon": 1, "Tempered Alloys": 1},
        3: {"Vanadium": 1, "High Density Composites": 1, "Phase Alloys": 1},
        4: {"Tungsten": 1, "Proprietary Composites": 1, "Thermic Alloys": 1},
        5: {"Polonium": 1, "Core Dynamics Composites": 1, "Military Grade Alloys": 1},
    },
    ("multi-cannon", "overcharged"): {
        1: {"Nickel": 1},
        2: {"Nickel": 1, "Conductive Components": 1},
        3: {"Zinc": 1, "Conductive Ceramics": 1, "Electrochemical Arrays": 1},
        4: {"Molybdenum": 1, "Conductive Polymers": 1, "Polymer Capacitors": 1},
        5: {"Zirconium": 1, "Modified Embedded Firmware": 1, "Military Supercapacitors": 1},
    },
    ("multi-cannon", "efficient"): {
        1: {"Sulphur": 1},
        2: {"Heat Conduction Wiring": 1, "Distorted Shield Cycle Recordings": 1},
        3: {"Chromium": 1, "Heat Dispersion Plate": 1, "Unexpected Emission Data": 1},
        4: {"Cadmium": 1, "Heat Exchangers": 1, "Decoded Emission Data": 1},
        5: {"Ruthenium": 1, "Proto Heat Radiators": 1, "Abnormal Compact Emissions Data": 1},
    },
    ("beam laser", "efficient"): {
        1: {"Sulphur": 1},
        2: {"Heat Conduction Wiring": 1, "Flawed Focus Crystals": 1},
        3: {"Chromium": 1, "Focus Crystals": 1, "Heat Dispersion Plate": 1},
        4: {"Cadmium": 1, "Refined Focus Crystals": 1, "Heat Exchangers": 1},
        5: {"Selenium": 1, "Exquisite Focus Crystals": 1, "Proto Heat Radiators": 1},
    },
    ("pulse laser", "efficient"): {
        1: {"Sulphur": 1},
        2: {"Heat Conduction Wiring": 1, "Flawed Focus Crystals": 1},
        3: {"Chromium": 1, "Focus Crystals": 1, "Heat Dispersion Plate": 1},
        4: {"Cadmium": 1, "Refined Focus Crystals": 1, "Heat Exchangers": 1},
        5: {"Selenium": 1, "Exquisite Focus Crystals": 1, "Proto Heat Radiators": 1},
    },
    ("rail gun", "long range"): {
        1: {"Sulphur": 1},
        2: {"Modified Consumer Firmware": 1, "Flawed Focus Crystals": 1},
        3: {"Germanium": 1, "Focus Crystals": 1, "Cracked Industrial Firmware": 1},
        4: {"Molybdenum": 1, "Refined Focus Crystals": 1, "Security Firmware Patch": 1},
        5: {"Tellurium": 1, "BioTech Conductors": 1, "Modified Embedded Firmware": 1},
    },
    ("detailed surface scanner", "expanded probe radius"): {
        1: {"Mechanical Scrap": 1},
        2: {"Germanium": 1, "Mechanical Equipment": 1},
        3: {"Phosphorus": 1, "Mechanical Components": 1, "Classified Scan Databanks": 1},
        4: {"Niobium": 1, "Configurable Components": 1, "Divergent Scan Data": 1},
        5: {"Tin": 1, "Configurable Components": 1, "Classified Scan Fragment": 1},
    },
    ("sensors", "lightweight"): {
        1: {"Phosphorus": 1},
        2: {"Manganese": 1, "Salvaged Alloys": 1},
        3: {"Manganese": 1, "Phase Alloys": 1, "Compact Composites": 1},
        4: {"Zirconium": 1, "Proto Light Alloys": 1, "High Density Composites": 1},
        5: {"Selenium": 1, "Proto Radiolic Alloys": 1, "Proprietary Composites": 1},
    },
    ("life support", "lightweight"): {
        1: {"Phosphorus": 1},
        2: {"Manganese": 1, "Salvaged Alloys": 1},
        3: {"Manganese": 1, "Phase Alloys": 1, "Compact Composites": 1},
        4: {"Zirconium": 1, "Proto Light Alloys": 1, "High Density Composites": 1},
        5: {"Selenium": 1, "Proto Radiolic Alloys": 1, "Proprietary Composites": 1},
    },
    ("heatsink launcher", "ammo capacity"): {
        1: {"Nickel": 1},
        2: {"Mechanical Scrap": 1, "Grid Resistors": 1},
        3: {"Vanadium": 1, "Mechanical Equipment": 1},
        4: {"Niobium": 1, "Mechanical Components": 1},
        5: {"Cadmium": 1, "Configurable Components": 1},
    },
}

EXPERIMENTAL_EFFECTS: Dict[str, Dict[str, Any]] = {
    "mass manager": {
        "label": "Mass Manager",
        "modules": ("frame shift drive",),
        "materials": {"Atypical Disrupted Wake Echoes": 5, "Galvanising Alloys": 3, "Eccentric Hyperspace Trajectories": 1},
    },
    "deep charge": {
        "label": "Deep Charge",
        "modules": ("frame shift drive",),
        "materials": {"Atypical Disrupted Wake Echoes": 5, "Manganese": 3, "Strange Wake Solutions": 1},
    },
    "drag drives": {
        "label": "Drag Drives",
        "modules": ("thrusters",),
        "materials": {"Grid Resistors": 5, "Mechanical Components": 3, "Cadmium": 2},
    },
    "drive distributors": {
        "label": "Drive Distributors",
        "modules": ("thrusters",),
        "materials": {"Sulphur": 5, "Electrochemical Arrays": 3, "Cadmium": 2},
    },
    "thermal spread": {
        "label": "Thermal Spread",
        "modules": ("power plant", "thrusters", "frame shift drive"),
        "materials": {"Iron": 5, "Heat Dispersion Plate": 3, "Heat Vanes": 1},
    },
    "monstered": {
        "label": "Monstered",
        "modules": ("power plant",),
        "materials": {"Sulphur": 5, "Electrochemical Arrays": 3, "Polymer Capacitors": 1},
    },
    "super conduits": {
        "label": "Super Conduits",
        "modules": ("power distributor",),
        "materials": {"Grid Resistors": 5, "Conductive Ceramics": 3, "Conductive Polymers": 1},
    },
    "cluster capacitors": {
        "label": "Cluster Capacitors",
        "modules": ("power distributor",),
        "materials": {"Nickel": 5, "Hybrid Capacitors": 3, "Polymer Capacitors": 1},
    },
    "hi-cap": {
        "label": "Hi-Cap",
        "modules": ("shield generator",),
        "materials": {"Distorted Shield Cycle Recordings": 5, "Shielding Sensors": 3, "Compound Shielding": 1},
    },
    "fast charge": {
        "label": "Fast Charge",
        "modules": ("shield generator",),
        "materials": {"Nickel": 5, "Hybrid Capacitors": 3, "Aberrant Shield Pattern Analysis": 1},
    },
    "lo-draw": {
        "label": "Lo-Draw",
        "modules": ("shield generator",),
        "materials": {"Basic Conductors": 5, "Conductive Ceramics": 3, "Aberrant Shield Pattern Analysis": 1},
    },
    "super capacitors": {
        "label": "Super Capacitors",
        "modules": ("shield booster",),
        "materials": {"Grid Resistors": 5, "Shielding Sensors": 3, "Military Supercapacitors": 1},
    },
    "thermo block": {
        "label": "Thermo Block",
        "modules": ("shield booster",),
        "materials": {"Heat Conduction Wiring": 5, "Heat Exchangers": 3, "Compound Shielding": 1},
    },
    "deep plating": {
        "label": "Deep Plating",
        "modules": ("armour", "hull reinforcement package"),
        "materials": {"Tempered Alloys": 5, "High Density Composites": 3, "Thermic Alloys": 1},
    },
    "corrosive shell": {
        "label": "Corrosive Shell",
        "modules": ("multi-cannon", "fragment cannon"),
        "materials": {"Chemical Storage Units": 5, "Arsenic": 4, "Chemical Manipulators": 2},
    },
    "incendiary rounds": {
        "label": "Incendiary Rounds",
        "modules": ("multi-cannon", "fragment cannon"),
        "materials": {"Phosphorus": 5, "Heat Dispersion Plate": 4, "Thermic Alloys": 2},
    },
    "auto loader": {
        "label": "Auto Loader",
        "modules": ("multi-cannon", "cannon"),
        "materials": {"Mechanical Scrap": 5, "Mechanical Components": 3, "Configurable Components": 1},
    },
    "oversized": {
        "label": "Oversized",
        "modules": ("multi-cannon", "beam laser", "pulse laser", "burst laser", "cannon", "rail gun"),
        "materials": {"Salvaged Alloys": 5, "High Density Composites": 3, "Thermic Alloys": 2},
    },
    "thermal vent": {
        "label": "Thermal Vent",
        "modules": ("beam laser",),
        "materials": {"Heat Conduction Wiring": 5, "Heat Exchangers": 3, "Heat Vanes": 1},
    },
    "super penetrator": {
        "label": "Super Penetrator",
        "modules": ("rail gun",),
        "materials": {"Flawed Focus Crystals": 5, "Focus Crystals": 3, "Refined Focus Crystals": 1},
    },
    "feedback cascade": {
        "label": "Feedback Cascade",
        "modules": ("rail gun",),
        "materials": {"Distorted Shield Cycle Recordings": 5, "Shielding Sensors": 3, "Compound Shielding": 1},
    },
}

_ODYSSEY_RECIPES: Dict[str, Dict[str, int]] = {
    "night vision": {"Surveillance Equipment": 5, "Manufacturing Instructions": 5, "Circuit Board": 5, "Radioactivity Data": 5},
    "increased air reserves": {"Aerogel": 5, "Oxygenic Bacteria": 5, "Air Quality Reports": 5},
    "improved jump assist": {"Micro Thrusters": 5, "Micro Hydraulics": 5, "Manufacturing Instructions": 5},
    "combat movement speed": {"Micro Thrusters": 5, "Carbon Fibre Plating": 5, "Combatant Performance": 5},
    "increased sprint duration": {"Ion Battery": 5, "Chemical Superbase": 5, "Health Monitor": 5},
    "damage resistance": {"Titanium Plating": 5, "Carbon Fibre Plating": 5, "Epoxy Adhesive": 5, "Ballistics Data": 5},
    "faster shield regen": {"Electromagnet": 5, "Microelectrode": 5, "Ion Battery": 5, "Suit Schematic": 5},
    "extra backpack capacity": {"Memory Chip": 5, "Chemical Superbase": 5, "Circuit Board": 5},
    "extra ammo capacity": {"Tungsten Carbide": 5, "Rdx": 5, "Weapon Schematic": 5},
    "quieter footsteps": {"Micro Hydraulics": 5, "Epoxy Adhesive": 5, "Audio Logs": 5},
    "reduced tool consumption": {"Microelectrode": 5, "Optical Fibre": 5, "Ion Battery": 5},
    "enhanced tracking": {"Transmitter": 5, "Scrambler": 5, "Biometric Data": 5},
    "noise suppressor": {"Aerogel": 5, "Carbon Fibre Plating": 5, "Manufacturing Instructions": 5, "Audio Logs": 5},
    "audio masking": {"Scrambler": 5, "Transmitter": 5, "Circuit Board": 5, "Spectral Analysis Data": 5},
    "greater range": {"Optical Fibre": 5, "Microelectrode": 5, "Weapon Test Data": 5},
    "faster handling": {"Micro Hydraulics": 5, "Titanium Plating": 5, "Weapon Test Data": 5},
    "reload speed": {"Micro Hydraulics": 5, "Electromagnet": 5, "Weapon Schematic": 5},
    "magazine size": {"Tungsten Carbide": 5, "Graphene": 5, "Weapon Schematic": 5},
    "stability": {"Epoxy Adhesive": 5, "Tungsten Carbide": 5, "Weapon Test Data": 5},
    "headshot damage": {"Optical Fibre": 5, "Microelectrode": 5, "Ballistics Data": 5},
    "scope": {"Optical Fibre": 5, "Circuit Board": 5, "Spectral Analysis Data": 5},
}


def get_experimental_effects_for_module(module_name: str) -> List[str]:
    """Returns sorted list of compatible experimental effect display names for `module_name`."""
    mod_low = str(module_name or "").strip().lower()
    matched: List[str] = []
    for rec in EXPERIMENTAL_EFFECTS.values():
        mods = rec.get("modules") or ()
        if not mod_low or any(m in mod_low or mod_low in m for m in mods):
            matched.append(rec["label"])
    if not matched:
        matched = [rec["label"] for rec in EXPERIMENTAL_EFFECTS.values()]
    return sorted(set(matched))


def _resolve_ship_recipe(module_name: str, blueprint_name: str) -> Optional[Dict[int, Dict[str, int]]]:
    mod_low = str(module_name or "").strip().lower()
    bp_low = str(blueprint_name or "").strip().lower()

    # Alias canonicalization
    if mod_low in ("fsd", "frame shift drive"):
        mod_low = "frame shift drive"
    elif "hull reinforcement" in mod_low or mod_low == "hrp":
        mod_low = "hull reinforcement package"
    elif "shield booster" in mod_low:
        mod_low = "shield booster"
    elif "shield generator" in mod_low:
        mod_low = "shield generator"
    elif "power distributor" in mod_low:
        mod_low = "power distributor"
    elif "power plant" in mod_low:
        mod_low = "power plant"
    elif "surface scanner" in mod_low or mod_low == "dss":
        mod_low = "detailed surface scanner"

    if (mod_low, bp_low) in _SHIP_RECIPES:
        return _SHIP_RECIPES[(mod_low, bp_low)]

    # Partial match on module & blueprint
    for (mk, bk), rec in _SHIP_RECIPES.items():
        if (mk in mod_low or mod_low in mk) and (bk in bp_low or bp_low in bk):
            return rec

    # Fallback: match blueprint name across recipes or generic module recipe
    for (mk, bk), rec in _SHIP_RECIPES.items():
        if bk == bp_low or bk in bp_low:
            return rec
    for (mk, _bk), rec in _SHIP_RECIPES.items():
        if mk in mod_low or mod_low in mk:
            return rec
    return None


_MODULE_SHORTHAND: Dict[str, str] = {
    "fsd": "Frame Shift Drive",
    "frame shift drive": "Frame Shift Drive",
    "dss": "Detailed Surface Scanner",
    "surface scanner": "Detailed Surface Scanner",
    "detailed surface scanner": "Detailed Surface Scanner",
    "pd": "Power Distributor",
    "distributor": "Power Distributor",
    "power distributor": "Power Distributor",
    "pp": "Power Plant",
    "powerplant": "Power Plant",
    "power plant": "Power Plant",
    "hrp": "Hull Reinforcement Package",
    "hull reinforcement": "Hull Reinforcement Package",
    "hull reinforcement package": "Hull Reinforcement Package",
    "mc": "Multi-Cannon",
    "multicannon": "Multi-Cannon",
    "multi cannon": "Multi-Cannon",
    "multi-cannon": "Multi-Cannon",
    "sb": "Shield Booster",
    "shield booster": "Shield Booster",
    "sg": "Shield Generator",
    "shields": "Shield Generator",
    "shield generator": "Shield Generator",
    "thruster": "Thrusters",
    "thrusters": "Thrusters",
    "drives": "Thrusters",
    "sensor": "Sensors",
    "sensors": "Sensors",
    "armor": "Armour",
    "armour": "Armour",
    "hull": "Armour",
    "heatsink": "Heatsink Launcher",
    "heat sink": "Heatsink Launcher",
    "heatsink launcher": "Heatsink Launcher",
    "beam laser": "Beam Laser",
    "pulse laser": "Pulse Laser",
    "rail gun": "Rail Gun",
    "railgun": "Rail Gun",
    "life support": "Life Support",
}

_DEFAULT_MODULE_BLUEPRINT: Dict[str, str] = {
    "frame shift drive": "Increased Range",
    "thrusters": "Dirty",
    "power plant": "Armoured",
    "power distributor": "Charge Enhanced",
    "shield generator": "Reinforced",
    "shield booster": "Heavy Duty",
    "armour": "Heavy Duty",
    "hull reinforcement package": "Heavy Duty",
    "multi-cannon": "Overcharged",
    "beam laser": "Efficient",
    "pulse laser": "Efficient",
    "rail gun": "Long Range",
    "detailed surface scanner": "Expanded Probe Radius",
    "sensors": "Lightweight",
    "life support": "Lightweight",
    "heatsink launcher": "Ammo Capacity",
}

_GRADE_PREFIX_RE = re.compile(r"^(?:grade\s*|g)([1-5])(?:\s+|$)", re.IGNORECASE)
_GENERIC_BLUEPRINT_RE = re.compile(r"^(?:blueprint|upgrade|(?:grade\s*|g)[1-5])$", re.IGNORECASE)


def normalize_shopping_item_input(
    module_name: str,
    blueprint_name: str = "",
    grade_from: Any = 1,
    grade_to: Any = 5,
    experimental_effect: str = "",
    category: str = "ship",
) -> Dict[str, Any]:
    """Normalizes natural shorthand (e.g. 'G5 FSD') into canonical shopping list fields."""
    raw_mod = str(module_name or "").strip()
    raw_bp = str(blueprint_name or "").strip()
    parsed_grade: Optional[int] = None

    m_mod = _GRADE_PREFIX_RE.match(raw_mod)
    if m_mod:
        parsed_grade = int(m_mod.group(1))
        raw_mod = raw_mod[m_mod.end():].strip()

    m_bp = _GRADE_PREFIX_RE.match(raw_bp)
    if m_bp:
        if parsed_grade is None:
            parsed_grade = int(m_bp.group(1))
        rest_bp = raw_bp[m_bp.end():].strip()
        if rest_bp:
            raw_bp = rest_bp

    mod_clean = _MODULE_SHORTHAND.get(raw_mod.lower(), raw_mod)
    bp_clean = raw_bp
    if not bp_clean or _GENERIC_BLUEPRINT_RE.match(bp_clean):
        bp_clean = _DEFAULT_MODULE_BLUEPRINT.get(mod_clean.lower(), "")

    try:
        g_from = max(1, min(5, int(grade_from if grade_from is not None else 1)))
    except (TypeError, ValueError):
        g_from = 1
    try:
        g_to = max(g_from, min(5, int(grade_to if grade_to is not None else 5)))
    except (TypeError, ValueError):
        g_to = 5
    if parsed_grade is not None and (grade_to is None or int(grade_to) == 5):
        g_to = max(g_from, parsed_grade)

    return {
        "module_name": mod_clean or raw_mod,
        "blueprint_name": bp_clean,
        "grade_from": g_from,
        "grade_to": g_to,
        "experimental_effect": str(experimental_effect or "").strip(),
        "category": str(category or "ship").strip().lower() or "ship",
    }


def resolve_blueprint_materials(
    module_name: str,
    blueprint_name: str,
    grade_from: int = 1,
    grade_to: int = 5,
    experimental_effect: str = "",
    category: str = "ship",
    rolls_per_grade: Optional[Dict[int, int]] = None,
) -> Dict[str, int]:
    """
    Computes total required material quantities `{material_key: qty}` for a pinned
    blueprint across grades `grade_from..grade_to` plus optional `experimental_effect`.
    """
    rolls = rolls_per_grade or DEFAULT_ROLLS_PER_GRADE
    totals: Dict[str, int] = {}
    cat_low = str(category or "ship").strip().lower()
    mod_low = str(module_name or "").strip().lower()
    bp_low = str(blueprint_name or "").strip().lower()

    if cat_low in ("suit", "weapon") or "suit modification" in mod_low or "weapon modification" in mod_low:
        recipe = _ODYSSEY_RECIPES.get(bp_low)
        if recipe is None:
            for k, v in _ODYSSEY_RECIPES.items():
                if k in bp_low or bp_low in k:
                    recipe = v
                    break
        if recipe:
            for mat_name, qty in recipe.items():
                mk = _norm_key(mat_name)
                totals[mk] = totals.get(mk, 0) + int(qty)
        return totals

    try:
        g_from = max(1, min(5, int(grade_from)))
    except (TypeError, ValueError):
        g_from = 1
    try:
        g_to = max(g_from, min(5, int(grade_to)))
    except (TypeError, ValueError):
        g_to = 5

    ship_recipe = _resolve_ship_recipe(module_name, blueprint_name)
    if ship_recipe:
        for g in range(g_from, g_to + 1):
            grade_mats = ship_recipe.get(g)
            if not grade_mats:
                continue
            mult = int(rolls.get(g, g))
            for mat_name, per_roll in grade_mats.items():
                mk = _norm_key(mat_name)
                totals[mk] = totals.get(mk, 0) + (int(per_roll) * mult)

    exp_clean = str(experimental_effect or "").strip().lower()
    if exp_clean:
        exp_rec = EXPERIMENTAL_EFFECTS.get(exp_clean)
        if exp_rec is None:
            for ek, ev in EXPERIMENTAL_EFFECTS.items():
                if ek in exp_clean or exp_clean in ek:
                    exp_rec = ev
                    break
        if exp_rec:
            for mat_name, qty in (exp_rec.get("materials") or {}).items():
                mk = _norm_key(mat_name)
                totals[mk] = totals.get(mk, 0) + int(qty)

    return totals


class EngineeringShoppingManager:
    """
    Maintains live material inventory from Elite Dangerous journal events and computes
    aggregated shopping list diffs across all pinned blueprints.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._inventory: Dict[str, int] = {}
        self._meta_overrides: Dict[str, Dict[str, Any]] = {}
        self._has_live_materials = False

    def _register_material_count(
        self,
        raw_name: str,
        count: int,
        category: Optional[str] = None,
        grade: Optional[int] = None,
    ) -> None:
        clean_name = str(raw_name or "").strip()
        if not clean_name:
            return
        mk = _norm_key(clean_name)
        if not mk:
            return
        self._inventory[mk] = max(0, int(count))
        if mk not in MATERIAL_META and mk not in self._meta_overrides:
            self._meta_overrides[mk] = {
                "name": clean_name,
                "category": category or "Manufactured",
                "grade": int(grade or 1),
            }

    def _adjust_material_delta(
        self,
        raw_name: str,
        delta: int,
        category: Optional[str] = None,
    ) -> None:
        clean_name = str(raw_name or "").strip()
        if not clean_name:
            return
        mk = _norm_key(clean_name)
        if not mk:
            return
        cur = int(self._inventory.get(mk, 0))
        self._inventory[mk] = max(0, cur + int(delta))
        if mk not in MATERIAL_META and mk not in self._meta_overrides:
            self._meta_overrides[mk] = {
                "name": clean_name,
                "category": category or "Manufactured",
                "grade": 1,
            }

    def update_from_journal_event(
        self,
        event_type: str,
        raw_event: Optional[Dict[str, Any]],
    ) -> bool:
        """Updates in-memory material counts from live Materials/Material*/EngineerCraft events."""
        if not isinstance(raw_event, dict):
            return False
        ev_low = str(event_type or raw_event.get("event") or "").strip().lower()

        with self._lock:
            if ev_low == "materials":
                for list_key, cat_name in (
                    ("Raw", "Raw"),
                    ("Manufactured", "Manufactured"),
                    ("Encoded", "Encoded"),
                ):
                    for item in (raw_event.get(list_key) or []):
                        if not isinstance(item, dict):
                            continue
                        disp = str(item.get("Name_Localised") or item.get("Name") or "").strip()
                        raw_id = str(item.get("Name") or "").strip()
                        cnt = int(item.get("Count") or 0)
                        if disp:
                            self._register_material_count(disp, cnt, category=cat_name)
                        if raw_id and _norm_key(raw_id) != _norm_key(disp):
                            self._register_material_count(raw_id, cnt, category=cat_name)
                self._has_live_materials = True
                return True

            if ev_low in ("shiplocker", "shiplockermaterials"):
                for list_key in ("Items", "Components", "Data", "Consumables"):
                    for item in (raw_event.get(list_key) or []):
                        if not isinstance(item, dict):
                            continue
                        disp = str(item.get("Name_Localised") or item.get("Name") or "").strip()
                        raw_id = str(item.get("Name") or "").strip()
                        cnt = int(item.get("Count") or 0)
                        if disp:
                            self._register_material_count(disp, cnt, category="Odyssey", grade=1)
                        if raw_id and _norm_key(raw_id) != _norm_key(disp):
                            self._register_material_count(raw_id, cnt, category="Odyssey", grade=1)
                self._has_live_materials = True
                return True

            if ev_low == "materialcollected":
                disp = str(raw_event.get("Name_Localised") or raw_event.get("Name") or "").strip()
                cat = str(raw_event.get("Category") or "").strip() or None
                cnt = int(raw_event.get("Count") or 0)
                if disp and cnt:
                    self._adjust_material_delta(disp, cnt, category=cat)
                    return True
                return False

            if ev_low == "materialdiscarded":
                disp = str(raw_event.get("Name_Localised") or raw_event.get("Name") or "").strip()
                cat = str(raw_event.get("Category") or "").strip() or None
                cnt = int(raw_event.get("Count") or 0)
                if disp and cnt:
                    self._adjust_material_delta(disp, -cnt, category=cat)
                    return True
                return False

            if ev_low == "materialtrade":
                paid = raw_event.get("Paid")
                received = raw_event.get("Received")
                changed = False
                if isinstance(paid, dict):
                    p_name = str(paid.get("Material_Localised") or paid.get("Material") or "").strip()
                    p_qty = int(paid.get("Quantity") or 0)
                    p_cat = str(paid.get("Category") or "").strip() or None
                    if p_name and p_qty:
                        self._adjust_material_delta(p_name, -p_qty, category=p_cat)
                        changed = True
                if isinstance(received, dict):
                    r_name = str(received.get("Material_Localised") or received.get("Material") or "").strip()
                    r_qty = int(received.get("Quantity") or 0)
                    r_cat = str(received.get("Category") or "").strip() or None
                    if r_name and r_qty:
                        self._adjust_material_delta(r_name, r_qty, category=r_cat)
                        changed = True
                return changed

            if ev_low == "engineercraft":
                changed = False
                for ing in (raw_event.get("Ingredients") or []):
                    if not isinstance(ing, dict):
                        continue
                    i_name = str(ing.get("Name_Localised") or ing.get("Name") or "").strip()
                    i_cnt = int(ing.get("Count") or 0)
                    if i_name and i_cnt:
                        self._adjust_material_delta(i_name, -i_cnt)
                        changed = True
                return changed

        return False

    def seed_from_profile_lines(self, material_lines: Optional[List[str]]) -> None:
        """Seeds inventory from `[Raw] Arsenic: 24` lines when no live Materials event has arrived yet."""
        if not isinstance(material_lines, list) or not material_lines:
            return
        with self._lock:
            if self._has_live_materials and self._inventory:
                return
            for raw_ln in material_lines:
                s = str(raw_ln or "").strip()
                m = re.match(r"^(?:\[([^\]]+)\]\s*)?(.+?):\s*(\d+)\s*$", s)
                if not m:
                    continue
                cat = (m.group(1) or "").strip() or None
                name = (m.group(2) or "").strip()
                cnt = int(m.group(3) or 0)
                if name:
                    self._register_material_count(name, cnt, category=cat)

    def get_inventory_snapshot(self) -> Dict[str, int]:
        """Returns a thread-safe normalized copy of live material inventory counts."""
        with self._lock:
            return dict(self._inventory)

    def get_have_count(self, material_key_or_name: str) -> int:
        mk = _norm_key(material_key_or_name)
        meta = MATERIAL_META.get(mk)
        with self._lock:
            if mk in self._inventory:
                return int(self._inventory[mk])
            if meta:
                canon_k = _norm_key(meta["name"])
                if canon_k in self._inventory:
                    return int(self._inventory[canon_k])
            return 0

    def _build_material_rows(self, need_map: Dict[str, int]) -> Tuple[List[Dict[str, Any]], int]:
        rows: List[Dict[str, Any]] = []
        fulfilled_count = 0
        for mk, need in need_map.items():
            meta = MATERIAL_META.get(mk) or self._meta_overrides.get(mk) or {"name": mk, "category": "Manufactured", "grade": 1}
            have = self.get_have_count(mk)
            missing = max(0, int(need) - have)
            fulfilled = missing == 0
            if fulfilled:
                fulfilled_count += 1
            rows.append({
                "key": mk,
                "name": meta["name"],
                "category": meta["category"],
                "grade": int(meta.get("grade") or 1),
                "have": have,
                "need": int(need),
                "missing": missing,
                "fulfilled": fulfilled,
            })
        rows.sort(key=lambda r: (1 if r["fulfilled"] else 0, r["category"], r["grade"], r["name"]))
        return rows, fulfilled_count

    def compute_shopping_diff(self, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Aggregates all pinned `items` into both deduplicated combined material
        requirements and per-blueprint material diffs against live inventory.
        """
        agg_need: Dict[str, int] = {}
        items_out: List[Dict[str, Any]] = []
        for item in (items or []):
            if not isinstance(item, dict):
                continue
            req = resolve_blueprint_materials(
                module_name=str(item.get("module_name") or ""),
                blueprint_name=str(item.get("blueprint_name") or ""),
                grade_from=int(item.get("grade_from") or 1),
                grade_to=int(item.get("grade_to") or 5),
                experimental_effect=str(item.get("experimental_effect") or ""),
                category=str(item.get("category") or "ship"),
            )
            item_need: Dict[str, int] = {}
            for mk, qty in req.items():
                meta = MATERIAL_META.get(mk)
                canon_k = _norm_key(meta["name"]) if meta else mk
                agg_need[canon_k] = agg_need.get(canon_k, 0) + int(qty)
                item_need[canon_k] = item_need.get(canon_k, 0) + int(qty)

            item_rows, item_ok = self._build_material_rows(item_need)
            item_copy = dict(item)
            item_copy["materials"] = item_rows
            item_copy["summary"] = {
                "total_materials": len(item_rows),
                "fulfilled_count": item_ok,
                "missing_count": len(item_rows) - item_ok,
            }
            items_out.append(item_copy)

        materials_out, fulfilled_count = self._build_material_rows(agg_need)
        return {
            "items": items_out,
            "materials": materials_out,
            "summary": {
                "pinned_count": len(items_out),
                "total_materials": len(materials_out),
                "fulfilled_count": fulfilled_count,
                "missing_count": len(materials_out) - fulfilled_count,
            },
        }


# Canonical Engineer Directory (Bubble, Witch Head, Colonia — Ship & Odyssey)
ENGINEERS_CATALOG: List[Dict[str, Any]] = [
    {
        "name": "Felicity Farseer", "type": "ship", "region": "Bubble",
        "system": "Deciat", "base": "Farseer Inc.", "coords": (122.625, -0.8125, -47.28125),
        "modules": {
            "frame shift drive": 5, "thrusters": 3, "power plant": 1,
            "detailed surface scanner": 5, "sensors": 3, "frame shift wake scanner": 3,
            "shield booster": 1,
        },
    },
    {
        "name": "Elvira Martuuk", "type": "ship", "region": "Bubble",
        "system": "Khun", "base": "Long Sight Base", "coords": (-171.59375, 19.96875, -56.96875),
        "modules": {
            "frame shift drive": 5, "shield generator": 3, "thrusters": 2, "shield cell bank": 1,
        },
    },
    {
        "name": "The Dweller", "type": "ship", "region": "Bubble",
        "system": "Wyrd", "base": "Black Hide", "coords": (-11.625, 31.53125, -3.9375),
        "modules": {
            "power distributor": 5, "pulse laser": 4, "burst laser": 3, "beam laser": 3,
        },
    },
    {
        "name": "Tod 'The Blaster' McQuinn", "type": "ship", "region": "Bubble",
        "system": "Wolf 397", "base": "Trophy Camp", "coords": (40.0, 79.21875, -10.40625),
        "modules": {
            "multi-cannon": 5, "rail gun": 5, "fragment cannon": 3, "cannon": 2,
        },
    },
    {
        "name": "Liz Ryder", "type": "ship", "region": "Bubble",
        "system": "Euryale", "base": "Demolition Unlimited", "coords": (72.90625, -109.75, 76.28125),
        "modules": {
            "missile rack": 5, "torpedo pylon": 5, "mine launcher": 3,
            "armour": 1, "hull reinforcement package": 1,
        },
    },
    {
        "name": "Lei Chung", "type": "ship", "region": "Bubble",
        "system": "Laksak", "base": "Trader's Rest", "coords": (-21.53125, -6.3125, 116.03125),
        "modules": {"shield generator": 5, "shield booster": 3},
    },
    {
        "name": "Selene Jean", "type": "ship", "region": "Bubble",
        "system": "Kuk", "base": "Prospector's Rest", "coords": (-21.28125, 69.09375, -11.96875),
        "modules": {"armour": 5, "bulkheads": 5, "hull reinforcement package": 5},
    },
    {
        "name": "Marco Qwent", "type": "ship", "region": "Bubble",
        "system": "Sirius", "base": "Qwent Research Base", "coords": (6.25, -1.28125, -5.75),
        "modules": {"power plant": 4, "power distributor": 3},
    },
    {
        "name": "Professor Palin", "type": "ship", "region": "Bubble",
        "system": "Arque", "base": "Abel Laboratory", "coords": (65.40625, 36.125, 61.53125),
        "modules": {"thrusters": 5, "frame shift drive": 3},
    },
    {
        "name": "Chloe Sedesi", "type": "ship", "region": "Witch Head",
        "system": "Shenve", "base": "Cinder Dock", "coords": (351.96875, -373.46875, -711.09375),
        "modules": {"thrusters": 5, "frame shift drive": 3},
    },
    {
        "name": "Hera Tani", "type": "ship", "region": "Bubble",
        "system": "Kuwemaki", "base": "The Jet's Hole", "coords": (127.0, -56.90625, -5.1875),
        "modules": {
            "power plant": 5, "detailed surface scanner": 5, "power distributor": 3, "fuel scoop": 3,
        },
    },
    {
        "name": "Didi Vatermann", "type": "ship", "region": "Bubble",
        "system": "Leesti", "base": "Vatermann LLC", "coords": (72.75, 48.75, 68.25),
        "modules": {"shield booster": 5, "shield generator": 3},
    },
    {
        "name": "Zacariah Nemo", "type": "ship", "region": "Bubble",
        "system": "Yoru", "base": "Nemo Cyber Party Base", "coords": (96.875, -83.875, 79.3125),
        "modules": {"fragment cannon": 5, "multi-cannon": 3, "plasma accelerator": 2},
    },
    {
        "name": "Juri Ishmaak", "type": "ship", "region": "Bubble",
        "system": "Giryak", "base": "Pater's Memorial", "coords": (13.09375, 45.78125, -38.90625),
        "modules": {
            "mine launcher": 5, "sensors": 5, "detailed surface scanner": 5,
            "frame shift wake scanner": 5, "manifest scanner": 5, "kill warrant scanner": 5,
            "missile rack": 3, "torpedo pylon": 3,
        },
    },
    {
        "name": "Broo Tarquin", "type": "ship", "region": "Bubble",
        "system": "Muang", "base": "Broo's Legacy", "coords": (27.71875, -102.53125, -58.3125),
        "modules": {"beam laser": 5, "burst laser": 5, "pulse laser": 5},
    },
    {
        "name": "The Sarge", "type": "ship", "region": "Bubble",
        "system": "Beta Hydri", "base": "The Beach", "coords": (-13.1875, -20.53125, -4.40625),
        "modules": {"cannon": 5, "limpet controller": 5, "rail gun": 3},
    },
    {
        "name": "Tiana Fortune", "type": "ship", "region": "Bubble",
        "system": "Achenar", "base": "Fortune's Loss", "coords": (67.5, -119.46875, 24.84375),
        "modules": {
            "limpet controller": 5, "frame shift interdictor": 5,
            "sensors": 5, "frame shift wake scanner": 5, "kill warrant scanner": 5,
        },
    },
    {
        "name": "Bill Turner", "type": "ship", "region": "Bubble",
        "system": "Alioth", "base": "Turner Metallics Inc", "coords": (-33.65625, 72.46875, -20.65625),
        "modules": {
            "plasma accelerator": 5, "sensors": 5, "detailed surface scanner": 5,
            "life support": 4, "cargo rack": 4, "afmu": 3, "refinery": 3,
        },
    },
    {
        "name": "Lori Jameson", "type": "ship", "region": "Bubble",
        "system": "Shinrarta Dezhra", "base": "Jameson Base", "coords": (55.71875, 17.59375, 27.15625),
        "modules": {
            "sensors": 5, "detailed surface scanner": 5, "shield cell bank": 4,
            "life support": 3, "fuel scoop": 3, "afmu": 3, "refinery": 3,
        },
    },
    {
        "name": "Ram Tah", "type": "ship", "region": "Bubble",
        "system": "Meene", "base": "Phoenix Base", "coords": (118.78125, -56.4375, -97.1875),
        "modules": {
            "chaff launcher": 5, "electronic countermeasure": 5, "heat sink launcher": 5,
            "point defence": 5, "limpet controller": 5,
        },
    },
    {
        "name": "Colonel Bris Dekker", "type": "ship", "region": "Bubble",
        "system": "Sol", "base": "Dekker's Yard", "coords": (0.0, 0.0, 0.0),
        "modules": {"frame shift interdictor": 4, "frame shift drive": 3},
    },
    {
        "name": "Mel Brandon", "type": "ship", "region": "Colonia",
        "system": "Luchtaine", "base": "The Brig", "coords": (-9532.09375, -906.84375, 19784.3125),
        "modules": {
            "frame shift drive": 5, "thrusters": 5, "shield generator": 5,
            "shield booster": 5, "shield cell bank": 5, "beam laser": 5,
            "burst laser": 5, "pulse laser": 5, "fragment cannon": 5,
        },
    },
    {
        "name": "Marsha Hicks", "type": "ship", "region": "Colonia",
        "system": "Tir", "base": "The Watchtower", "coords": (-9528.8125, -906.8125, 19808.0625),
        "modules": {
            "multi-cannon": 5, "cannon": 5, "rail gun": 5, "missile rack": 5,
            "mine launcher": 5, "torpedo pylon": 5, "limpet controller": 5,
            "fuel scoop": 5, "refinery": 5,
        },
    },
    {
        "name": "Petra Olmanova", "type": "ship", "region": "Colonia",
        "system": "Asura", "base": "Sanctuary", "coords": (-9540.96875, -911.09375, 19816.25),
        "modules": {
            "armour": 5, "hull reinforcement package": 5, "chaff launcher": 5,
            "electronic countermeasure": 5, "heat sink launcher": 5, "point defence": 5, "afmu": 3,
        },
    },
    {
        "name": "Etienne Dorn", "type": "ship", "region": "Colonia",
        "system": "Los", "base": "Kraken's Retreat", "coords": (-9521.40625, -916.25, 19800.71875),
        "modules": {
            "power plant": 5, "power distributor": 5, "life support": 5,
            "plasma accelerator": 5, "sensors": 5, "detailed surface scanner": 5,
        },
    },
    # Odyssey Suit & Weapon Engineers
    {
        "name": "Domino Green", "type": "suit", "region": "Bubble",
        "system": "Orishis", "base": "The Jackrabbit", "coords": (41.375, -67.625, 108.0625),
        "odyssey_mods": ("extra backpack capacity", "improved battery capacity", "quieter footsteps", "reduced tool consumption", "stowed reloading"),
    },
    {
        "name": "Hero Ferrari", "type": "suit", "region": "Bubble",
        "system": "Siris", "base": "Nevermore Terrace", "coords": (43.46875, -75.09375, 59.375),
        "odyssey_mods": ("increased air reserves", "combat movement speed", "increased sprint duration", "enhanced tracking", "stability"),
    },
    {
        "name": "Jude Navarro", "type": "suit", "region": "Bubble",
        "system": "Aurai", "base": "Marshall's Drift", "coords": (-12.90625, 103.59375, -77.34375),
        "odyssey_mods": ("damage resistance", "faster shield regen", "extra ammo capacity", "improved jump assist", "faster handling", "reload speed"),
    },
    {
        "name": "Kit Fowler", "type": "suit", "region": "Bubble",
        "system": "Capoya", "base": "The Last Call", "coords": (56.5, -91.21875, 45.75),
        "odyssey_mods": ("increased air reserves", "improved jump assist", "noise suppressor", "magazine size", "faster handling"),
    },
    {
        "name": "Terra Velasquez", "type": "suit", "region": "Bubble",
        "system": "Shou Xing", "base": "Rascal's Choice", "coords": (-13.15625, -45.78125, -162.78125),
        "odyssey_mods": ("night vision", "extra backpack capacity", "reduced tool consumption", "headshot damage", "stability", "stowed reloading"),
    },
    {
        "name": "Wellington Beck", "type": "suit", "region": "Bubble",
        "system": "Jolapa", "base": "Beck's Facility", "coords": (-134.8125, 18.8125, 15.0625),
        "odyssey_mods": ("damage resistance", "extra ammo capacity", "audio masking", "greater range", "hip fire accuracy", "scope"),
    },
    {
        "name": "Oden Geiger", "type": "suit", "region": "Bubble",
        "system": "Candiaei", "base": "Ankh's Promise", "coords": (5.09375, -73.0, 29.0),
        "odyssey_mods": ("night vision", "combat movement speed", "quieter footsteps", "greater range", "reload speed", "scope"),
    },
    {
        "name": "Yarden Bond", "type": "suit", "region": "Bubble",
        "system": "Bayan", "base": "Salamander Bank", "coords": (10.3125, 65.53125, -165.4375),
        "odyssey_mods": ("noise suppressor", "audio masking", "headshot damage", "hip fire accuracy", "magazine size"),
    },
    {
        "name": "Uma Laszlo", "type": "suit", "region": "Bubble",
        "system": "Xuane", "base": "Laszlo's Resolve", "coords": (122.78125, -10.40625, -70.1875),
        "odyssey_mods": ("damage resistance", "faster shield regen", "added melee damage", "increased sprint duration", "reduced tool consumption"),
    },
    {
        "name": "Baltanos", "type": "suit", "region": "Colonia",
        "system": "Deriso", "base": "The Divine Apparatus", "coords": (-9526.1875, -911.21875, 19810.4375),
        "odyssey_mods": ("night vision", "enhanced tracking", "quieter footsteps", "extra backpack capacity", "improved battery capacity", "improved jump assist", "added melee damage", "increased sprint duration"),
    },
    {
        "name": "Eleanor Bresa", "type": "suit", "region": "Colonia",
        "system": "Desy", "base": "Bresa Modifications", "coords": (-9526.0625, -902.5625, 19812.625),
        "odyssey_mods": ("audio masking", "noise suppressor", "magazine size", "reload speed", "stowed reloading", "greater range", "scope"),
    },
    {
        "name": "Rosa Dayette", "type": "suit", "region": "Colonia",
        "system": "Kojeara", "base": "Rosa's Shop", "coords": (-9535.125, -914.53125, 19801.75),
        "odyssey_mods": ("damage resistance", "faster shield regen", "night vision", "extra ammo capacity", "increased air reserves", "added melee damage", "increased sprint duration"),
    },
    {
        "name": "Yi Shen", "type": "suit", "region": "Colonia",
        "system": "Einheriar", "base": "Einheriar's Mirror", "coords": (-9535.4375, -911.09375, 19822.15625),
        "odyssey_mods": ("audio masking", "noise suppressor", "faster handling", "headshot damage", "hip fire accuracy", "greater range", "scope", "stability"),
    },
]

_ENGINEERS_BY_CANON_LOW: Dict[str, Dict[str, Any]] = {
    e["name"].lower(): e for e in ENGINEERS_CATALOG
}

ENGINEER_NAME_ALIASES: Dict[str, str] = {
    "lei cheung": "Lei Chung",
    "professor ishmael palin": "Professor Palin",
    "ishmael palin": "Professor Palin",
    "tod mcquinn": "Tod 'The Blaster' McQuinn",
    'tod "the blaster" mcquinn': "Tod 'The Blaster' McQuinn",
    "the blaster": "Tod 'The Blaster' McQuinn",
    "bris dekker": "Colonel Bris Dekker",
    "rosa's shop": "Rosa Dayette",
    "farseer inc": "Felicity Farseer",
    "abel laboratory": "Professor Palin",
    "the jet's hole": "Hera Tani",
    "cinder dock": "Chloe Sedesi",
    "long sight base": "Elvira Martuuk",
    "qwent research base": "Marco Qwent",
    "turner metallics": "Bill Turner",
    "jameson base": "Lori Jameson",
    "eidolon hold": "Yi Shen",
    "einheriar's mirror": "Yi Shen",
    "bresa modifications": "Eleanor Bresa",
    "the divine apparatus": "Baltanos",
    "black hide": "The Dweller",
    "demolition unlimited": "Liz Ryder",
    "trophy camp": "Tod 'The Blaster' McQuinn",
    "prospector's rest": "Selene Jean",
    "trader's rest": "Lei Chung",
    "pater's memorial": "Juri Ishmaak",
    "broo's legacy": "Broo Tarquin",
    "fortune's loss": "Tiana Fortune",
    "phoenix base": "Ram Tah",
    "dekker's yard": "Colonel Bris Dekker",
    "kraken's retreat": "Etienne Dorn",
    "the jackrabbit": "Domino Green",
    "nevermore terrace": "Hero Ferrari",
    "marshall's drift": "Jude Navarro",
    "the last call": "Kit Fowler",
    "rascal's choice": "Terra Velasquez",
    "beck facility": "Wellington Beck",
    "beck's facility": "Wellington Beck",
    "ankh's promise": "Oden Geiger",
    "salamander bank": "Yarden Bond",
    "laszlo's resolve": "Uma Laszlo",
    "kamitra cigars": "Hera Tani",
}


def canonicalize_engineer_name(raw_name: str) -> str:
    """Normalizes journal/lore/alias engineer names to the canonical ENGINEERS_CATALOG name."""
    s = str(raw_name or "").strip()
    if not s:
        return ""
    low = re.sub(r"\s+", " ", s.lower())
    if low in _ENGINEERS_BY_CANON_LOW:
        return _ENGINEERS_BY_CANON_LOW[low]["name"]
    if low in ENGINEER_NAME_ALIASES:
        return ENGINEER_NAME_ALIASES[low]
    # Handle trailing dot differences (e.g. "Farseer Inc.")
    trimmed = low.rstrip(".")
    if trimmed in _ENGINEERS_BY_CANON_LOW:
        return _ENGINEERS_BY_CANON_LOW[trimmed]["name"]
    if trimmed in ENGINEER_NAME_ALIASES:
        return ENGINEER_NAME_ALIASES[trimmed]
    return s


def find_catalog_engineer(name: str) -> Optional[Dict[str, Any]]:
    """Returns the ENGINEERS_CATALOG entry matching a canonical name or alias, or None."""
    canon = canonicalize_engineer_name(name)
    if not canon:
        return None
    return _ENGINEERS_BY_CANON_LOW.get(canon.lower())


def match_engineers_in_text(text: str, *, include_region_groups: bool = True) -> List[Dict[str, Any]]:
    """
    Finds engineers explicitly mentioned by canonical name or safe alias in `text`,
    and optionally includes region groups when 'engineer(s)' appears alongside
    'Colonia' or 'Witch Head'. Preserves deterministic order with no duplicates.
    """
    src = str(text or "")
    if not src.strip():
        return []
    low = src.lower()
    matched: List[Dict[str, Any]] = []
    seen: set = set()

    def _add(eng: Optional[Dict[str, Any]]) -> None:
        if not eng:
            return
        key = eng["name"].lower()
        if key not in seen:
            seen.add(key)
            matched.append(eng)

    # Check canonical names first (longer names first isn't needed for exact dedup,
    # word boundaries prevent partial word collisions).
    for eng in ENGINEERS_CATALOG:
        pat = r"(?<![a-z0-9])" + re.escape(eng["name"].lower()) + r"(?![a-z0-9])"
        if re.search(pat, low):
            _add(eng)

    for alias, canon in ENGINEER_NAME_ALIASES.items():
        pat = r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])"
        if re.search(pat, low):
            _add(_ENGINEERS_BY_CANON_LOW.get(canon.lower()))

    if include_region_groups and re.search(r"\bengineers?\b", low):
        if re.search(r"\bcolonia\b", low):
            for eng in ENGINEERS_CATALOG:
                if eng.get("region") == "Colonia":
                    _add(eng)
        if re.search(r"\bwitch\s+head\b", low):
            _add(_ENGINEERS_BY_CANON_LOW.get("chloe sedesi"))

    return matched


def _canonical_module_key(module_name: str) -> str:
    m = str(module_name or "").strip().lower()
    if m in ("fsd", "frame shift drive") or "frame shift drive" in m:
        return "frame shift drive"
    if "hull reinforcement" in m or m == "hrp":
        return "hull reinforcement package"
    if "shield booster" in m:
        return "shield booster"
    if "shield cell bank" in m or m == "scb":
        return "shield cell bank"
    if "shield generator" in m:
        return "shield generator"
    if "power distributor" in m:
        return "power distributor"
    if "power plant" in m:
        return "power plant"
    if "surface scanner" in m or m == "dss":
        return "detailed surface scanner"
    if "wake scanner" in m:
        return "frame shift wake scanner"
    if "interdictor" in m:
        return "frame shift interdictor"
    if "limpet" in m:
        return "limpet controller"
    if "multi-cannon" in m or "multicannon" in m:
        return "multi-cannon"
    if "fragment" in m or "frag cannon" in m:
        return "fragment cannon"
    if "rail gun" in m or "railgun" in m:
        return "rail gun"
    if "plasma" in m:
        return "plasma accelerator"
    if "beam laser" in m:
        return "beam laser"
    if "burst laser" in m:
        return "burst laser"
    if "pulse laser" in m:
        return "pulse laser"
    if "missile" in m:
        return "missile rack"
    if "torpedo" in m:
        return "torpedo pylon"
    if "mine launcher" in m:
        return "mine launcher"
    if "bulkhead" in m or "armour" in m or "armor" in m:
        return "armour"
    if "heat sink" in m:
        return "heat sink launcher"
    if "point def" in m:
        return "point defence"
    if "chaff" in m:
        return "chaff launcher"
    if "thruster" in m:
        return "thrusters"
    if "sensor" in m:
        return "sensors"
    if "afm" in m:
        return "afmu"
    if "fuel scoop" in m:
        return "fuel scoop"
    if "life support" in m:
        return "life support"
    if "refinery" in m:
        return "refinery"
    if "cargo rack" in m:
        return "cargo rack"
    return m


def resolve_engineers_for_shopping_list(
    items: List[Dict[str, Any]],
    *,
    region_preference: str = "Bubble",
) -> Dict[str, Any]:
    """Resolves unique required Engineers (system + planetary base) from pinned blueprints."""
    valid_items = [it for it in (items or []) if isinstance(it, dict) and (it.get("module_name") or it.get("blueprint_name") or it.get("engineer_name"))]
    if not valid_items:
        return {
            "success": False,
            "error": "No blueprints are currently pinned in your Engineering Shopping Cart. Pin blueprints first to plot an Engineer Tour.",
            "stops": [],
            "unresolved": [],
        }

    by_name_low = {e["name"].lower(): e for e in ENGINEERS_CATALOG}
    selected_by_name: Dict[str, Dict[str, Any]] = {}
    notes_by_name: Dict[str, List[str]] = {}
    unresolved: List[str] = []

    def _add_assignment(eng: Dict[str, Any], item: Dict[str, Any]) -> None:
        ename = eng["name"]
        selected_by_name.setdefault(ename, eng)
        mod_lbl = str(item.get("module_name") or "").strip()
        bp_lbl = str(item.get("blueprint_name") or "").strip()
        g_to = int(item.get("grade_to") or 0)
        part = f"{mod_lbl}: {bp_lbl}" if (mod_lbl and bp_lbl) else (bp_lbl or mod_lbl)
        if g_to > 0 and str(item.get("category") or "ship").lower() == "ship":
            part = f"{part} (G{g_to})"
        lst = notes_by_name.setdefault(ename, [])
        if part and part not in lst:
            lst.append(part)

    for item in valid_items:
        explicit_eng = str(item.get("engineer_name") or "").strip()
        if explicit_eng:
            eng = by_name_low.get(explicit_eng.lower())
            if eng is None:
                eng = next((e for e in ENGINEERS_CATALOG if explicit_eng.lower() in e["name"].lower()), None)
            if eng is not None:
                _add_assignment(eng, item)
                continue

        cat = str(item.get("category") or "ship").strip().lower()
        mod_key = _canonical_module_key(str(item.get("module_name") or ""))
        bp_low = str(item.get("blueprint_name") or "").strip().lower()
        req_grade = max(1, min(5, int(item.get("grade_to") or 5)))

        candidates: List[Tuple[Tuple[int, int, int, int], Dict[str, Any]]] = []
        for eng in ENGINEERS_CATALOG:
            if cat in ("suit", "weapon"):
                if eng["type"] != "suit":
                    continue
                omods = eng.get("odyssey_mods") or ()
                if not any(bp_low in om or om in bp_low for om in omods):
                    continue
                max_g = 1
            else:
                if eng["type"] != "ship":
                    continue
                mods_map = eng.get("modules") or {}
                max_g = int(mods_map.get(mod_key) or 0)
                if max_g <= 0:
                    for mk, mg in mods_map.items():
                        if mk in mod_key or mod_key in mk:
                            max_g = max(max_g, int(mg))
                if max_g <= 0:
                    continue

            covers_grade = 0 if max_g >= req_grade else 1
            region_rank = 0 if eng["region"].lower() == region_preference.lower() else 1
            already_picked = 0 if eng["name"] in selected_by_name else 1
            candidates.append(((covers_grade, region_rank, already_picked, -max_g), eng))

        if not candidates:
            unresolved.append(f"{item.get('module_name') or 'Unknown'} — {item.get('blueprint_name') or 'Unknown'}")
            continue

        candidates.sort(key=lambda pair: pair[0])
        _add_assignment(candidates[0][1], item)

    if not selected_by_name:
        return {
            "success": False,
            "error": "Could not match any pinned blueprints to known Engineers.",
            "stops": [],
            "unresolved": unresolved,
        }

    stops: List[Dict[str, Any]] = []
    for ename, eng in selected_by_name.items():
        bp_notes = ", ".join(notes_by_name.get(ename) or [])
        stops.append({
            "system": eng["system"],
            "station": eng["base"],
            "label": f"Engineer: {ename}",
            "purpose": f"Engineer: {ename}",
            "notes": bp_notes,
            "pad_size": "L",
            "coords": eng.get("coords"),
        })

    return {
        "success": True,
        "stops": stops,
        "engineer_count": len(stops),
        "unresolved": unresolved,
    }
