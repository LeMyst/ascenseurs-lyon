import re

from .conftest import RACINE

STYLE = RACINE / "src" / "ascenseurs_lyon" / "statique" / "style.css"
REPLI = "@supports not (color: light-dark(#000, #fff))"


def _variables(bloc: str) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+):\s*([^;{}]+);", bloc))


def test_repli_sans_light_dark_identique():
    """Le bloc pour les navigateurs sans light-dark() reprend les couleurs de :root :
    les sombres à l'écran, les claires à l'impression."""
    texte = STYLE.read_text(encoding="utf-8")
    racine = texte.split(":root {", 1)[1].split("}", 1)[0]
    couples = re.findall(r"(--[\w-]+):\s*light-dark\(([^,]+),\s*(.+?)\);", racine)
    assert len(couples) >= 20

    assert texte.count(REPLI) == 1
    repli = texte.split(REPLI, 1)[1].split("\n}\n", 1)[0]  # jusqu'à la fin du bloc
    ecran, impression = repli.split("@media print", 1)
    assert _variables(ecran) == {nom: sombre for nom, _, sombre in couples}
    assert _variables(impression) == {nom: clair for nom, clair, _ in couples}
