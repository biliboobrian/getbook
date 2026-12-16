"""Licences déclarées par les sources, gérées depuis l'administration.

Le bouton ⬇ Télécharger n'est pas conditionné par la licence : la licence est celle déclarée
par la source (champ « license » de yt-dlp), sous des formes variées : « Creative Commons
Attribution license (reuse allowed) » (YouTube), « https://creativecommons.org/licenses/by-nc-sa/3.0/ »
(Vimeo, archive.org), « cc-by-nc » (SoundCloud)… Elle est ramenée à l'une des licences libres
connues ci-dessous pour l'afficher. L'administration peut exiger une licence libre (require_license),
choisir lesquelles sont acceptées et ajouter des synonymes ; une licence non libre (tous droits
réservés, licence standard) n'est jamais acceptée comme licence libre."""
import re

from pydantic import BaseModel, Field, field_validator, model_validator

# Licences libres reconnues : clé -> (libellé, description)
LICENSES: dict[str, tuple[str, str]] = {
    "pd": ("Domaine public", "œuvre libre de droits (LibriVox, Public Domain Mark)"),
    "cc0": ("CC0", "renonciation à tous les droits"),
    "cc-by": ("CC BY", "réutilisation libre, en citant l'auteur"),
    "cc-by-sa": ("CC BY-SA", "citer l'auteur, partage dans les mêmes conditions"),
    "cc-by-nd": ("CC BY-ND", "citer l'auteur, pas de modification"),
    "cc-by-nc": ("CC BY-NC", "citer l'auteur, pas d'utilisation commerciale"),
    "cc-by-nc-sa": ("CC BY-NC-SA", "pas d'utilisation commerciale, partage dans les mêmes conditions"),
    "cc-by-nc-nd": ("CC BY-NC-ND", "pas d'utilisation commerciale ni de modification"),
    "lal": ("Licence Art Libre", "équivalent de CC BY-SA"),
}

# Mentions d'une licence non libre : jamais acceptée, ni utilisable comme synonyme
PROPRIETARY = ("all rights reserved", "all-rights-reserved", "tous droits réservés", "tous droits reserves",
               "standard youtube license", "licence youtube standard", "standard license", "licence standard",
               "copyright", "©", "proprietary", "propriétaire")
FORBIDDEN_IN_MARKER = ("all rights", "all-rights", "tous droits", "standard", "copyright", "©", "propri")


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def detect(license: str | None) -> str | None:
    """Licence libre connue correspondant au texte de la source, ou None."""
    s = _norm(license or "")
    if not s or any(p in s for p in PROPRIETARY):
        return None
    if "publicdomain/zero" in s or re.search(r"\bcc0\b", s) or "cc-zero" in s:
        return "cc0"
    if any(m in s for m in ("public domain", "publicdomain", "domaine public", "no rights reserved",
                            "no-rights-reserved", "no known copyright")):
        return "pd"
    if "art libre" in s or "artlibre" in s or "free art licen" in s:
        return "lal"
    tokens = set(re.findall(r"[a-z]+", s))
    if not ("creative commons" in s or "creativecommons" in s or re.match(r"^(cc[ -])?by\b", s)):
        return None
    nc = "nc" in tokens or any(m in s for m in ("noncommercial", "non-commercial", "non commercial"))
    nd = "nd" in tokens or any(m in s for m in ("noderiv", "no derivative", "no-derivative"))
    sa = "sa" in tokens or any(m in s for m in ("sharealike", "share alike", "share-alike"))
    return "cc-by" + ("-nc" if nc else "") + ("-nd" if nd else "-sa" if sa else "")


def _non_free(text: str) -> bool:
    t = _norm(text)
    return any(f in t for f in FORBIDDEN_IN_MARKER) or any(p in t for p in PROPRIETARY)


class LicenseRule(BaseModel):
    """Licence connue (clé de LICENSES) ou ajoutée depuis l'administration (custom)."""
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")
    enabled: bool = True
    # textes qui la désignent : synonymes d'une licence connue, ou seule façon de
    # reconnaître une licence ajoutée
    markers: list[str] = Field(default_factory=list, max_length=30)
    custom: bool = False
    label: str = Field(default="", max_length=60)
    description: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _check_rule(self) -> "LicenseRule":
        if not self.custom:
            if self.key not in LICENSES:
                raise ValueError(f"licence inconnue : {self.key}")
            self.label, self.description = LICENSES[self.key]
            return self
        if self.key in LICENSES:
            raise ValueError(f"identifiant « {self.key} » déjà utilisé par une licence connue")
        self.label, self.description = self.label.strip(), self.description.strip()
        if not self.label:
            raise ValueError("licence ajoutée : un nom est obligatoire")
        if _non_free(self.label) or _non_free(self.description):
            raise ValueError(f"« {self.label} » : une licence non libre ne peut pas être ajoutée")
        if not self.markers:
            raise ValueError(f"« {self.label} » : au moins un texte de reconnaissance")
        return self

    @field_validator("markers")
    @classmethod
    def _check_markers(cls, markers: list[str]) -> list[str]:
        out: list[str] = []
        for m in markers:
            m = _norm(m)
            if not m:
                continue
            if len(m) < 4 or len(m) > 100:
                raise ValueError(f"synonyme « {m} » : entre 4 et 100 caractères")
            if any(f in m for f in FORBIDDEN_IN_MARKER) or any(m in p for p in PROPRIETARY):
                raise ValueError(f"synonyme « {m} » : désigne une licence non libre")
            if m not in out:
                out.append(m)
        return out


class LicensePolicy(BaseModel):
    rules: list[LicenseRule]
    # Par défaut le bouton ⬇ Télécharger est proposé sur tous les liens pris en charge, sans
    # condition de licence : la licence déclarée par la source est seulement affichée à côté.
    # Coché dans l'administration, il faut en plus une licence acceptée ci-dessous.
    require_license: bool = False

    @field_validator("rules")
    @classmethod
    def _complete(cls, rules: list[LicenseRule]) -> list[LicenseRule]:
        """Une règle par licence connue, dans l'ordre de LICENSES, puis les licences ajoutées."""
        by_key = {r.key: r for r in rules if not r.custom}
        custom: list[LicenseRule] = []
        for r in rules:
            if r.custom:
                if any(c.key == r.key for c in custom):
                    raise ValueError(f"identifiant « {r.key} » en double")
                custom.append(r)
        if len(custom) > 50:
            raise ValueError("50 licences ajoutées au maximum")
        return [by_key.get(k) or LicenseRule(key=k) for k in LICENSES] + custom

    def classify(self, license: str | None) -> str | None:
        found = detect(license)
        if found or not license or any(p in _norm(license) for p in PROPRIETARY):
            return found
        s = _norm(license)
        return next((r.key for r in self.rules if any(m in s for m in r.markers)), None)

    def verdict(self, license: str | None) -> tuple[bool, str | None]:
        """(téléchargement autorisé, raison du refus)."""
        if not self.require_license:
            return True, None
        if not (license or "").strip():
            return False, "licence non indiquée par la source"
        key = self.classify(license)
        if key is None:
            return False, "pas de licence libre reconnue (Creative Commons / domaine public)"
        rule = next(r for r in self.rules if r.key == key)
        if not rule.enabled:
            return False, f"licence {rule.label} non acceptée"
        return True, None

    @property
    def version(self) -> str:
        return self.model_dump_json()


DEFAULT_POLICY = LicensePolicy(rules=[])


# ---------- vues pour l'administration ----------

class LicenseInfo(BaseModel):
    key: str
    label: str
    description: str
    enabled: bool
    markers: list[str]
    custom: bool


class SeenLicense(BaseModel):
    """Licence rencontrée dans les liens contrôlés."""
    license: str | None
    count: int
    key: str | None
    allowed: bool
    reason: str | None = None
    example: str | None = None  # une URL


class LicensesAdmin(BaseModel):
    licenses: list[LicenseInfo]
    seen: list[SeenLicense]
    require_license: bool = False


def describe(policy: LicensePolicy) -> list[LicenseInfo]:
    return [LicenseInfo(key=r.key, label=r.label, description=r.description, enabled=r.enabled,
                        markers=r.markers, custom=r.custom) for r in policy.rules]
