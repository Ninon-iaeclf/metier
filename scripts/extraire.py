r"""Récupère les offres France Travail des métiers suivis et les enregistre dans data/.

Usage :
    .venv\Scripts\python.exe scripts\extraire.py                 # tous les métiers de METIERS
    .venv\Scripts\python.exe scripts\extraire.py --verifier      # teste seulement la connexion
    .venv\Scripts\python.exe scripts\extraire.py --rome M1718    # un seul code, pour essayer

Ce que ça écrit :
    data/brut/<AAAA-MM>/<ROME>.jsonl   une ligne par offre complète (JSON tel que l'API le renvoie),
                                       écrite la première fois qu'on voit l'offre, et de nouveau
                                       si son contenu a changé (une version = une ligne, datée)
    data/actives/<date>.csv            les offres actives ce jour-là : rome, id, date d'actualisation
    data/serie.csv                     une ligne par métier et par jour : total, nouvelles, modifiées

Les identifiants sont lus dans le fichier .env (voir .env.example) ou dans l'environnement
(secrets GitHub Actions). API : https://francetravail.io/data/api/offres-emploi —
150 offres par appel, 1 150 par requête, total réel dans l'en-tête Content-Range.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import requests
from dotenv import load_dotenv

RACINE = Path(__file__).resolve().parent.parent
load_dotenv(RACINE / ".env")

# Les métiers suivis : code ROME -> (libellé, groupe, coché par défaut sur la page).
# Fork : seuls les 8 métiers du groupe Marketing sont gardés (le dépôt d'origine en suit 23).
METIERS = {
    # Cœur marketing
    "M1718": ("Chargé(e) de marketing digital", "Marketing", True),
    "M1716": ("Directeur(trice) marketing digital", "Marketing", True),
    "M1705": ("Responsable marketing", "Marketing", True),
    "M1703": ("Chef(fe) de produit marketing", "Marketing", True),
    "M1620": ("Assistant(e) marketing", "Marketing", True),
    "M1706": ("Chef(fe) de promotion des ventes", "Marketing", True),
    "M1430": ("Chargé(e) d'études commerciales", "Marketing", True),
    "M1711": ("Directeur(trice) du marketing", "Marketing", True),
}

# Codes ROME trop larges : on ne garde que les offres dont l'intitulé correspond, partout
# (pages, « Le marché bouge », canaux). M1703 « Chef de produit » mêle industrie, qualité,
# informatique… : on garde le marketing. L'extraction, elle, garde tout dans data/brut :
# retirer une ligne ici fait revenir les offres à la prochaine mise à jour.
FILTRES_INTITULE = {
    "M1703": re.compile(r"marketing|\bmkt\b|\bbrands?\b|chef(?:fe)? de marque", re.IGNORECASE),
}


def garde(rome, intitule):
    """True si l'offre de ce code ROME passe le filtre d'intitulé (ou si le code n'en a pas)."""
    rx = FILTRES_INTITULE.get(rome)
    return rx is None or bool(rx.search(intitule or ""))


# Métiers du site qui ne sont pas un code ROME : on les reconnaît à l'intitulé de l'offre, quel
# que soit son code. « Chef de projet marketing digital » n'a pas de code à lui : ses offres sont
# réparties entre M1718, M1705, M1716… Elles quittent leur code et sont rangées sous « CPMD ».
# Règle : « chef de projet » (ou « project manager ») ET un mot du marketing digital, sans les
# projets informatiques ou industriels.
CPMD_CHEF = re.compile(r"\bchef(?:fe)?\b\W*(?:de\s+)?projets?\b|\bproject\s+manager\b", re.IGNORECASE)
CPMD_THEME = re.compile(r"marketing|\bmkt\b|\bmark\b|digital|num[ée]rique|\bweb|\bseo\b|\bsea\b|\bsem\b|\bsmo\b"
                        r"|acquisition|e-?commerce|\bcrm\b|social|r[ée]seaux sociaux|e-?mailing|growth|content"
                        r"|contenu|traffic|trafic|\bads\b|influence|brand|marque", re.IGNORECASE)
CPMD_EXCLU = re.compile(r"workplace|infrastructure|\berp\b|\bsap\b|syst[èe]mes? d.information|\bsi\b|\bmoa\b"
                        r"|\bmoe\b|industriel|\bbtp\b|travaux|marque employeur", re.IGNORECASE)
REGROUPES = {
    "CPMD": ("Chef(fe) de projet marketing digital", "Marketing", True),
}
# Codes ROME encore interrogés chaque jour (leurs offres de chef de projet en viennent),
# mais qui ne sont plus un métier du site.
MASQUES = {"M1718"}


def chef_projet_marketing_digital(intitule):
    t = intitule or ""
    return bool(CPMD_CHEF.search(t) and CPMD_THEME.search(t) and not CPMD_EXCLU.search(t))


def metier_du_site(rome, intitule):
    """Le métier sous lequel l'offre apparaît sur le site, ou None si elle n'y apparaît pas."""
    if rome not in METIERS:
        return None  # code suivi autrefois (les premières extractions en couvraient 23)
    if chef_projet_marketing_digital(intitule):
        return "CPMD"
    if rome in MASQUES or not garde(rome, intitule):
        return None
    return rome


def metiers_du_site():
    """{code: (libellé, groupe, coché)} dans l'ordre d'affichage : CPMD prend la place de M1718."""
    sortie = {}
    for code, valeur in METIERS.items():
        if code == "M1718":
            sortie.update(REGROUPES)
        if code not in MASQUES:
            sortie[code] = valeur
    return sortie

TOKEN_URL = "https://entreprise.francetravail.fr/connexion/oauth2/access_token?realm=/partenaire"
SEARCH_URL = "https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search"

# Champs qui bougent sans que l'offre change : ignorés pour décider si une offre a été modifiée.
CHAMPS_VOLATILS = {"dateActualisation"}


def obtenir_token():
    cid, secret = os.getenv("FT_CLIENT_ID"), os.getenv("FT_CLIENT_SECRET")
    if not cid or not secret or cid.startswith("PAR_votre"):
        sys.exit("Identifiants absents : copiez .env.example en .env et remplissez-le.")
    r = requests.post(TOKEN_URL, data={
        "grant_type": "client_credentials",
        "client_id": cid,
        "client_secret": secret,
        "scope": "api_offresdemploiv2 o2dsoffre",
    }, headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def chercher(token, params, pas=150, maximum=1150):
    """Pagine la recherche ; renvoie (liste d'offres, total annoncé par l'API dans Content-Range)."""
    offres, total, debut = [], None, 0
    while debut < maximum:
        fin = min(debut + pas - 1, maximum - 1)
        r = requests.get(SEARCH_URL, params=dict(params, range=f"{debut}-{fin}"),
                         headers={"Authorization": f"Bearer {token}"}, timeout=30)
        if r.status_code == 204:                     # aucune offre
            break
        if r.status_code not in (200, 206):
            raise RuntimeError(f"{r.status_code} : {r.text[:200]}")
        m = re.search(r"/(\d+)", r.headers.get("Content-Range", ""))   # ex. "offres 0-149/1234"
        if m:
            total = int(m.group(1))
        lot = r.json().get("resultats", [])
        offres.extend(lot)
        if len(lot) < pas or (total is not None and len(offres) >= total):
            break
        debut += pas
        time.sleep(0.3)                              # on reste poli avec l'API
    return offres, total


def empreinte(offre):
    """Empreinte du contenu d'une offre, champs volatils exclus : change si l'annonce change."""
    stable = {k: v for k, v in offre.items() if k not in CHAMPS_VOLATILS}
    return hashlib.sha1(json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def versions_connues():
    """Toutes les (id, empreinte) déjà enregistrées dans data/brut, pour ne rien écrire deux fois."""
    vues = set()
    for f in (RACINE / "data" / "brut").glob("*/*.jsonl"):
        with f.open(encoding="utf-8") as fh:
            for ligne in fh:
                if ligne.strip():
                    v = json.loads(ligne)
                    vues.add((v["id"], v["empreinte"]))
    return vues


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verifier", action="store_true", help="teste seulement la connexion")
    ap.add_argument("--rome", default="", help="un seul code ROME de METIERS, pour essayer")
    args = ap.parse_args()

    token = obtenir_token()
    print("Connexion à l'API France Travail : OK")
    if args.verifier:
        return
    codes = [args.rome] if args.rome else list(METIERS)
    if args.rome and args.rome not in METIERS:
        sys.exit(f"{args.rome} n'est pas dans METIERS (scripts/extraire.py).")

    aujourdhui = f"{date.today():%Y-%m-%d}"
    mois = aujourdhui[:7]
    vues = versions_connues()
    ids_connus = {i for i, _ in vues}
    (RACINE / "data" / "brut" / mois).mkdir(parents=True, exist_ok=True)
    (RACINE / "data" / "actives").mkdir(parents=True, exist_ok=True)

    actives, lignes_serie = [], []
    for code in codes:
        offres, total = chercher(token, {"codeROME": code})
        nouvelles = modifiees = 0
        with (RACINE / "data" / "brut" / mois / f"{code}.jsonl").open("a", encoding="utf-8") as brut:
            for o in offres:
                e = empreinte(o)
                if (o["id"], e) not in vues:
                    if o["id"] in ids_connus:
                        modifiees += 1
                    else:
                        nouvelles += 1
                        ids_connus.add(o["id"])
                    vues.add((o["id"], e))
                    brut.write(json.dumps({"id": o["id"], "empreinte": e, "vu_le": aujourdhui,
                                           "rome": code, "offre": o}, ensure_ascii=False) + "\n")
                actives.append((code, o["id"], (o.get("dateActualisation") or "")[:10]))
        lignes_serie.append([aujourdhui, code, total if total is not None else len(offres),
                             len(offres), nouvelles, modifiees])
        print(f"{code}  {METIERS[code][0]:<48} {len(offres):5d} offres, {nouvelles:4d} nouvelles, {modifiees:3d} modifiées")
        time.sleep(0.5)

    # Même logique pour les actives du jour : on remplace les codes relancés, on garde les autres.
    fichier_actives = RACINE / "data" / "actives" / f"{aujourdhui}.csv"
    if fichier_actives.exists():
        with fichier_actives.open(encoding="utf-8") as f:
            actives = [tuple(r) for r in list(csv.reader(f))[1:] if r[0] not in codes] + actives
    with fichier_actives.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["rome", "id", "date_actualisation"])
        w.writerows(sorted(actives))

    serie = RACINE / "data" / "serie.csv"
    lignes = []
    if serie.exists():
        with serie.open(encoding="utf-8") as f:
            lignes = [r for r in csv.reader(f)][1:]
    # Si on relance le même jour, la ligne du jour est remplacée, pas doublée.
    lignes = [r for r in lignes if not (r[0] == aujourdhui and r[1] in codes)] + lignes_serie
    with serie.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "rome", "total", "recuperees", "nouvelles", "modifiees"])
        w.writerows(sorted(lignes))

    print(f"\n{aujourdhui} : {len(actives)} offres actives sur {len(codes)} métiers — "
          f"{sum(r[4] for r in lignes_serie)} nouvelles versions, {sum(r[5] for r in lignes_serie)} modifiées.")


if __name__ == "__main__":
    main()
