# Contrôle de compatibilité

Chaque jeudi, le workflow « Compatibilité » rejoue les consignes de
[calendrier-tempo.fr/domotique](https://www.calendrier-tempo.fr/domotique) dans les versions du jour des logiciels.
Il lit le code sur la page publiée, comme un visiteur qui le copie.

| Logiciel | Contrôle | Limite |
|---|---|---|
| Home Assistant | dernière version stable lancée avec ce composant, les capteurs YAML et les automatisations ; libellés des menus | l'installation par le Marketplace n'est pas rejouée |
| Domoticz | script exécuté dans un conteneur jetable ; libellés | |
| Gladys Assistant | version au catalogue, libellés | l'intégration n'est pas lancée |
| Jeedom | fonctions utilisées par le scénario, dans le code publié | le scénario n'est pas lancé |
| Loxone | ordre des champs lus par les modèles | aucun essai sur un Miniserver |

Résultat : fichier `resultat.json` de la branche `compatibilite`. Un contrôle impossible est noté « NON VÉRIFIÉ »,
jamais « OK ». Sur une autre branche que `main`, les essais tournent sans rien publier.

```bash
python outils/compatibilite/compatibilite.py                    # page publiée ; environ 1 minute, avec uv et docker
python outils/compatibilite/compatibilite.py --page http://...  # page pas encore en ligne
```
