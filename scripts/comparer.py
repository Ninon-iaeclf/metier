r"""Compare deux métiers du site, offre par offre, sur TOUTES les offres vues depuis le début de la
veille (pas seulement celles du jour), et écrit data/comparaison.json : le fichier que la page
comparaison.html affiche.

    python scripts/comparer.py

Les deux métiers : chef(fe) de projet marketing digital (CPMD) et chef(fe) de produit marketing
(M1703), tels que le site les définit (extraire.metier_du_site). Périmètre : CDI et CDD seulement
(l'alternance, l'intérim et les indépendants sont écartés). Pour chaque offre, on garde sa
dernière version connue dans data/brut.

Les tests sont ceux du cours d'analyse de données (https://data.iae-mod.fr, CM 2), seuil 5 %,
bilatéraux, chacun avec sa taille d'effet (seuils de Cohen, 1988) et sa puissance :
  - une part (CDI, débutant accepté, outil cité) : deux qualitatives -> chi² sur le tableau 2 x 2,
    calculé comme à la main (sans correction de Yates), taille d'effet : V de Cramer. Le cours
    demande au moins 5 effectifs théoriques par case : si ce n'est pas le cas, on le signale ;
  - une quantité (salaire, années d'expérience) : deux groupes x une quantitative -> test t de
    Welch (le test de Levene dit si les étalements diffèrent ; Welch reste juste dans les deux cas),
    taille d'effet : d de Cohen ;
  - puissance : probabilité de détecter un effet moyen (V = 0,3 ou d = 0,5) avec ces effectifs.
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import mean, median

from scipy import stats

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "scripts"))
from extraire import metier_du_site, metiers_du_site  # noqa: E402
from resumer import REGEX_OUTILS, departement, exp_ans, nature, salaire_min_max  # noqa: E402

A, B = "CPMD", "M1703"
SEUIL = 0.05
# En dessous, ce n'est pas un salaire de cadre à temps plein (« Mensuel de 735 Euros ») :
# temps très partiel ou erreur de saisie. On l'écarte de la comparaison des salaires.
SALAIRE_PLANCHER = 15000
DERNIER_JOUR = ""          # dernier jour de collecte lu dans data/brut
IDF = {"75", "77", "78", "91", "92", "93", "94", "95"}
REGIONS = {
    "Île-de-France": "75 77 78 91 92 93 94 95",
    "Auvergne-Rhône-Alpes": "01 03 07 15 26 38 42 43 63 69 73 74",
    "Hauts-de-France": "02 59 60 62 80",
    "Provence-Alpes-Côte d'Azur": "04 05 06 13 83 84",
    "Occitanie": "09 11 12 30 31 32 34 46 48 65 66 81 82",
    "Nouvelle-Aquitaine": "16 17 19 23 24 33 40 47 64 79 86 87",
    "Grand Est": "08 10 51 52 54 55 57 67 68 88",
    "Pays de la Loire": "44 49 53 72 85",
    "Bretagne": "22 29 35 56",
    "Normandie": "14 27 50 61 76",
    "Centre-Val de Loire": "18 28 36 37 41 45",
    "Bourgogne-Franche-Comté": "21 25 39 58 70 71 89 90",
    "Corse": "2A 2B 20",
    "Outre-mer": "97 971 972 973 974 976",
}
REGION_DU_DEP = {d: r for r, deps in REGIONS.items() for d in deps.split()}
# Qui publie l'offre : un intermédiaire (intérim, cabinet de recrutement) ou l'employeur lui-même ?
# Repéré par le code NAF 78 (agences de placement et de travail temporaire) ou par le nom.
INTERMEDIAIRE = re.compile(r"\b(rh|int[ée]rim|recrutement|recruitment|talents?)\b|michael page|page personnel|randstad"
                           r"|manpower|adecco|robert (walters|half)|\blhh\b|harry hope|brain power|synergie|gi group"
                           r"|fed business|nonstop consulting|expectra|\bhays\b|talentplug", re.I)
# Noms qui sont une plateforme de diffusion, pas l'employeur : on ne sait pas qui recrute.
PLATEFORMES = re.compile(r"^(boond|talentplug demo company|collective\.work)$", re.I)
TAILLES = [("Moins de 50 salariés", 0, 49), ("50 à 249 salariés", 50, 249), ("250 salariés et plus", 250, 10 ** 9)]
# Grands secteurs, d'après les deux premiers chiffres du code NAF.
SECTEURS = [("Industrie", 10, 33), ("Commerce", 45, 47), ("Information, communication, informatique", 58, 63),
            ("Banque, assurance, immobilier", 64, 68), ("Intérim et placement", 78, 78),
            ("Conseil et services aux entreprises", 69, 82), ("Public, enseignement, associations", 84, 99)]
# Les outils « marketing digital » de la grille de resumer.py : une offre en cite au moins un ?
DIGITAL = ["SEO", "SEA / Google Ads", "Meta Ads", "Google Analytics", "HubSpot", "Emailing",
           "Réseaux sociaux", "Marketing automation", "Shopify / e-commerce"]


def employeur(o):
    """'intermediaire' | 'direct' | 'inconnu' (offre anonyme ou publiée par une plateforme)."""
    nom = ((o.get("entreprise") or {}).get("nom") or "").strip()
    if (o.get("codeNAF") or "").startswith("78") or (nom and INTERMEDIAIRE.search(nom)):
        return "intermediaire"
    if not nom or PLATEFORMES.match(nom):
        return "inconnu"
    return "direct"


def taille(o):
    """'250 à 499 salariés' -> '250 salariés et plus' ; None si l'offre ne le dit pas."""
    m = re.match(r"(\d+)", o.get("trancheEffectifEtab") or "")
    if not m:
        return None
    n = int(m.group(1))
    return next(lib for lib, a, b in TAILLES if a <= n <= b)


def secteur(o):
    m = re.match(r"(\d\d)", o.get("codeNAF") or "")
    if not m:
        return None
    n = int(m.group(1))
    return next((lib for lib, a, b in SECTEURS if a <= n <= b), "Autres secteurs")


def region(o):
    lieu = o.get("lieuTravail") or {}
    dep = departement(lieu)
    if dep in REGION_DU_DEP:
        return REGION_DU_DEP[dep]
    lib = (lieu.get("libelle") or "").lower()
    if "le-de-france" in lib:
        return "Île-de-France"
    return "Non précisé"


def offres_du_perimetre():
    """Dernière version de chaque offre des deux métiers, en CDI ou CDD hors alternance."""
    global DERNIER_JOUR
    dernieres = {}
    for f in sorted((RACINE / "data" / "brut").glob("*/*.jsonl")):
        with f.open(encoding="utf-8") as fh:
            for ligne in fh:
                if ligne.strip():
                    v = json.loads(ligne)
                    DERNIER_JOUR = max(DERNIER_JOUR, v["vu_le"][:10])
                    code = metier_du_site(v["rome"], (v.get("offre") or {}).get("intitule"))
                    if code in (A, B):
                        premiere = dernieres.get(v["id"], {}).get("premiere", v["vu_le"])
                        dernieres[v["id"]] = {"code": code, "v": v, "premiere": min(premiere, v["vu_le"])}
    offres = []
    for oid, d in dernieres.items():
        o = d["v"]["offre"]
        if o.get("typeContrat") not in ("CDI", "CDD") or o.get("alternance") \
                or nature(o) in ("apprentissage", "professionnalisation"):
            continue
        t = ((o.get("intitule") or "") + " " + (o.get("description") or "")).lower()
        smin, smax = salaire_min_max((o.get("salaire") or {}).get("libelle"))
        salaire = None if smin is None else (smin + smax) / 2 if smax else smin
        ans = exp_ans(o.get("experienceLibelle"))
        outils = [nom for nom, rx in REGEX_OUTILS.items() if rx.search(t)]
        offres.append({
            "id": oid, "metier": d["code"], "intitule": o.get("intitule"),
            "premiere": d["premiere"], "cdi": o["typeContrat"] == "CDI",
            "salaire": salaire if salaire is not None and salaire >= SALAIRE_PLANCHER else None,
            "exp_ans": ans,
            "debutant": o.get("experienceExige") == "D" or ans == 0,
            "outils": outils,
            "digital": any(x in outils for x in DIGITAL),
            "anglais": "Anglais" in outils,
            "teletravail": "télétravail" in t,
            "idf": region(o) == "Île-de-France",
            "region": region(o),
            "employeur": employeur(o),
            "taille": taille(o),
            "secteur": secteur(o),
        })
    return offres


def niveau_effet(x, seuils):
    """Lecture d'une taille d'effet avec les seuils de Cohen (petit, moyen, fort)."""
    x = abs(x)
    return "fort" if x >= seuils[2] else "moyen" if x >= seuils[1] else "petit" if x >= seuils[0] else "négligeable"


def test_part(oui_a, n_a, oui_b, n_b):
    """2 x 2 : chi² sans correction de Yates (le calcul à la main du cours) + V de Cramer."""
    table = [[oui_a, n_a - oui_a], [oui_b, n_b - oui_b]]
    if min(oui_a + oui_b, n_a + n_b - oui_a - oui_b) == 0:
        return {"test": "aucun (tout le monde pareil)", "p": 1.0}
    chi2, p, _, attendus = stats.chi2_contingency(table, correction=False)
    N = n_a + n_b
    v = (chi2 / N) ** 0.5
    critique = stats.chi2.ppf(1 - SEUIL, 1)
    puissance = 1 - stats.ncx2.cdf(critique, 1, N * 0.3 ** 2)     # effet moyen : w = 0,3
    return {"test": "chi²", "stat": round(float(chi2), 2), "p": float(p),
            "effet_nom": "V de Cramer", "effet": round(float(v), 2),
            "effet_niveau": niveau_effet(v, (0.1, 0.3, 0.5)),
            "puissance": round(float(puissance), 2),
            "condition": bool(attendus.min() >= 5)}


def test_quantite(xa, xb):
    """Test t de Welch + d de Cohen + Levene ; None si un groupe a moins de 5 valeurs."""
    if len(xa) < 5 or len(xb) < 5:
        return None
    w = stats.ttest_ind(xa, xb, equal_var=False)
    lev = stats.levene(xa, xb)
    na, nb = len(xa), len(xb)
    va, vb = stats.tvar(xa), stats.tvar(xb)
    ecart_commun = (((na - 1) * va + (nb - 1) * vb) / (na + nb - 2)) ** 0.5
    d = (mean(xa) - mean(xb)) / ecart_commun if ecart_commun else 0
    ddl = na + nb - 2
    critique = stats.t.ppf(1 - SEUIL / 2, ddl)
    ncp = 0.5 * (na * nb / (na + nb)) ** 0.5                     # effet moyen : d = 0,5
    puissance = 1 - stats.nct.cdf(critique, ddl, ncp) + stats.nct.cdf(-critique, ddl, ncp)
    return {"test": "test t de Welch", "stat": round(float(w.statistic), 2), "p": float(w.pvalue),
            "effet_nom": "d de Cohen", "effet": round(float(abs(d)), 2),
            "effet_niveau": niveau_effet(d, (0.2, 0.5, 0.8)),
            "puissance": round(float(puissance), 2),
            "levene_p": float(lev.pvalue)}


def fr(x, d=0):
    s = f"{x:,.{d}f}".replace(",", " ").replace(".", ",")
    return s


def main():
    offres = offres_du_perimetre()
    lib = {c: l for c, (l, _, _) in metiers_du_site().items()}
    par = {c: [o for o in offres if o["metier"] == c] for c in (A, B)}
    n = {c: len(par[c]) for c in par}

    def pct(c, cle):
        return 100 * sum(1 for o in par[c] if o[cle]) / n[c] if n[c] else 0

    tests = []

    def ajout_part(cle, titre, question, mesure, attendu):
        res = test_part(sum(o[cle] for o in par[A]), n[A], sum(o[cle] for o in par[B]), n[B])
        tests.append({"cle": cle, "titre": titre, "question": question, "mesure": mesure,
                      "attendu": attendu, "type": "part",
                      "valeurs": {c: {"n": n[c], "oui": sum(o[cle] for o in par[c]), "pct": round(pct(c, cle), 1)} for c in (A, B)},
                      **res})

    def ajout_quantite(cle, titre, question, mesure, attendu, unite):
        x = {c: [o[cle] for o in par[c] if o[cle] is not None] for c in (A, B)}
        res = test_quantite(x[A], x[B]) or {"test": "pas assez de valeurs (moins de 5)", "p": None}
        tests.append({"cle": cle, "titre": titre, "question": question, "mesure": mesure,
                      "attendu": attendu, "type": "quantite", "unite": unite,
                      "valeurs": {c: {"n": len(x[c]), "moyenne": round(mean(x[c]), 1) if x[c] else None,
                                      "mediane": median(x[c]) if x[c] else None} for c in (A, B)},
                      **res})

    ajout_part("cdi", "La stabilité du contrat", "Les chefs de produit ont-ils plus souvent un CDI ?",
               "part de CDI parmi les offres en CDI ou CDD", B)
    ajout_quantite("salaire", "Le salaire", "Les chefs de produit sont-ils mieux payés ?",
                   "salaire annuel brut, milieu de la fourchette, quand l'offre en affiche un", B, "€")
    ajout_quantite("exp_ans", "L'expérience demandée", "Demande-t-on plus d'expérience aux chefs de produit ?",
                   "années d'expérience demandées (0 = débutant accepté)", B, "ans")
    ajout_part("debutant", "La porte d'entrée", "Les offres de chef de projet acceptent-elles plus souvent un débutant ?",
               "part des offres qui acceptent un débutant", A)
    ajout_part("digital", "Les outils digitaux", "Les chefs de projet doivent-ils plus souvent maîtriser des outils digitaux ?",
               "part des offres qui citent au moins un outil digital (" + ", ".join(DIGITAL) + ")", A)
    ajout_part("idf", "La localisation", "Les postes de chef de projet sont-ils plus souvent en Île-de-France ?",
               "part des offres situées en Île-de-France", A)
    connus = {c: [o for o in par[c] if o["employeur"] != "inconnu"] for c in (A, B)}
    res = test_part(*(x for c in (A, B) for x in (sum(o["employeur"] == "intermediaire" for o in connus[c]), len(connus[c]))))
    tests.append({"cle": "intermediaire", "titre": "Qui publie l'offre",
                  "question": "Les offres de chef de produit passent-elles plus souvent par un cabinet de recrutement ou une agence d'intérim ?",
                  "mesure": "part des offres publiées par un intermédiaire (intérim, cabinet de recrutement), parmi celles dont on connaît l'émetteur",
                  "attendu": B, "type": "part",
                  "valeurs": {c: {"n": len(connus[c]), "oui": sum(o["employeur"] == "intermediaire" for o in connus[c]),
                                  "pct": round(100 * sum(o["employeur"] == "intermediaire" for o in connus[c]) / len(connus[c]), 1) if connus[c] else 0}
                              for c in (A, B)},
                  **res})
    ajout_part("anglais", "L'anglais", "L'anglais est-il plus souvent demandé aux chefs de produit ?",
               "part des offres qui citent l'anglais", B)

    for t in tests:
        p = t["p"]
        t["significatif"] = p is not None and p < SEUIL
        if t["type"] == "part":
            va, vb = t["valeurs"][A]["pct"], t["valeurs"][B]["pct"]
            plus = A if va > vb else B
        else:
            va, vb = t["valeurs"][A]["moyenne"], t["valeurs"][B]["moyenne"]
            plus = None if va is None or vb is None else (A if va > vb else B)
        t["plus_haut"] = plus
        t["sens_attendu"] = plus == t["attendu"]

    outils = {c: {nom: round(100 * sum(1 for o in par[c] if nom in o["outils"]) / n[c], 1) if n[c] else 0
                  for nom in REGEX_OUTILS} for c in (A, B)}
    resultat = {
        "date": DERNIER_JOUR,
        "depuis": min((o["premiere"][:10] for o in offres), default=None),
        "seuil": SEUIL,
        "perimetre": "offres France Travail en CDI ou CDD (hors alternance), vues au moins une fois par la veille",
        "metiers": {c: {"libelle": lib[c], "n": n[c],
                        "cdi": round(pct(c, "cdi"), 1),
                        "debutant": round(pct(c, "debutant"), 1),
                        "teletravail": round(pct(c, "teletravail"), 1),
                        "idf": round(pct(c, "idf"), 1),
                        "salaires": sorted(o["salaire"] for o in par[c] if o["salaire"] is not None),
                        "experience": dict(sorted(Counter(min(int(o["exp_ans"]), 6) for o in par[c] if o["exp_ans"] is not None).items())),
                        } for c in (A, B)},
        "codes": [A, B],
        "regions": {c: dict(Counter(o["region"] for o in par[c]).most_common()) for c in (A, B)},
        "employeurs": {c: dict(Counter(o["employeur"] for o in par[c])) for c in (A, B)},
        "tailles": {c: {lib: sum(1 for o in par[c] if o["taille"] == lib) for lib, _, _ in TAILLES} | {"Non précisé": sum(1 for o in par[c] if o["taille"] is None)} for c in (A, B)},
        "secteurs": {c: dict(Counter(o["secteur"] or "Non précisé" for o in par[c]).most_common()) for c in (A, B)},
        "outils": outils,
        "tests": tests,
    }
    sortie = RACINE / "data" / "comparaison.json"
    sortie.write_text(json.dumps(resultat, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Écrit : {sortie.relative_to(RACINE)} — {n[A]} offres {A}, {n[B]} offres {B}")
    for t in tests:
        p = "—" if t["p"] is None else f"p = {t['p']:.4f}"
        effet = f", {t['effet_nom']} = {t['effet']} ({t['effet_niveau']}), puissance {t['puissance']}" if "effet" in t else ""
        print(f"  {t['titre']} : {t['test']}, {p}{' (significatif)' if t['significatif'] else ''}{effet}")


if __name__ == "__main__":
    main()
