"""
routes/analytics.py
Blueprint analytique — statistiques avancées EduBulletin

Règles de calcul (identiques aux bulletins PDF) :
  - seules les notes ACTIVES comptent (les notes « suspendues » sont ignorées) ;
  - seuls les élèves NON archivés comptent ;
  - moyenne d'un élève sur un trimestre = moyenne de ses notes du trimestre,
    pondérée par le coefficient de chaque matière SI l'école a activé cette
    option (Ecole.coefficients_actifs) ; sinon moyenne simple, comme avant ;
  - moyenne annuelle d'un élève = moyenne de ses moyennes trimestrielles disponibles ;
  - moyenne d'une matière = notes des élèves de CETTE classe uniquement
    (la matière étant partagée par toute l'école, on ne mélange jamais les classes).
Les statistiques de toutes les classes sont calculées avec quelques requêtes groupées
(au lieu d'une requête par élève, matière et trimestre).
"""
from collections import defaultdict

from flask import Blueprint, render_template, abort, session, send_file
from sqlalchemy import func

from models import db, Ecole, Classe, Eleve, Matiere, Creneau, Note
from utils import creneau_visible
from utils import login_required      # redirige vers auth.login si non connecté
from certificat_pdf import generer_certificats
from pro import pro_required

analytics_bp = Blueprint('analytics', __name__)

TRIMS = ('T1', 'T2', 'T3')
_TYPE_PAR_MENTION = {'Très bien': 'excellence', 'Bien': 'honneur'}

# ══════════════════════════════════════════════════════════════
#  OUTILS
# ══════════════════════════════════════════════════════════════

def get_ecole():
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole:
        abort(403)
    return ecole


def is_arabe(ecole):
    lang = session.get('lang') or session.get('langue') or session.get('language') or ''
    if lang in ('ar', 'arabic', 'arabe'):
        return True
    return ecole.type_ecole in ('arabe', 'franco_arabe', 'franco-arabe')


def _moy(valeurs):
    """Moyenne arrondie des valeurs non vides ; 0.0 s'il n'y en a aucune."""
    v = [x for x in valeurs if x is not None]
    return round(sum(v) / len(v), 2) if v else 0.0


def _moy_annuelle(trims):
    """{'T1': 13.0, 'T2': 16.0} -> 14.5 (moyenne des moyennes trimestrielles disponibles)."""
    return _moy(list(trims.values()))


def _mention(moy):
    if moy >= 16: return 'Très bien'
    if moy >= 14: return 'Bien'
    if moy >= 12: return 'Assez bien'
    if moy >= 10: return 'Passable'
    return 'Insuffisant'


def moyenne_ponderee(notes_par_matiere, coefficients, actifs):
    """
    Moyenne d'un ensemble de notes, pondérée par coefficient si `actifs` est vrai.

    notes_par_matiere : {matiere_id: note}
    coefficients      : {matiere_id: coefficient}      (1.0 par défaut si absent)
    actifs            : bool — si False, moyenne simple (comportement historique, inchangé)
    """
    if not notes_par_matiere:
        return 0.0
    if not actifs:
        return round(sum(notes_par_matiere.values()) / len(notes_par_matiere), 2)
    total_pts = total_coef = 0.0
    for mid, note in notes_par_matiere.items():
        coef = coefficients.get(mid) or 1.0
        total_pts += note * coef
        total_coef += coef
    return round(total_pts / total_coef, 2) if total_coef else 0.0


def _coefficients_par_classe(classe_ids):
    """
    {(classe_id, matiere_id): coefficient} en UNE requête.
    Si une matière a plusieurs créneaux dans la classe (plusieurs séances par
    semaine), on prend le plus grand coefficient défini parmi eux : en usage
    normal ils sont tous égaux, donc max() est juste un choix déterministe.
    """
    if not classe_ids:
        return {}
    return {(cid, mid): float(coef or 1) for cid, mid, coef in
            db.session.query(Creneau.classe_id, Creneau.matiere_id, func.max(Creneau.coefficient))
            .filter(Creneau.classe_id.in_(classe_ids))
            .group_by(Creneau.classe_id, Creneau.matiere_id).all()}


def _charger_stats(classe_ids, coefficients_actifs=False):
    """
    Charge, en quelques requêtes groupées, tout ce qu'il faut pour les classes
    demandées (au lieu d'une requête par élève, matière et trimestre).

    Retourne un dict :
      eleves        {classe_id: [Eleve non archivés, triés par nom]}
      matieres      {classe_id: [Matiere de la classe (via ses créneaux), triées par nom]}
      moy_eleve     {eleve_id: {'T1': moyenne, ...}}             (trimestres ayant des notes,
                    pondérée par coefficient si coefficients_actifs)
      moy_mat_trim  {(classe_id, matiere_id): {'T1': moyenne, ...}}  (moyenne simple de la matière,
                    le coefficient ne s'applique qu'à la moyenne GÉNÉRALE d'un élève, jamais à la
                    moyenne de la matière elle-même)
      moy_mat_all   {(classe_id, matiere_id): moyenne de toutes les notes}
    """
    out = {'eleves': defaultdict(list), 'matieres': defaultdict(list),
           'moy_eleve': {}, 'moy_mat_trim': {}, 'moy_mat_all': {}}
    if not classe_ids:
        return out

    # 1) Élèves non archivés
    for e in (Eleve.query
              .filter(Eleve.classe_id.in_(classe_ids), Eleve.archive == False)  # noqa: E712
              .order_by(Eleve.nom, Eleve.prenom).all()):
        out['eleves'][e.classe_id].append(e)

    # 2) Matières de chaque classe (distinctes, via les créneaux)
    vus = set()
    for classe_id, matiere in (db.session.query(Creneau.classe_id, Matiere)
                               .join(Matiere, Matiere.id == Creneau.matiere_id)
                               .filter(Creneau.classe_id.in_(classe_ids), creneau_visible())
                               .order_by(Matiere.nom).all()):
        if (classe_id, matiere.id) not in vus:
            vus.add((classe_id, matiere.id))
            out['matieres'][classe_id].append(matiere)

    # Notes ACTIVES des élèves NON archivés de ces classes
    filtre = (Eleve.classe_id.in_(classe_ids), Eleve.archive == False,          # noqa: E712
              Note.statut == 'active', Note.trimestre.in_(TRIMS))

    # 3) Moyenne de chaque élève par trimestre
    #    Pondérée par coefficient si l'école a activé l'option : on a alors besoin
    #    de la note de CHAQUE matière (pas juste d'une moyenne SQL), donc on charge
    #    les notes brutes et on pondère en Python.
    coefficients = _coefficients_par_classe(classe_ids) if coefficients_actifs else {}

    notes_brutes = (db.session.query(Eleve.id, Eleve.classe_id, Note.trimestre,
                                     Note.matiere_id, Note.note)
                    .join(Eleve, Eleve.id == Note.eleve_id)
                    .filter(*filtre).all())

    par_eleve_trim = defaultdict(dict)   # (eleve_id, trimestre) -> {matiere_id: note}
    for eid, cid, trim, mid, note in notes_brutes:
        par_eleve_trim[(eid, trim, cid)][mid] = note

    for (eid, trim, cid), notes_par_matiere in par_eleve_trim.items():
        coefs_classe = {mid: coefficients.get((cid, mid), 1.0) for mid in notes_par_matiere}
        moyenne = moyenne_ponderee(notes_par_matiere, coefs_classe, coefficients_actifs)
        out['moy_eleve'].setdefault(eid, {})[trim] = moyenne

    # 4) Moyenne de chaque matière par trimestre, dans chaque classe (moyenne simple :
    #    le coefficient pondère la moyenne GÉNÉRALE d'un élève, pas la moyenne de la matière)
    for classe_id, mid, trim, moyenne in (db.session.query(Eleve.classe_id, Note.matiere_id,
                                                           Note.trimestre, func.avg(Note.note))
                                          .join(Eleve, Eleve.id == Note.eleve_id)
                                          .filter(*filtre)
                                          .group_by(Eleve.classe_id, Note.matiere_id, Note.trimestre).all()):
        out['moy_mat_trim'].setdefault((classe_id, mid), {})[trim] = float(moyenne)

    # 5) Moyenne de chaque matière sur l'année, dans chaque classe
    for classe_id, mid, moyenne in (db.session.query(Eleve.classe_id, Note.matiere_id, func.avg(Note.note))
                                    .join(Eleve, Eleve.id == Note.eleve_id)
                                    .filter(*filtre)
                                    .group_by(Eleve.classe_id, Note.matiere_id).all()):
        out['moy_mat_all'][(classe_id, mid)] = float(moyenne)

    return out


def _moyennes_classe_par_trimestre(eleves, moy_eleve):
    """Moyenne de la classe par trimestre = moyenne des moyennes des élèves ayant des notes."""
    return {t: _moy([moy_eleve.get(e.id, {}).get(t) for e in eleves]) for t in TRIMS}


def _classer_eleves(eleves, moy_eleve):
    """[(eleve, a_des_notes, moyenne_annuelle)]"""
    return [(e, e.id in moy_eleve, _moy_annuelle(moy_eleve.get(e.id, {}))) for e in eleves]


# ══════════════════════════════════════════════════════════════
#  DASHBOARD ANALYTIQUE GLOBAL
# ══════════════════════════════════════════════════════════════

@analytics_bp.route('/analytics')
@login_required
def dashboard_analytics():
    ecole   = get_ecole()
    classes = Classe.query.filter_by(ecole_id=ecole.id).all()
    data    = _charger_stats([c.id for c in classes], ecole.coefficients_actifs)

    stats_classes = []

    for classe in classes:
        eleves = data['eleves'].get(classe.id, [])
        if not eleves:
            continue
        matieres = data['matieres'].get(classe.id, [])

        classement   = _classer_eleves(eleves, data['moy_eleve'])
        avec_notes   = [(e, moy) for e, a_notes, moy in classement if a_notes]

        moyennes_trim = _moyennes_classe_par_trimestre(eleves, data['moy_eleve'])
        moy_annuelle  = _moy([moy for _, moy in avec_notes])

        # Taux de réussite (moyenne >= 10)
        eleves_reussis = sum(1 for _, moy in avec_notes if moy >= 10)
        taux_reussite  = round(eleves_reussis / len(eleves) * 100)

        # Matière la plus faible / la plus forte
        mat_stats = sorted(
            ({'nom': m.nom, 'moyenne': round(data['moy_mat_all'][(classe.id, m.id)], 2)}
             for m in matieres if (classe.id, m.id) in data['moy_mat_all']),
            key=lambda x: x['moyenne'])
        mat_faible = mat_stats[0] if mat_stats else None
        mat_forte  = mat_stats[-1] if mat_stats else None

        # Distinctions par mention (même règle que les bulletins : _mention)
        classes_triees = sorted(avec_notes, key=lambda x: x[1], reverse=True)
        excellence = [{'eleve': e, 'moyenne': moy} for e, moy in classes_triees
                      if _mention(moy) == 'Très bien']
        honneur    = [{'eleve': e, 'moyenne': moy} for e, moy in classes_triees
                      if _mention(moy) == 'Bien']

        stats_classes.append({
            'classe': classe,
            'nb_eleves': len(eleves),
            'nb_matieres': len(matieres),
            'moyennes_trim': moyennes_trim,
            'moy_annuelle': moy_annuelle,
            'taux_reussite': taux_reussite,
            'eleves_reussis': eleves_reussis,
            'mat_faible': mat_faible,
            'mat_forte': mat_forte,
            'excellence': excellence,
            'honneur': honneur,
            'mat_stats': mat_stats,
        })

    # Stats globales école
    total_eleves  = sum(s['nb_eleves'] for s in stats_classes)
    total_reussis = sum(s['eleves_reussis'] for s in stats_classes)
    taux_global   = round(total_reussis / total_eleves * 100) if total_eleves else 0

    moys_annuelles = [s['moy_annuelle'] for s in stats_classes if s['moy_annuelle'] > 0]
    moy_ecole      = round(sum(moys_annuelles) / len(moys_annuelles), 2) if moys_annuelles else 0.0

    template = 'analytics_ar.html' if is_arabe(ecole) else 'analytics.html'
    return render_template(template,
        ecole=ecole,
        classes=classes,
        stats_classes=stats_classes,
        total_eleves=total_eleves,
        total_reussis=total_reussis,
        taux_global=taux_global,
        moy_ecole=moy_ecole,
        coefficients_actifs=ecole.coefficients_actifs,
    )


# ══════════════════════════════════════════════════════════════
#  ANALYTICS D'UNE CLASSE
# ══════════════════════════════════════════════════════════════

@analytics_bp.route('/analytics/classe/<int:classe_id>')
@login_required
def analytics_classe(classe_id):
    ecole  = get_ecole()
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != ecole.id:
        abort(403)

    data     = _charger_stats([classe.id], ecole.coefficients_actifs)
    eleves   = data['eleves'].get(classe.id, [])
    matieres = data['matieres'].get(classe.id, [])

    # Progression de chaque élève sur les 3 trimestres
    eleves_data = []
    for eleve in eleves:
        trims   = data['moy_eleve'].get(eleve.id, {})
        moy_ann = _moy_annuelle(trims)
        eleves_data.append({
            'eleve': eleve,
            'T1': round(trims['T1'], 2) if 'T1' in trims else None,
            'T2': round(trims['T2'], 2) if 'T2' in trims else None,
            'T3': round(trims['T3'], 2) if 'T3' in trims else None,
            'moy_ann': moy_ann,
            'mention': _mention(moy_ann),
            'admis': moy_ann >= 10,
        })
    eleves_data.sort(key=lambda x: x['moy_ann'], reverse=True)

    # Stats par matière (élèves de CETTE classe uniquement)
    coefs = _coefficients_par_classe([classe.id])     # une seule requête, hors de la boucle
    matieres_stats = []
    for mat in matieres:
        cle   = (classe.id, mat.id)
        trims = data['moy_mat_trim'].get(cle, {})
        matieres_stats.append({
            'matiere': mat,
            'T1': round(trims.get('T1', 0.0), 2),
            'T2': round(trims.get('T2', 0.0), 2),
            'T3': round(trims.get('T3', 0.0), 2),
            'moyenne': round(data['moy_mat_all'].get(cle, 0.0), 2),
            'coefficient': coefs.get(cle, 1.0),
        })
    matieres_stats.sort(key=lambda x: x['moyenne'])

    # Moyennes de la classe par trimestre
    class_trim = _moyennes_classe_par_trimestre(eleves, data['moy_eleve'])

    nb_admis  = sum(1 for e in eleves_data if e['admis'])
    nb_recale = len(eleves_data) - nb_admis

    template = 'analytics_classe_ar.html' if is_arabe(ecole) else 'analytics_classe.html'
    return render_template(template,
        ecole=ecole, classe=classe,
        eleves_data=eleves_data,
        matieres_stats=matieres_stats,
        class_trim=class_trim,
        nb_admis=nb_admis,
        nb_recale=nb_recale,
        coefficients_actifs=ecole.coefficients_actifs,
    )


# ══════════════════════════════════════════════════════════════
#  CARTE SCOLAIRE
# ══════════════════════════════════════════════════════════════

@analytics_bp.route('/carte-scolaire/<int:eleve_id>')
@login_required
def carte_scolaire(eleve_id):
    ecole  = get_ecole()
    eleve  = Eleve.query.get_or_404(eleve_id)
    classe = db.session.get(Classe, eleve.classe_id)
    if not classe or classe.ecole_id != ecole.id:
        abort(403)

    template = 'carte_scolaire_ar.html' if is_arabe(ecole) else 'carte_scolaire.html'
    return render_template(template, ecole=ecole, eleve=eleve, classe=classe)


@analytics_bp.route('/cartes-scolaires/classe/<int:classe_id>')
@login_required
def cartes_classe(classe_id):
    """Toutes les cartes d'une classe sur une page pour impression"""
    ecole  = get_ecole()
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != ecole.id:
        abort(403)
    eleves = Eleve.query.filter_by(classe_id=classe.id, archive=False).order_by(Eleve.nom).all()

    template = 'cartes_classe_ar.html' if is_arabe(ecole) else 'cartes_classe.html'
    return render_template(template, ecole=ecole, classe=classe, eleves=eleves)


# ══════════════════════════════════════════════════════════════
#  RAPPORT DE FIN D'ANNÉE
# ══════════════════════════════════════════════════════════════

@analytics_bp.route('/rapport-annuel')
@login_required
def rapport_annuel():
    ecole   = get_ecole()
    classes = Classe.query.filter_by(ecole_id=ecole.id).all()
    data    = _charger_stats([c.id for c in classes], ecole.coefficients_actifs)

    rapport_classes = []

    for classe in classes:
        eleves   = data['eleves'].get(classe.id, [])
        matieres = data['matieres'].get(classe.id, [])
        if not eleves:
            continue

        eleves_resultats = []
        for eleve in eleves:
            trims = data['moy_eleve'].get(eleve.id, {})
            moy   = _moy_annuelle(trims)
            eleves_resultats.append({
                'eleve': eleve,
                'moyenne': moy,
                'T1': round(trims.get('T1', 0.0), 2),
                'T2': round(trims.get('T2', 0.0), 2),
                'T3': round(trims.get('T3', 0.0), 2),
                'mention': _mention(moy),
                'admis': moy >= 10,
            })
        eleves_resultats.sort(key=lambda x: x['moyenne'], reverse=True)

        # Rang
        for i, er in enumerate(eleves_resultats):
            er['rang'] = i + 1

        nb_admis   = sum(1 for e in eleves_resultats if e['admis'])
        nb_recales = len(eleves_resultats) - nb_admis
        taux       = round(nb_admis / len(eleves_resultats) * 100) if eleves_resultats else 0

        # Moy classe
        moys = [e['moyenne'] for e in eleves_resultats if e['moyenne'] > 0]
        moy_classe = round(sum(moys) / len(moys), 2) if moys else 0.0

        # Meilleures / moins bonnes matières (élèves de CETTE classe uniquement)
        matieres_bilan = sorted(
            ({'nom': m.nom, 'moyenne': round(data['moy_mat_all'].get((classe.id, m.id), 0.0), 2)}
             for m in matieres),
            key=lambda x: x['moyenne'], reverse=True)

        rapport_classes.append({
            'classe': classe,
            'eleves': eleves_resultats,
            'nb_eleves': len(eleves_resultats),
            'nb_admis': nb_admis,
            'nb_recales': nb_recales,
            'taux_reussite': taux,
            'moy_classe': moy_classe,
            'top3': eleves_resultats[:3],
            'matieres_bilan': matieres_bilan,
        })

    # Stats globales école
    total_eleves = sum(r['nb_eleves'] for r in rapport_classes)
    total_admis  = sum(r['nb_admis']  for r in rapport_classes)
    taux_global  = round(total_admis / total_eleves * 100) if total_eleves else 0
    moys_classes = [r['moy_classe'] for r in rapport_classes if r['moy_classe'] > 0]
    moy_generale = round(sum(moys_classes) / len(moys_classes), 2) if moys_classes else 0.0

    template = 'rapport_annuel_ar.html' if is_arabe(ecole) else 'rapport_annuel.html'
    return render_template(template,
        ecole=ecole,
        rapport_classes=rapport_classes,
        total_eleves=total_eleves,
        total_admis=total_admis,
        taux_global=taux_global,
        moy_generale=moy_generale,
        coefficients_actifs=ecole.coefficients_actifs,
    )


def _laureats(classe_id, coefficients_actifs=False):
    """Élèves de la classe distingués, du meilleur au moins bon (excellence d'abord)."""
    data = _charger_stats([classe_id], coefficients_actifs)
    laureats = []
    for e in data['eleves'].get(classe_id, []):
        trims = data['moy_eleve'].get(e.id)
        if not trims:
            continue
        moy = _moy_annuelle(trims)
        mention = _mention(moy)
        if mention in _TYPE_PAR_MENTION:
            laureats.append({
                'eleve_id': e.id,
                'nom': f"{e.prenom} {e.nom}",
                'moyenne': moy,
                'mention': mention,
                'type': _TYPE_PAR_MENTION[mention],
            })
    laureats.sort(key=lambda x: (x['type'] != 'excellence', -x['moyenne']))
    return laureats


def _classe_autorisee(classe_id):
    ecole = get_ecole()
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != ecole.id:
        abort(403)
    return ecole, classe


def _envoyer_pdf(buf, nom_fichier):
    # as_attachment=False : le PDF s'ouvre dans le navigateur (Ctrl+P pour imprimer)
    return send_file(buf, mimetype='application/pdf',
                     download_name=nom_fichier, as_attachment=False)


@analytics_bp.route('/certificats/classe/<int:classe_id>')
@login_required
@pro_required
def certificats_classe(classe_id):
    """Tous les certificats de la classe en un seul PDF (une page par élève)."""
    ecole, classe = _classe_autorisee(classe_id)
    laureats = _laureats(classe.id, ecole.coefficients_actifs)
    if not laureats:
        abort(404)
    langue = 'ar' if is_arabe(ecole) else 'fr'
    return _envoyer_pdf(generer_certificats(ecole, classe, laureats, langue),
                        f"certificats_{classe.nom}.pdf")


@analytics_bp.route('/certificat/<int:eleve_id>')
@login_required
def certificat_eleve(eleve_id):
    """Certificat d'un seul élève (404 s'il n'a pas droit à un certificat)."""
    eleve = Eleve.query.get_or_404(eleve_id)
    if eleve.archive:
        abort(404)
    ecole, classe = _classe_autorisee(eleve.classe_id)
    laureat = next((l for l in _laureats(classe.id, ecole.coefficients_actifs)
                    if l['eleve_id'] == eleve.id), None)
    if not laureat:
        abort(404)
    langue = 'ar' if is_arabe(ecole) else 'fr'
    return _envoyer_pdf(generer_certificats(ecole, classe, [laureat], langue),
                        f"certificat_{eleve.nom}_{eleve.prenom}.pdf")
