"""Language code normalisation (everything becomes ISO 639-2/T, e.g. ``ron``)."""

from __future__ import annotations

# canonical code: (aliases, display name)
_LANGUAGES: dict[str, tuple[str, str]] = {
    "ron": ("ro rum romanian romana română", "Romanian"),
    "eng": ("en english", "English"),
    "fra": ("fr fre french francais", "French"),
    "deu": ("de ger german deutsch", "German"),
    "spa": ("es spanish espanol castellano", "Spanish"),
    "ita": ("it italian italiano", "Italian"),
    "por": ("pt portuguese", "Portuguese"),
    "nld": ("nl dut dutch", "Dutch"),
    "hun": ("hu hungarian magyar", "Hungarian"),
    "bul": ("bg bulgarian", "Bulgarian"),
    "srp": ("sr scc serbian", "Serbian"),
    "hrv": ("hr scr croatian", "Croatian"),
    "slv": ("sl slovenian", "Slovenian"),
    "slk": ("sk slo slovak", "Slovak"),
    "ces": ("cs cze czech", "Czech"),
    "pol": ("pl polish", "Polish"),
    "rus": ("ru russian", "Russian"),
    "ukr": ("uk ukrainian", "Ukrainian"),
    "ell": ("el gre greek", "Greek"),
    "tur": ("tr turkish", "Turkish"),
    "swe": ("sv swedish", "Swedish"),
    "nor": ("no nob nb norwegian", "Norwegian"),
    "dan": ("da danish", "Danish"),
    "fin": ("fi finnish", "Finnish"),
    "heb": ("he hebrew", "Hebrew"),
    "ara": ("ar arabic", "Arabic"),
    "jpn": ("ja japanese", "Japanese"),
    "kor": ("ko korean", "Korean"),
    "zho": ("zh chi chinese", "Chinese"),
    "hin": ("hi hindi", "Hindi"),
}

_ALIASES = {alias: code for code, (aliases, _) in _LANGUAGES.items() for alias in aliases.split()}
_ALIASES |= {code: code for code in _LANGUAGES}


def normalize(value: str | None) -> str | None:
    """Return the canonical three-letter code, or None if undeclared/unknown."""
    if not value:
        return None
    value = value.strip().lower().replace("_", "-")
    return _ALIASES.get(value) or _ALIASES.get(value.split("-")[0])


def display_name(code: str) -> str:
    return _LANGUAGES[code][1] if code in _LANGUAGES else code


def two_letter(code: str) -> str:
    """BCP-47 style code used by HLS and XMLTV (``ron`` -> ``ro``)."""
    if code in _LANGUAGES:
        return _LANGUAGES[code][0].split()[0]
    return code


def known() -> dict[str, str]:
    """Every language with its name."""
    return {code: name for code, (_, name) in _LANGUAGES.items()}
