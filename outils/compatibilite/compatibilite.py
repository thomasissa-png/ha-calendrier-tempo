"""Contrôle de compatibilité domotique de calendrier-tempo.fr.

Rejoue les consignes publiées sur https://www.calendrier-tempo.fr/domotique dans les versions du jour des logiciels :

- Home Assistant : dernière version stable installée à part, avec le composant de ce dépôt et les blocs YAML de la page ;
- Domoticz : script de la page exécuté dans un conteneur jetable (« every minute » au lieu de 30 minutes) ;
- Gladys Assistant et Jeedom : libellés français et fonctions relus dans l'image publiée, rien n'est lancé ;
- Loxone : seul l'ordre des champs lus par les modèles est contrôlé, faute de Miniserver ;
- API publique : tous les champs lus par ces configurations ; catalogues : nos versions y sont bien.

    python outils/compatibilite/compatibilite.py [--page URL] [--sortie resultat.json]

Lecture seule. Un essai raté est refait une fois. Un contrôle impossible donne « NON VÉRIFIÉ », jamais « OK ».
Code de sortie : 0 tout est OK, 1 au moins un point non vérifié, 2 au moins une panne. Besoin : uv et docker.
"""
import argparse
import gzip
import html
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

RACINE = Path(__file__).resolve().parents[2]
SITE = "https://www.calendrier-tempo.fr"
AGENT = "calendrier-tempo-compatibilite/1.0"
OK, PANNE, INCONNU = "OK", "PANNE", "NON VÉRIFIÉ"
PARIS = ZoneInfo("Europe/Paris")
CERTIFICATS = "/root/.ccr/ca-bundle.crt"  # proxy de certaines machines de travail ; ignoré ailleurs


class Impossible(Exception):
    """Contrôle impossible (réseau, installation) : ne dit rien de la compatibilité."""


def lire(url: str, delai: int = 40) -> str:
    """Trois essais : une coupure passagère n'est pas une panne."""
    for essai in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": AGENT})
            with urllib.request.urlopen(req, timeout=delai) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if essai == 2:
                raise
            time.sleep(5)


def cle(version: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def sh(*cmd, delai=300, **k):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=delai, **k)


def api(route: str) -> dict:
    return json.loads(lire(f"{SITE}/api/{route}"))


# --- Page publiée : code et libellés que le visiteur suit ------------------------------------------------------------
class Page:
    def __init__(self, source: str):
        propre = lambda t: html.unescape(re.sub(r"<[^>]*>", "", t))
        self.texte = " ".join(propre(re.sub(r"<(script|style)\b.*?</\1>", " ", source, flags=re.S)).split())
        # La notice du composant est lue avec la page : ce sont les deux textes suivis pour l'installer.
        self.texte += " " + " ".join((RACINE / "README.md").read_text(encoding="utf-8").replace("**", "").split())
        self.blocs = [propre(b) for b in re.findall(r"<pre[^>]*>\s*<code[^>]*>(.*?)</code>", source, re.S)]

    def bloc(self, debut: str, contient: str = "", sans: str = "\0") -> str:
        trouves = [b for b in self.blocs if b.startswith(debut) and contient in b and sans not in b]
        if len(trouves) != 1:
            raise AssertionError(f"bloc « {debut} » : {len(trouves)} trouvé(s) sur la page au lieu d'un")
        return trouves[0]


def libelles(titre: str, textes: str, voulus: set, page: Page) -> tuple:
    """Chaque libellé doit être cité sur la page (ou dans notre notice) ET exister dans la version publiée du logiciel."""
    if not textes:
        return (titre, INCONNU, "traductions introuvables dans la version publiée")
    hors_page = sorted(v for v in voulus if v not in page.texte)
    if hors_page:
        return (titre, PANNE, f"plus cités sur la page, liste du contrôle à revoir : {', '.join(hors_page)}")
    absents = sorted(v for v in voulus if f'"{v}"' not in textes)
    return (titre, PANNE if absents else OK, f"disparus du logiciel : {', '.join(absents)}" if absents
            else f"{len(voulus)} libellés cités sur la page, tous présents")


# --- Nos versions dans les catalogues --------------------------------------------------------------------------------
def controle_catalogues(page: Page) -> list:
    composant = json.loads((RACINE / "custom_components/calendrier_tempo/manifest.json").read_text())["version"]

    def gladys():
        d = json.loads(lire("https://integration-store-storage.gladysassistant.com/index-lite.json"))
        return next((e["manifest"]["version"] for e in d["integrations"]
                     if e["store_slug"].endswith("/gladys-calendrier-tempo")), None)

    def hacs():
        d = json.loads(lire("https://data-v2.hacs.xyz/integration/data.json"))
        return next((e["last_version"] for e in d.values()
                     if e.get("full_name", "").endswith("/ha-calendrier-tempo")), None)

    def affichee():
        t = Page(lire(f"{SITE}/domotique/gladys")).texte
        return max(re.findall(r"[Vv]ersion (\d+\.\d+\.\d+)", t), key=cle)

    lignes = []
    for nom, lecture, attendue in (("Catalogue Gladys", gladys, affichee),
                                   ("Catalogue Home Assistant", hacs, lambda: composant)):
        try:
            lue, voulue = lecture(), attendue()
        except Exception as e:
            lignes.append((nom, INCONNU, f"source illisible ({type(e).__name__})"))
            continue
        if lue is None:
            lignes.append((nom, PANNE, "notre fiche n'y est plus"))
        elif cle(lue) == cle(voulue):
            lignes.append((nom, OK, f"version {voulue}, comme chez nous"))
        elif cle(lue) < cle(voulue):
            lignes.append((nom, INCONNU, f"catalogue {lue}, chez nous {voulue} : mise à jour du catalogue en attente"))
        else:
            lignes.append((nom, PANNE, f"catalogue {lue}, chez nous {voulue} : page pas à jour"))
    return lignes


# --- API publique : champs lus par nos configurations --------------------------------------------------------------
COULEURS = {"BLEU", "BLANC", "ROUGE"}


def controle_api(page: Page) -> list:
    def jour(d):
        assert d["status"] in ("ok", "unavailable")
        if d["status"] == "ok":
            assert d["couleur"] in COULEURS and d["code"] in (1, 2, 3) and re.fullmatch(r"\d{4}-\d\d-\d\d", d["date"])
        else:
            assert d["code"] == 0

    def aujourdhui(d):
        jour(d)
        assert d["status"] == "ok", "couleur du jour indisponible"
        for c in COULEURS:
            assert d["tarifs"]["couleurs"][c]["hp"] > 0 and d["tarifs"]["couleurs"][c]["hc"] > 0
        assert d["tarif"] == d["tarifs"]["couleurs"][d["couleur"]]

    def restants(d):
        assert d["status"] == "ok" and d["season_start"]
        assert all(0 <= d["remaining"][c] <= d["totals"][c] for c in COULEURS)

    def historique(d):
        assert d["status"] == "ok" and all(j["couleur_reelle"] in COULEURS and j["date"] for j in d["history"])

    def previsions(d):
        assert d["status"] == "ok" and d["generated_at"] and len(d["predictions"]) >= 10
        for p in d["predictions"]:
            assert p["couleur_predite"] in COULEURS and isinstance(p["confirmed"], bool) and p["libelle"]
            assert abs(sum(p[f"probabilite_{c.lower()}"] for c in COULEURS) - 1) < 0.03

    lignes = []
    for route, verifier in (("today", aujourdhui), ("tomorrow", jour), ("remaining", restants),
                            ("history?days=2", historique), ("predictions", previsions)):
        try:
            texte = lire(f"{SITE}/api/{route}")
        except Exception as e:
            lignes.append((f"API /{route}", PANNE, f"pas de réponse ({type(e).__name__})"))
            continue
        try:
            verifier(json.loads(texte))
            lignes.append((f"API /{route}", OK, "tous les champs lus par nos configurations sont là"))
        except Exception as e:
            lignes.append((f"API /{route}", PANNE, f"champ manquant ou invalide : {type(e).__name__} {e}"))
    # Loxone lit le texte brut dans l'ordre des champs (Check \i"hp":\i\v) : l'ordre est un contrat.
    try:
        texte = lire(f"{SITE}/api/today")
        ordre = [texte.index(k) for k in (
            '"date"', '"code"', '"tarif"', '"tarifs"', '"BLEU":', '"BLANC":', '"ROUGE":')]
        lignes.append(("Loxone, ordre des champs", OK if ordre == sorted(ordre) else PANNE,
                       "ordre attendu par les modèles" if ordre == sorted(ordre) else "ordre changé : modèles à refaire"))
    except Exception as e:
        lignes.append(("Loxone, ordre des champs", PANNE, f"{type(e).__name__} {e}"))
    return lignes



# --- Home Assistant -------------------------------------------------------------------------------------------------
LANCE_HA = """import homeassistant, sys, aiohttp
o = aiohttp.ClientSession.__init__
def init(self, *a, **k):
    k["trust_env"] = True  # proxy des sessions cloud, seule adaptation
    o(self, *a, **k)
aiohttp.ClientSession.__init__ = init
from homeassistant.__main__ import main
sys.argv = ["hass", "-c", sys.argv[1]]
sys.exit(main())
"""
LIBELLES_HA = {"Outils", "États", "Automatisations et scènes", "Modifier en YAML", "Appareils et services",
               "Ajouter une intégration", "Marketplace", "Installer"}


def config_ha(cfg: Path, page: Page) -> None:
    (cfg / ".storage").mkdir(parents=True)
    shutil.copytree(RACINE / "custom_components", cfg / "custom_components",
                    ignore=shutil.ignore_patterns("__pycache__"))

    def element(texte):
        return "\n".join(("  - " if i == 0 else "    ") + l for i, l in enumerate(texte.strip().splitlines()))

    (cfg / "configuration.yaml").write_text(
        "homeassistant:\n  name: Essai\n  time_zone: Europe/Paris\n  latitude: 48.85\n  longitude: 2.35\n"
        "  country: FR\n  currency: EUR\nrecorder:\n  commit_interval: 1\n"
        + page.bloc("rest:") + "\n\n" + page.bloc("  - resource:") + "\n\nautomation:\n"
        + element(page.bloc("alias:", sans="calendrier_tempo")) + "\n"
        + element(page.bloc("alias:", contient="calendrier_tempo").replace('rouge demain"', 'rouge demain (composant)"', 1))
        + "\n", encoding="utf-8")
    (cfg / ".storage" / "core.config_entries").write_text(json.dumps({
        "version": 1, "minor_version": 1, "key": "core.config_entries", "data": {"entries": [{
            "entry_id": "tempo1", "version": 1, "domain": "calendrier_tempo", "title": "Calendrier Tempo EDF",
            "data": {}, "options": {}, "pref_disable_new_entities": False, "pref_disable_polling": False,
            "source": "user", "unique_id": "calendrier_tempo", "disabled_by": None}]}}), encoding="utf-8")


def etats_ha(cfg: Path) -> dict:
    base = cfg / "home-assistant_v2.db"
    if not base.exists():
        return {}
    with sqlite3.connect(f"file:{base}?mode=ro", uri=True) as c:
        return dict(c.execute(
            "select m.entity_id, s.state from states s join states_meta m using (metadata_id) "
            "where s.state_id in (select max(state_id) from states group by metadata_id)"))


def essai_home_assistant(travail: Path, page: Page) -> list:
    version, venv, cfg = json.loads(lire("https://pypi.org/pypi/homeassistant/json"))["info"]["version"], travail / "venv", travail / "ha"
    sh("uv", "venv", "-q", "--python", "3.14", str(venv))
    py = venv / "bin" / "python"
    pose = sh("uv", "pip", "install", "-q", "--python", str(py), f"homeassistant=={version}")
    if pose.returncode:
        return [("Home Assistant", INCONNU, f"installation de {version} impossible : {pose.stderr.strip()[-160:]}")]
    config_ha(cfg, page)
    (travail / "lance.py").write_text(LANCE_HA)
    env = {**os.environ, "PATH": f"{venv}/bin:{os.environ['PATH']}"}
    if os.path.isfile(CERTIFICATS):
        env |= {"REQUESTS_CA_BUNDLE": CERTIFICATS, "SSL_CERT_FILE": CERTIFICATS}
    jour, demain, reste = api("today"), api("tomorrow"), api("remaining")
    attendu = {
        "sensor.tempo_couleur_du_jour": jour["couleur"],
        "sensor.tempo_couleur_de_demain": demain.get("couleur") if demain["status"] == "ok" else "inconnue",
        "sensor.tempo_jours_rouges_restants": str(reste["remaining"]["ROUGE"]),
        "sensor.calendrier_tempo_couleur_aujourd_hui": jour["couleur"].lower(),
        "sensor.calendrier_tempo_jours_rouges_restants": str(reste["remaining"]["ROUGE"]),
        "automation.tempo_jour_rouge_demain": "on", "automation.tempo_jour_rouge_demain_composant": "on",
    }
    presents = ["sensor.tempo_prevision_j_2", "sensor.tempo_prochain_jour_rouge", "calendar.calendrier_tempo",
                "sensor.tempo_jours_rouges_prevus_15_jours", "sensor.calendrier_tempo_prix_kwh_actuel",
                "sensor.calendrier_tempo_prevision_j2", "sensor.calendrier_tempo_prochain_jour_rouge"]
    with open(travail / "ha.log", "w") as journal:
        p = subprocess.Popen([str(py), str(travail / "lance.py"), str(cfg)], stdout=journal, stderr=journal, env=env)
        try:
            for _ in range(36):
                time.sleep(3)
                etats = etats_ha(cfg)
                if all(etats.get(k) == v for k, v in attendu.items()) and all(k in etats for k in presents):
                    break
        finally:
            p.send_signal(signal.SIGINT)
            try:
                p.wait(25)
            except subprocess.TimeoutExpired:
                p.kill()
    if not etats:
        erreurs = [l for l in (travail / "ha.log").read_text(errors="replace").splitlines() if "ERROR" in l]
        return [(f"Home Assistant {version}", PANNE, "aucun état enregistré, le logiciel n'a pas démarré avec nos "
                 f"consignes : {(erreurs or ['aucune erreur au journal'])[0][:200]}")]
    faux = [f"{k} = {etats.get(k)} (attendu {v})" for k, v in attendu.items() if etats.get(k) != v]
    faux += [f"{k} = {etats.get(k)}" for k in presents if etats.get(k) in (None, "unavailable", "unknown")]
    lignes = [(f"Home Assistant {version}", PANNE if faux else OK, "; ".join(faux) or
               f"composant, capteurs YAML et automatisations : {len(attendu) + len(presents)} valeurs justes")]
    # Libellés français de l'interface cités sur la page
    manifeste = next(venv.glob("lib/python*/site-packages/homeassistant/components/frontend/manifest.json"))
    paquet = next(r for r in json.loads(manifeste.read_text())["requirements"] if "frontend" in r)
    sh("uv", "pip", "install", "-q", "--python", str(py), "--no-deps", paquet)
    textes = " ".join(f.read_text(encoding="utf-8") for f in venv.glob(
        "lib/python*/site-packages/hass_frontend/static/translations/**/fr-*.json"))
    # « Marketplace » est le nom de l'intégration, jamais traduit : il vient de son manifeste.
    magasin = manifeste.parents[1] / "marketplace" / "manifest.json"
    if magasin.exists():
        textes += f' "{json.loads(magasin.read_text())["name"]}"'
    return lignes + [libelles("Home Assistant, menus", textes, LIBELLES_HA, page)]


# --- Images publiées ------------------------------------------------------------------------------------------------
def image(nom: str) -> str:
    """Image publiée, depuis Docker Hub ou, à défaut, son miroir public."""
    erreur = ""
    for depot in ("docker.io", "mirror.gcr.io"):
        r = sh("docker", "pull", "-q", f"{depot}/{nom}")
        if r.returncode == 0:
            return f"{depot}/{nom}"
        erreur = r.stderr.strip()[-120:]
    raise Impossible(f"image {nom} : {erreur}")


def extraire(ref: str, chemins: list, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    ident = sh("docker", "create", ref, "x").stdout.strip()
    try:
        for c in chemins:
            sh("docker", "cp", f"{ident}:{c}", str(dest))
    finally:
        sh("docker", "rm", ident)


def essai_gladys(travail: Path, page: Page) -> list:
    d = travail / "gladys"
    extraire(image("gladysassistant/gladys:latest"), ["/src/front/src/config/i18n/fr.json", "/src/package.json"], d)
    if not (d / "fr.json").exists():
        return [("Gladys Assistant", INCONNU, "traductions introuvables dans l'image")]
    v = json.loads((d / "package.json").read_text())["version"]
    textes = json.dumps(json.loads((d / "fr.json").read_text(encoding="utf-8")), ensure_ascii=False)
    return [libelles(f"Gladys Assistant {v}, menus", textes,
                     {"Intégrations", "Installer", "Découverte", "Supervision", "Configuration", "Tableau de bord",
                      "Éditer", "Ajouter un widget"}, page)]


def essai_jeedom(travail: Path, page: Page) -> list:
    d = travail / "jeedom"
    extraire(image("jeedom/jeedom:latest"), ["/var/www/html/core/class", "/var/www/html/core/config/version"], d)
    lu = lambda f: (d / "class" / f).read_text(encoding="utf-8", errors="replace") if (d / "class" / f).exists() else ""
    if not lu("cmd.class.php"):
        return [("Jeedom", INCONNU, "code introuvable dans l'image")]
    v = (d / "version").read_text().strip()
    manque = [n for n, f, motif in (
        ("cmd::byString", "cmd.class.php", r"static function byString\(\$_string"),
        ("event", "cmd.class.php", r"function event\(\$_value"),
        ("setData privé", "scenario.class.php", r"function setData\(\$_key, \$_value, \$_private"),
        ("getData privé", "scenario.class.php", r"function getData\(\$_key, \$_private"),
        ("valeur tableau", "dataStore.class.php", r"return is_json\(\$this->value"),
        ("bloc Code", "scenarioExpression.class.php", r"eval\(\$this->getExpression\(\)\)"),
    ) if not re.search(motif, lu(f))]
    return [(f"Jeedom {v}, fonctions du scénario", PANNE if manque else OK,
             f"changées : {', '.join(manque)}" if manque else "les 6 fonctions utilisées sont inchangées (scénario non lancé)")]


def essai_domoticz(travail: Path, page: Page) -> list:
    ref, donnees, nom, port = image("domoticz/domoticz:stable"), travail / "domoticz", "veille-domoticz", 8191
    donnees.mkdir()

    def lancer():
        opts = ["--network", "host", "-e", "TZ=Europe/Paris", "-e", f"WWW_PORT={port}", "-e", "SSL_PORT=8192",
                "-v", f"{donnees}:/opt/domoticz/userdata"]
        if os.environ.get("HTTPS_PROXY") and os.path.isfile(CERTIFICATS):
            opts += ["-e", "HTTPS_PROXY", "-e", f"https_proxy={os.environ['HTTPS_PROXY']}",
                     "-v", f"{CERTIFICATS}:/etc/ssl/certs/ca-certificates.crt:ro"]
        sh("docker", "run", "-d", "--name", nom, *opts, ref)
        time.sleep(8)

    ouvreur = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def appel(post=False, **k):
        q = urllib.parse.urlencode({"type": "command", **k})
        url = f"http://127.0.0.1:{port}/json.htm"
        with ouvreur.open(urllib.request.Request(url, q.encode()) if post else f"{url}?{q}", timeout=10) as r:
            return json.loads(r.read() or b"{}")

    sh("docker", "rm", "-f", nom)
    try:
        lancer()
        sh("docker", "stop", "-t", "10", nom), sh("docker", "rm", nom)
        # Le conteneur écrit en root : on rend sa base modifiable pour l'utilisateur courant.
        sh("docker", "run", "--rm", "-v", f"{donnees}:/d", "--entrypoint", "chmod", ref, "-R", "a+rwX", "/d")
        with sqlite3.connect(donnees / "domoticz.db") as c:  # conteneur jetable : accès local sans mot de passe
            c.execute("delete from Preferences where Key = 'WebLocalNetworks'")
            c.execute("insert into Preferences (Key, nValue, sValue) values ('WebLocalNetworks', 0, '127.0.0.1')")
        lancer()
        version = appel(param="getversion").get("version", "?")
        materiel = appel(param="addhardware", htype=15, name="Dummy", enabled="true", datatimeout=0)["idx"]
        for capteur, genre in (("Tempo jour", "0xF313"), ("Tempo demain", "0xF313"), ("Tempo prix", "0xF31F")):
            appel(param="createdevice", idx=materiel, sensorname=capteur, sensormappedtype=genre,
                  **({"sensoroptions": "1;€/kWh"} if genre == "0xF31F" else {}))
        script = page.bloc("local API").replace("every 30 minutes", "every minute")
        appel(post=True, param="events", evparam="create", name="Tempo", interpreter="dzVents", eventtype="All",
              xml=script, logicarray="", eventstatus=1, eventid="")
        jour, demain = api("today"), api("tomorrow")
        heure = int(datetime.now(PARIS).strftime("%H"))
        attendu = {"Tempo jour": jour["couleur"],
                   "Tempo demain": demain["couleur"] if demain["status"] == "ok" else "inconnue"}
        for _ in range(16):
            time.sleep(6)
            lu = {x["Name"]: x["Data"] for x in appel(param="getdevices", filter="all", used="all").get("result", [])}
            prix = re.match(r"[\d.]+", lu.get("Tempo prix", ""))
            if all(lu.get(k) == v for k, v in attendu.items()) and (heure < 6 or prix and float(prix.group()) > 0):
                break
        faux = [f"{k} = {lu.get(k)} (attendu {v})" for k, v in attendu.items() if lu.get(k) != v]
        if heure >= 6 and not (prix and float(prix.group()) in jour["tarif"].values()):
            faux.append(f"Tempo prix = {lu.get('Tempo prix')}")
        lignes = [(f"Domoticz {version}", PANNE if faux else OK, "; ".join(faux) or
                   f"script exécuté : {lu['Tempo jour']}, {lu['Tempo demain']}, {lu['Tempo prix']}")]
        extraire(ref, ["/opt/domoticz/www/i18n/domoticz-fr.json.gz"], travail / "domoticz-www")
        fr = travail / "domoticz-www" / "domoticz-fr.json.gz"
        textes = gzip.decompress(fr.read_bytes()).decode("utf-8-sig") if fr.exists() else ""
        return lignes + [libelles("Domoticz, menus", textes, {
            "Configuration", "Matériel", "Créer un capteur virtuel", "Plus d'options", "Événements", "Texte"}, page)]
    finally:
        sh("docker", "rm", "-f", nom)


def tout(url_page: str) -> list:
    """[(bloc, nom, état, détail)]"""
    page = Page(lire(url_page))
    controles = {
        "Catalogues": lambda t: controle_catalogues(page), "API publique": lambda t: controle_api(page),
        "Home Assistant": lambda t: essai_home_assistant(t, page), "Domoticz": lambda t: essai_domoticz(t, page),
        "Gladys Assistant": lambda t: essai_gladys(t, page), "Jeedom": lambda t: essai_jeedom(t, page),
    }

    def un(nom):
        for essai in range(2):
            with tempfile.TemporaryDirectory(prefix="compatibilite-", ignore_cleanup_errors=True) as t:
                try:
                    lignes = controles[nom](Path(t))
                except AssertionError as e:
                    lignes = [(nom, PANNE, str(e)[:300])]
                except Exception as e:  # un essai impossible n'est jamais compté comme réussi
                    lignes = [(nom, INCONNU, f"essai impossible : {type(e).__name__} {str(e)[:200]}")]
            if all(etat == OK for _, etat, _ in lignes):
                break
        return [(nom, *ligne) for ligne in lignes]

    with ThreadPoolExecutor(6) as pool:
        return [ligne for lignes in pool.map(un, controles) for ligne in lignes]


def bilan(lignes: list) -> dict:
    etats = {etat for _, _, etat, _ in lignes}
    return {"schema": 1, "termine_le": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "etat": PANNE if PANNE in etats else INCONNU if INCONNU in etats or not lignes else OK,
            "lignes": [dict(zip(("bloc", "nom", "etat", "detail"), ligne)) for ligne in lignes]}


def main() -> int:
    p = argparse.ArgumentParser(description="Contrôle de compatibilité domotique")
    p.add_argument("--page", default=f"{SITE}/domotique")
    p.add_argument("--sortie", type=Path)
    a = p.parse_args()
    try:
        lignes = tout(a.page)
    except Exception as e:
        lignes = [("Page", "Page domotique", INCONNU, f"illisible ({type(e).__name__})")]
    b = bilan(lignes)
    if a.sortie:
        a.sortie.write_text(json.dumps(b, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for l in b["lignes"]:
        print(f"- [{l['etat']}] {l['bloc']} | {l['nom']} : {l['detail']}")
    print(f"\nBilan : {b['etat']}")
    return {OK: 0, INCONNU: 1, PANNE: 2}[b["etat"]]


if __name__ == "__main__":
    sys.exit(main())
