r"""Rattrape les jours où la veille n'a pas tourné, à partir d'un autre dépôt « metier » qui,
lui, a collecté ces jours-là (par exemple VincentFavarin/metier, le dépôt d'origine).

    python scripts/rattrapage.py <dossier du dépôt source>

Ne prend que nos codes ROME (METIERS dans extraire.py) et ne touche à rien de ce qu'on a déjà :
  - data/actives/<date>.csv   ajouté pour chaque jour absent chez nous et présent dans la source ;
  - data/brut/<mois>/<ROME>.jsonl   les versions d'offres qu'on n'avait pas (même empreinte que
    extraire.py) ; quand la source a vu une version plus tôt que nous, on garde sa date ;
  - data/serie.csv   les lignes (jour, code) qui nous manquent.
Les fichiers sont réécrits triés par date, comme si la veille avait tourné ces jours-là.
Relancer le script ne change plus rien.
"""
import csv
import json
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "scripts"))
from extraire import METIERS  # noqa: E402

CODES = set(METIERS)


def lire_jsonl(f):
    if not f.exists():
        return []
    with f.open(encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage : python scripts/rattrapage.py <dossier du dépôt source>")
    source = Path(sys.argv[1]).resolve()

    # 1) Les jours manquants : présents dans la source, absents chez nous, après notre premier jour.
    nos_jours = {f.stem for f in (RACINE / "data" / "actives").glob("*.csv")}
    jours_source = {f.stem for f in (source / "data" / "actives").glob("*.csv")}
    a_rattraper = sorted(j for j in jours_source - nos_jours if j > min(nos_jours))
    print(f"{len(a_rattraper)} jours à rattraper : {', '.join(a_rattraper) or 'aucun'}")
    for jour in a_rattraper:
        with (source / "data" / "actives" / f"{jour}.csv").open(encoding="utf-8", newline="") as f:
            lecteur = csv.DictReader(f)
            champs, lignes = lecteur.fieldnames, [r for r in lecteur if r["rome"] in CODES]
        with (RACINE / "data" / "actives" / f"{jour}.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=champs)
            w.writeheader()
            w.writerows(lignes)
        print(f"  actives {jour} : {len(lignes)} offres")

    # 2) Les versions d'offres : la date la plus ancienne gagne, une seule ligne par (id, empreinte).
    toutes = {}
    for base in (RACINE, source):
        for f in sorted((base / "data" / "brut").glob("*/*.jsonl")):
            if f.stem not in CODES:
                continue
            for v in lire_jsonl(f):
                cle = (v["id"], v["empreinte"])
                if cle not in toutes or v["vu_le"] < toutes[cle]["vu_le"]:
                    toutes[cle] = v
    avant = sum(len(lire_jsonl(f)) for f in (RACINE / "data" / "brut").glob("*/*.jsonl") if f.stem in CODES)
    fichiers = {}
    for v in toutes.values():
        fichiers.setdefault((v["vu_le"][:7], v.get("rome") or "?"), []).append(v)
    for f in (RACINE / "data" / "brut").glob("*/*.jsonl"):
        if f.stem in CODES:
            f.unlink()
    for (mois, rome), versions in sorted(fichiers.items()):
        dossier = RACINE / "data" / "brut" / mois
        dossier.mkdir(parents=True, exist_ok=True)
        versions.sort(key=lambda v: v["vu_le"])
        with (dossier / f"{rome}.jsonl").open("w", encoding="utf-8") as fh:
            for v in versions:
                fh.write(json.dumps(v, ensure_ascii=False) + "\n")
    print(f"brut : {avant} versions avant, {len(toutes)} après")

    # 3) La série : on ajoute les lignes (jour, code) qui nous manquent.
    def lire_serie(f):
        with f.open(encoding="utf-8", newline="") as fh:
            lecteur = csv.reader(fh)
            return next(lecteur), list(lecteur)
    entete, nos_lignes = lire_serie(RACINE / "data" / "serie.csv")
    _, lignes_source = lire_serie(source / "data" / "serie.csv")
    deja = {(r[0], r[1]) for r in nos_lignes}
    ajout = [r for r in lignes_source if r[1] in CODES and r[0] in set(a_rattraper) and (r[0], r[1]) not in deja]
    with (RACINE / "data" / "serie.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(entete)
        w.writerows(sorted(nos_lignes + ajout, key=lambda r: (r[0], r[1])))
    print(f"série : {len(ajout)} lignes ajoutées")


if __name__ == "__main__":
    main()
