"""
coefficients.py  (à placer à côté de models.py et utils.py)
─────────────────────────────────────────────────────────────
Coefficients par matière : UNE seule source pour toutes les moyennes
(page des notes, bulletins, classements…).

Le coefficient est stocké sur les créneaux, mais il vaut pour le couple
(classe, matière) : tous les créneaux d'une même matière dans une classe
ont le même coefficient, et il n'est compté qu'une fois dans la moyenne.
"""
from models import db, Classe, Creneau, Ecole, Eleve, Note

COEF_MIN, COEF_MAX = 0.5, 20


def coefficients_actifs(ecole_id):
    """True si l'école a activé les coefficients."""
    ecole = db.session.get(Ecole, ecole_id) if ecole_id else None
    return bool(ecole and ecole.coefficients_actifs)


def coefficients_de_classe(classe_id):
    """{matiere_id: coefficient} de la classe (1 si non renseigné)."""
    rows = (db.session.query(Creneau.matiere_id, db.func.max(Creneau.coefficient))
            .filter(Creneau.classe_id == classe_id)
            .group_by(Creneau.matiere_id).all())
    return {matiere_id: float(coef or 1) for matiere_id, coef in rows}


def coefs_si_actifs(classe_id):
    """Coefficients de la classe, ou {} si l'école ne les a pas activés."""
    classe = db.session.get(Classe, classe_id) if classe_id else None
    if classe and coefficients_actifs(classe.ecole_id):
        return coefficients_de_classe(classe_id)
    return {}


def parse_coefficient(valeur):
    """'2' ou '2,5' → float ; None si invalide ou hors limites (0.5 → 20)."""
    try:
        coef = float(str(valeur).strip().replace(',', '.'))
    except (ValueError, TypeError):
        return None
    return coef if COEF_MIN <= coef <= COEF_MAX else None


def calculer_moyenne(notes, coefs=None):
    """
    Moyenne = somme(note × coefficient) / somme(coefficients).
    coefs : résultat de coefficients_de_classe(), ou None si les coefficients
    sont désactivés (toutes les matières comptent alors à égalité).
    Retourne None s'il n'y a aucune note.
    """
    coefs = coefs or {}
    total = poids = 0
    for n in notes:
        if n.note is None:
            continue
        c = coefs.get(n.matiere_id, 1)
        total += float(n.note) * c
        poids += c
    return round(total / poids, 2) if poids else None


# ─────────────────────────────────────────────
#  BULLETINS : moyennes par trimestre et classement
# ─────────────────────────────────────────────

TRIMESTRES = ('T1', 'T2', 'T3')


def moyennes_eleve(notes, coefs=None):
    """
    Notes ACTIVES d'un élève → ({'T1': …, 'T2': …, 'T3': …}, moyenne générale).
    Chaque trimestre est pondéré par les coefficients ; la moyenne générale est
    la moyenne des trimestres notés. Un trimestre sans note est ignoré (affiché
    0.0), mais un trimestre dont la moyenne est vraiment 0 compte bien.
    """
    moyennes = {}
    for t in TRIMESTRES:
        # une seule note par matière et par trimestre
        par_matiere = {n.matiere_id: n for n in notes if n.trimestre == t}
        moyennes[t] = calculer_moyenne(par_matiere.values(), coefs)
    valides = [m for m in moyennes.values() if m is not None]
    generale = round(sum(valides) / len(valides), 2) if valides else 0.0
    return {t: m or 0.0 for t, m in moyennes.items()}, generale


def classement_pondere(classe_id, coefs, inclure_archives=False):
    """
    Classement de la classe avec coefficients, du meilleur au moins bon :
    [(eleve_id, moyenne_generale, eleve), …] — même format que
    utils.calculer_classement(). Les élèves sans note n'y figurent pas.
    """
    q = Eleve.query.filter_by(classe_id=classe_id)
    if not inclure_archives:
        q = q.filter_by(archive=False)
    eleves = {e.id: e for e in q}
    notes = {}
    if eleves:
        for n in Note.query.filter(Note.eleve_id.in_(eleves),
                                   Note.statut == 'active',
                                   Note.trimestre.in_(TRIMESTRES)):
            notes.setdefault(n.eleve_id, []).append(n)
    resultat = [(eid, moyennes_eleve(ns, coefs)[1], eleves[eid]) for eid, ns in notes.items()]
    resultat.sort(key=lambda r: (-r[1], r[2].nom or '', r[2].prenom or ''))
    return resultat