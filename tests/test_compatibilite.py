"""Outil de contrôle de compatibilité : ce qu'il déclare OK l'est vraiment (aucun appel réseau)."""

import importlib.util
import json
from pathlib import Path

import pytest

FICHIER = Path(__file__).parents[1] / "outils" / "compatibilite" / "compatibilite.py"
_spec = importlib.util.spec_from_file_location("compatibilite", FICHIER)
outil = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(outil)

PAGE = '<p>Ouvrez <strong>Éditer</strong></p><pre tabindex="0"><code>rest:\n  - a: &quot;1&quot;</code></pre>'


def test_code_lu_comme_un_visiteur_le_copie() -> None:
    assert outil.Page(PAGE).bloc("rest:") == 'rest:\n  - a: "1"'


@pytest.mark.parametrize("source", ["<p>rien</p>", PAGE + PAGE])
def test_bloc_absent_ou_en_double(source: str) -> None:
    with pytest.raises(AssertionError):
        outil.Page(source).bloc("rest:")


@pytest.mark.parametrize(
    ("textes", "voulus", "etat"),
    [
        ('"Éditer"', {"Éditer"}, outil.OK),
        ('"Modifier"', {"Éditer"}, outil.PANNE),
        ('"Éditer" "Inconnu ici"', {"Inconnu ici"}, outil.PANNE),
        ("", {"Éditer"}, outil.INCONNU),
    ],
)
def test_libelles(textes: str, voulus: set, etat: str) -> None:
    assert outil.libelles("x", textes, voulus, outil.Page(PAGE))[1] == etat


@pytest.mark.parametrize(
    ("etats", "attendu"),
    [
        ([outil.OK, outil.OK], outil.OK),
        ([outil.OK, outil.INCONNU], outil.INCONNU),
        ([outil.INCONNU, outil.PANNE], outil.PANNE),
        ([], outil.INCONNU),
    ],
)
def test_bilan_jamais_ok_a_tort(etats: list, attendu: str) -> None:
    bilan = outil.bilan([("bloc", "nom", etat, "détail") for etat in etats])
    assert bilan["etat"] == attendu and bilan["schema"] == 1
    assert json.dumps(bilan)


def test_essai_impossible_ou_page_changee(monkeypatch: pytest.MonkeyPatch) -> None:
    def coupure(*_):
        raise OSError("coupure")

    def page_changee(*_):
        raise AssertionError("bloc absent")

    ok = lambda *_: [("x", outil.OK, "")]  # noqa: E731
    monkeypatch.setattr(outil, "lire", lambda *_: PAGE)
    for nom, f in {
        "controle_catalogues": ok, "controle_api": ok, "essai_gladys": ok, "essai_jeedom": ok,
        "essai_home_assistant": coupure, "essai_domoticz": page_changee,
    }.items():
        monkeypatch.setattr(outil, nom, f)
    etats = {bloc: etat for bloc, _, etat, _ in outil.tout("page")}
    assert etats["Home Assistant"] == outil.INCONNU
    assert etats["Domoticz"] == outil.PANNE
    assert etats["Jeedom"] == outil.OK
