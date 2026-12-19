"""HelpNear prototype: settings.

The prototype runs all databases on one computer, but every database is a
separate SQLite file in its own folder ("node"). In production every node
would be a separate server.
"""
import os
from typing import NamedTuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")

# Central database (accounts, identity checks, organisations, categories,
# regions). Replicated eagerly: every write goes to both copies at once.
CENTRAL_PRIMARY = os.path.join(DATA_DIR, "node_central", "central.db")
CENTRAL_BACKUP = os.path.join(DATA_DIR, "node_central_backup", "central.db")


class Region(NamedTuple):
    name: str
    main_city: str
    backup_region: str  # neighbour whose node keeps the backup copy


# The real design has 22 regions (21 wellbeing services counties + Helsinki).
# The prototype uses 6 of them; adding a region is one line here plus its
# municipalities below.
REGIONS: dict[str, Region] = {
    "HEL": Region("Helsinki", "Helsinki", "UUS"),
    "UUS": Region("Uusimaa", "Espoo", "HEL"),
    "VAR": Region("Varsinais-Suomi", "Turku", "PIR"),
    "PIR": Region("Pirkanmaa", "Tampere", "VAR"),
    "EKA": Region("Etelä-Karjala", "Lappeenranta", "UUS"),
    "POP": Region("Pohjois-Pohjanmaa", "Oulu", "PIR"),
}

# Districts of every town with the approximate centre of each district as
# (latitude, longitude). The forms, the mock data and the maps all use this.
# The map shows only these centres, so a request's exact address never leaves
# the server until a volunteer has accepted it.
DISTRICTS: dict[str, dict[str, dict[str, tuple[float, float]]]] = {
    "HEL": {
        "Helsinki": {
            "Kruununhaka": (60.1725, 24.9555), "Kaartinkaupunki": (60.1650, 24.9480),
            "Punavuori": (60.1610, 24.9390), "Eira": (60.1565, 24.9385),
            "Ullanlinna": (60.1600, 24.9480), "Kamppi": (60.1685, 24.9316),
            "Etu-Töölö": (60.1745, 24.9255), "Töölö": (60.1840, 24.9200),
            "Ruoholahti": (60.1625, 24.9140), "Lauttasaari": (60.1580, 24.8740),
            "Munkkiniemi": (60.1980, 24.8800), "Meilahti": (60.1900, 24.9070),
            "Pasila": (60.1990, 24.9330), "Kallio": (60.1841, 24.9500),
            "Sörnäinen": (60.1870, 24.9620), "Vallila": (60.1950, 24.9540),
            "Kumpula": (60.2090, 24.9620), "Arabianranta": (60.2070, 24.9800),
            "Käpylä": (60.2150, 24.9500), "Oulunkylä": (60.2290, 24.9650),
            "Haaga": (60.2210, 24.8960), "Pitäjänmäki": (60.2210, 24.8600),
            "Kannelmäki": (60.2400, 24.8800), "Malmi": (60.2510, 25.0110),
            "Pukinmäki": (60.2450, 24.9900), "Tapanila": (60.2640, 25.0280),
            "Puistola": (60.2730, 25.0390), "Jakomäki": (60.2560, 25.0790),
            "Viikki": (60.2250, 25.0170), "Pihlajamäki": (60.2370, 25.0130),
            "Herttoniemi": (60.1950, 25.0300), "Kulosaari": (60.1860, 25.0070),
            "Laajasalo": (60.1720, 25.0450), "Myllypuro": (60.2240, 25.0730),
            "Kontula": (60.2360, 25.0820), "Itäkeskus": (60.2100, 25.0810),
            "Mellunmäki": (60.2380, 25.1100), "Vuosaari": (60.2090, 25.1440),
        },
    },
    "UUS": {
        "Espoo": {
            "Tapiola": (60.1750, 24.8050), "Otaniemi": (60.1850, 24.8280),
            "Westend": (60.1640, 24.8100), "Niittykumpu": (60.1710, 24.7650),
            "Olari": (60.1700, 24.7400), "Matinkylä": (60.1600, 24.7400),
            "Espoonlahti": (60.1480, 24.6600), "Kivenlahti": (60.1500, 24.6400),
            "Leppävaara": (60.2190, 24.8130), "Kilo": (60.2200, 24.7800),
            "Espoon keskus": (60.2050, 24.6560), "Kauklahti": (60.1920, 24.5970),
        },
        "Vantaa": {
            "Tikkurila": (60.2920, 25.0440), "Myyrmäki": (60.2610, 24.8540),
            "Martinlaakso": (60.2780, 24.8490), "Kivistö": (60.3160, 24.8490),
            "Aviapolis": (60.3020, 24.9600), "Hakunila": (60.2770, 25.1100),
            "Koivukylä": (60.3230, 25.0600), "Korso": (60.3510, 25.0880),
        },
        "Porvoo": {"Keskusta": (60.3930, 25.6650)},
        "Kerava": {"Keskusta": (60.4030, 25.1050)},
        "Lohja": {"Keskusta": (60.2490, 24.0650)},
    },
    "VAR": {
        "Turku": {
            "Keskusta": (60.4510, 22.2670), "Port Arthur": (60.4400, 22.2550),
            "Martti": (60.4420, 22.2700), "Kupittaa": (60.4500, 22.2950),
            "Nummi": (60.4600, 22.3050), "Halinen": (60.4700, 22.3100),
            "Varissuo": (60.4460, 22.3510), "Runosmäki": (60.4900, 22.2400),
            "Pansio": (60.4420, 22.1650), "Hirvensalo": (60.4200, 22.2200),
        },
        "Raisio": {"Keskusta": (60.4860, 22.1690)},
        "Naantali": {"Keskusta": (60.4680, 22.0260)},
        "Kaarina": {"Keskusta": (60.4070, 22.3700), "Piikkiö": (60.4250, 22.5170)},
        "Salo": {"Keskusta": (60.3840, 23.1260)},
    },
    "PIR": {
        "Tampere": {
            "Keskusta": (61.4980, 23.7610), "Amuri": (61.5000, 23.7450),
            "Pispala": (61.5050, 23.7120), "Tammela": (61.5040, 23.7800),
            "Kaleva": (61.5000, 23.8000), "Lielahti": (61.5150, 23.6800),
            "Tesoma": (61.5000, 23.6200), "Hervanta": (61.4500, 23.8500),
            "Kaukajärvi": (61.4800, 23.8700), "Linnainmaa": (61.5130, 23.8400),
            "Takahuhti": (61.5230, 23.8250), "Härmälä": (61.4650, 23.7480),
            "Peltolammi": (61.4560, 23.7650), "Multisilta": (61.4500, 23.7300),
        },
        "Pirkkala": {"Keskusta": (61.4650, 23.6450)},
        "Nokia": {"Keskusta": (61.4780, 23.5080)},
        "Ylöjärvi": {"Keskusta": (61.5560, 23.5960)},
        "Kangasala": {"Keskusta": (61.4640, 24.0650)},
    },
    "EKA": {
        "Lappeenranta": {
            "Keskusta": (61.0590, 28.1870), "Skinnari": (61.0700, 28.1500),
            "Kourula": (61.0480, 28.1650), "Sammonlahti": (61.0400, 28.1200),
            "Lavola": (61.0520, 28.2120), "Pallo": (61.0680, 28.2200),
            "Lauritsala": (61.0700, 28.2600), "Joutseno": (61.1180, 28.5000),
        },
        "Imatra": {"Keskusta": (61.1930, 28.7760), "Vuoksenniska": (61.2190, 28.8070),
                   "Mansikkala": (61.1720, 28.7700)},
        "Luumäki": {"Taavetti": (60.9220, 27.5600)},
    },
    "POP": {
        "Oulu": {
            "Keskusta": (65.0120, 25.4710), "Raksila": (65.0110, 25.4950),
            "Tuira": (65.0250, 25.4650), "Toppila": (65.0400, 25.4450),
            "Linnanmaa": (65.0590, 25.4670), "Pateniemi": (65.0700, 25.4000),
            "Höyhtyä": (64.9980, 25.4900), "Kaukovainio": (64.9850, 25.5150),
            "Kaakkuri": (64.9600, 25.5200), "Haukipudas": (65.1770, 25.3520),
        },
        "Kempele": {"Keskusta": (64.9120, 25.5080)},
        "Raahe": {"Keskusta": (64.6830, 24.4790)},
    },
}

# Municipality: districts, for the forms and the mock data.
MUNICIPALITIES: dict[str, dict[str, list[str]]] = {
    region_id: {town: list(districts) for town, districts in towns.items()}
    for region_id, towns in DISTRICTS.items()}

# (town, district): centre, for the maps.
DISTRICT_CENTRES: dict[tuple[str, str], tuple[float, float]] = {
    (town, district): centre
    for towns in DISTRICTS.values()
    for town, districts in towns.items()
    for district, centre in districts.items()}


def region_primary_path(region_id: str) -> str:
    """Path of a region's primary copy, which lives on the region's own node.

    Args:
        region_id: region code, e.g. "PIR".
    Returns:
        Absolute path of the SQLite file.
    """
    return os.path.join(DATA_DIR, f"node_{region_id}", f"region_{region_id}.db")


def region_backup_path(region_id: str) -> str:
    """Path of a region's backup copy, which lives on the neighbour region's node.

    Args:
        region_id: region code, e.g. "PIR".
    Returns:
        Absolute path of the SQLite file.
    """
    backup_node = REGIONS[region_id].backup_region
    return os.path.join(DATA_DIR, f"node_{backup_node}", f"backup_of_{region_id}.db")


# Lazy replication: a change is copied to the backup only after this many
# seconds. Stands in for network delay and batch replication.
REPLICATION_LAG_SECONDS = 5

# How often the background replication worker wakes up (seconds).
REPLICATION_INTERVAL_SECONDS = 1

# Only signs the Flask session cookie. Set HELPNEAR_SECRET_KEY outside the demo.
SECRET_KEY = os.environ.get("HELPNEAR_SECRET_KEY", "helpnear-prototype")
