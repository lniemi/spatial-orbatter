"""ORBAT Mapper's time and date formats (stores/timeFormatStore.ts): the scenario's
clock and the map's (track stamps) each written as ISO 8601, localized with a date and
time style, or as a military date-time group, kept for this user in QGIS's settings."""

from __future__ import annotations

import json

from qgis.PyQt.QtCore import QDateTime, QLocale, QTimeZone

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.timeline.projection import format_time as iso_time

TIME_FORMATS = (("iso", "ISO 8601"), ("local", "Localized"), ("military", "Military DTG"))
STYLES = (("full", "Full"), ("long", "Long"), ("medium", "Medium"), ("short", "Short"))
#: Intl.DateTimeFormat's styles in US English, the browser locale the web app formats
#: with unless told otherwise.
DATE_PATTERNS = {"full": "dddd, MMMM d, yyyy", "long": "MMMM d, yyyy", "medium": "MMM d, yyyy", "short": "M/d/yy"}
TIME_PATTERNS = {"full": "h:mm:ss AP t", "long": "h:mm:ss AP t", "medium": "h:mm:ss AP", "short": "h:mm AP"}
QT_STYLES = {
    "full": QLocale.FormatType.LongFormat,
    "long": QLocale.FormatType.LongFormat,
    "medium": QLocale.FormatType.ShortFormat,
    "short": QLocale.FormatType.NarrowFormat,
}
#: LanguageSelect.vue: the locales the localized format can be asked for.
LANGUAGES = (
    ("", "Default locale"),
    ("af", "Afrikaans"),
    ("sq", "Albanian - shqip"),
    ("am", "Amharic - አማርኛ"),
    ("ar", "Arabic - العربية"),
    ("an", "Aragonese - aragonés"),
    ("hy", "Armenian - հայերեն"),
    ("ast", "Asturian - asturianu"),
    ("az", "Azerbaijani - azərbaycan dili"),
    ("eu", "Basque - euskara"),
    ("be", "Belarusian - беларуская"),
    ("bn", "Bengali - বাংলা"),
    ("bs", "Bosnian - bosanski"),
    ("br", "Breton - brezhoneg"),
    ("bg", "Bulgarian - български"),
    ("ca", "Catalan - català"),
    ("ckb", "Central Kurdish - کوردی (دەستنوسی عەرەبی)"),
    ("zh", "Chinese - 中文"),
    ("zh-HK", "Chinese (Hong Kong) - 中文（香港）"),
    ("zh-CN", "Chinese (Simplified) - 中文（简体）"),
    ("zh-TW", "Chinese (Traditional) - 中文（繁體）"),
    ("co", "Corsican"),
    ("hr", "Croatian - hrvatski"),
    ("cs", "Czech - čeština"),
    ("da", "Danish - dansk"),
    ("nl", "Dutch - Nederlands"),
    ("en", "English"),
    ("en-AU", "English (Australia)"),
    ("en-CA", "English (Canada)"),
    ("en-IN", "English (India)"),
    ("en-NZ", "English (New Zealand)"),
    ("en-ZA", "English (South Africa)"),
    ("en-GB", "English (United Kingdom)"),
    ("en-US", "English (United States)"),
    ("eo", "Esperanto - esperanto"),
    ("et", "Estonian - eesti"),
    ("fo", "Faroese - føroyskt"),
    ("fil", "Filipino"),
    ("fi", "Finnish - suomi"),
    ("fr", "French - français"),
    ("fr-CA", "French (Canada) - français (Canada)"),
    ("fr-FR", "French (France) - français (France)"),
    ("fr-CH", "French (Switzerland) - français (Suisse)"),
    ("gl", "Galician - galego"),
    ("ka", "Georgian - ქართული"),
    ("de", "German - Deutsch"),
    ("de-AT", "German (Austria) - Deutsch (Österreich)"),
    ("de-DE", "German (Germany) - Deutsch (Deutschland)"),
    ("de-LI", "German (Liechtenstein) - Deutsch (Liechtenstein)"),
    ("de-CH", "German (Switzerland) - Deutsch (Schweiz)"),
    ("el", "Greek - Ελληνικά"),
    ("gn", "Guarani"),
    ("gu", "Gujarati - ગુજરાતી"),
    ("ha", "Hausa"),
    ("haw", "Hawaiian - ʻŌlelo Hawaiʻi"),
    ("he", "Hebrew - עברית"),
    ("hi", "Hindi - हिन्दी"),
    ("hu", "Hungarian - magyar"),
    ("is", "Icelandic - íslenska"),
    ("id", "Indonesian - Indonesia"),
    ("ia", "Interlingua"),
    ("ga", "Irish - Gaeilge"),
    ("it", "Italian - italiano"),
    ("it-IT", "Italian (Italy) - italiano (Italia)"),
    ("it-CH", "Italian (Switzerland) - italiano (Svizzera)"),
    ("ja", "Japanese - 日本語"),
    ("kn", "Kannada - ಕನ್ನಡ"),
    ("kk", "Kazakh - қазақ тілі"),
    ("km", "Khmer - ខ្មែរ"),
    ("ko", "Korean - 한국어"),
    ("ku", "Kurdish - Kurdî"),
    ("ky", "Kyrgyz - кыргызча"),
    ("lo", "Lao - ລາວ"),
    ("la", "Latin"),
    ("lv", "Latvian - latviešu"),
    ("ln", "Lingala - lingála"),
    ("lt", "Lithuanian - lietuvių"),
    ("mk", "Macedonian - македонски"),
    ("ms", "Malay - Bahasa Melayu"),
    ("ml", "Malayalam - മലയാളം"),
    ("mt", "Maltese - Malti"),
    ("mr", "Marathi - मराठी"),
    ("mn", "Mongolian - монгол"),
    ("ne", "Nepali - नेपाली"),
    ("no", "Norwegian - norsk"),
    ("nb", "Norwegian Bokmål - norsk bokmål"),
    ("nn", "Norwegian Nynorsk - nynorsk"),
    ("oc", "Occitan"),
    ("or", "Oriya - ଓଡ଼ିଆ"),
    ("om", "Oromo - Oromoo"),
    ("ps", "Pashto - پښتو"),
    ("fa", "Persian - فارسی"),
    ("pl", "Polish - polski"),
    ("pt", "Portuguese - português"),
    ("pt-BR", "Portuguese (Brazil) - português (Brasil)"),
    ("pt-PT", "Portuguese (Portugal) - português (Portugal)"),
    ("pa", "Punjabi - ਪੰਜਾਬੀ"),
    ("qu", "Quechua"),
    ("ro", "Romanian - română"),
    ("mo", "Romanian (Moldova) - română (Moldova)"),
    ("rm", "Romansh - rumantsch"),
    ("ru", "Russian - русский"),
    ("gd", "Scottish Gaelic"),
    ("sr", "Serbian - српски"),
    ("sh", "Serbo-Croatian - Srpskohrvatski"),
    ("sn", "Shona - chiShona"),
    ("sd", "Sindhi"),
    ("si", "Sinhala - සිංහල"),
    ("sk", "Slovak - slovenčina"),
    ("sl", "Slovenian - slovenščina"),
    ("so", "Somali - Soomaali"),
    ("st", "Southern Sotho"),
    ("es", "Spanish - español"),
    ("es-AR", "Spanish (Argentina) - español (Argentina)"),
    ("es-419", "Spanish (Latin America) - español (Latinoamérica)"),
    ("es-MX", "Spanish (Mexico) - español (México)"),
    ("es-ES", "Spanish (Spain) - español (España)"),
    ("es-US", "Spanish (United States) - español (Estados Unidos)"),
    ("su", "Sundanese"),
    ("sw", "Swahili - Kiswahili"),
    ("sv", "Swedish - svenska"),
    ("tg", "Tajik - тоҷикӣ"),
    ("ta", "Tamil - தமிழ்"),
    ("tt", "Tatar"),
    ("te", "Telugu - తెలుగు"),
    ("th", "Thai - ไทย"),
    ("ti", "Tigrinya - ትግርኛ"),
    ("to", "Tongan - lea fakatonga"),
    ("tr", "Turkish - Türkçe"),
    ("tk", "Turkmen"),
    ("tw", "Twi"),
    ("uk", "Ukrainian - українська"),
    ("ur", "Urdu - اردو"),
    ("ug", "Uyghur"),
    ("uz", "Uzbek - o‘zbek"),
    ("vi", "Vietnamese - Tiếng Việt"),
    ("wa", "Walloon - wa"),
    ("cy", "Welsh - Cymraeg"),
    ("fy", "Western Frisian"),
    ("xh", "Xhosa"),
    ("yi", "Yiddish"),
    ("yo", "Yoruba - Èdè Yorùbá"),
    ("zu", "Zulu - isiZulu"),
)
#: UTC2MILITARY: the zone letter of a whole-hour offset.
MILITARY_LETTERS = {
    **{-offset: letter for offset, letter in zip(range(1, 13), "NOPQRSTUVWXY")},
    0: "Z",
    **{offset: letter for offset, letter in zip(range(1, 13), "ABCDEFGHIKLM")},
}


def load(key: str) -> dict:
    """The stored settings of one formatter, the defaults for anything missing."""
    defaults = json.loads(Settings.DEFAULTS[key])
    try:
        stored = json.loads(Settings.get_setting(key) or "{}")
    except ValueError:
        stored = {}
    return {**defaults, **{k: v for k, v in (stored or {}).items() if k in defaults}}


def save(key: str, settings: dict) -> None:
    Settings.set_setting(key, json.dumps(settings))


def _zone(time_zone: str) -> QTimeZone:
    zone = QTimeZone(time_zone.encode())
    return zone if zone.isValid() else QTimeZone(b"UTC")


def military_dtg(timestamp: int, time_zone: str) -> str:
    """formatDTG: DDHHmm, the zone letter, MMMYY, in capitals."""
    moment = QDateTime.fromMSecsSinceEpoch(int(timestamp), _zone(time_zone))
    letter = MILITARY_LETTERS.get(round(moment.offsetFromUtc() / 3600), "Z")
    english = QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)
    return english.toString(moment, f"ddHHmm'{letter}'MMMyy").upper()


def format_moment(timestamp: int, time_zone: str, settings: dict, date_only: bool = False) -> str:
    """createFormatter: the timestamp in the scenario's zone as the settings say."""
    kind = settings.get("timeFormat") or "local"
    if kind == "iso":
        text = iso_time(int(timestamp), time_zone)
        return text.split("T")[0] if date_only else text
    if kind == "military":
        return military_dtg(timestamp, time_zone)
    moment = QDateTime.fromMSecsSinceEpoch(int(timestamp), _zone(time_zone))
    date_style, time_style = settings.get("dateStyle") or "medium", settings.get("timeStyle") or "short"
    locale_name = (settings.get("locale") or "").replace("-", "_")
    if not locale_name or locale_name.lower().startswith("en_us"):
        english = QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)
        date = english.toString(moment, DATE_PATTERNS.get(date_style, DATE_PATTERNS["medium"]))
        if date_only:
            return date
        return f"{date}, {english.toString(moment, TIME_PATTERNS.get(time_style, TIME_PATTERNS['short']))}"
    locale = QLocale(locale_name)
    date = locale.toString(moment.date(), QT_STYLES.get(date_style, QLocale.FormatType.ShortFormat))
    if date_only:
        return date
    return f"{date} {locale.toString(moment.time(), QT_STYLES.get(time_style, QLocale.FormatType.ShortFormat))}"
