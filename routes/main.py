from flask import Blueprint, render_template, session, redirect, url_for, flash, request
from sqlalchemy import func

from models import db, Ecole, Classe, Eleve, Matiere, Creneau, Scolarite, Paiement
from utils import creneau_visible
from utils import login_required, matieres_de_classe
from werkzeug.security import generate_password_hash, check_password_hash

main_bp = Blueprint('main', __name__)


# ══════════════════════════════════════════════════════════════
#  Outils : statistiques en requêtes groupées
#  (remplacent une requête par classe / par élève par 1 seule requête au total)
# ══════════════════════════════════════════════════════════════

def _nb_eleves_par_classe(classe_ids):
    """{classe_id: nombre d'élèves non archivés} en UNE requête."""
    if not classe_ids:
        return {}
    return dict(db.session.query(Eleve.classe_id, func.count(Eleve.id))
               .filter(Eleve.classe_id.in_(classe_ids), Eleve.archive == False)  # noqa: E712
               .group_by(Eleve.classe_id).all())


def _nb_matieres_par_classe(classe_ids):
    """{classe_id: nombre de matières distinctes (via les créneaux)} en UNE requête."""
    if not classe_ids:
        return {}
    vus, compte = set(), {}
    for classe_id, matiere_id in (db.session.query(Creneau.classe_id, Matiere.id)
                                  .join(Matiere, Matiere.id == Creneau.matiere_id)
                                  .filter(Creneau.classe_id.in_(classe_ids), creneau_visible()).all()):
        if (classe_id, matiere_id) not in vus:
            vus.add((classe_id, matiere_id))
            compte[classe_id] = compte.get(classe_id, 0) + 1
    return compte


def _enrichir_classes(classes):
    """Ajoute .nb_eleves et .nb_matieres à chaque classe, en 2 requêtes au total."""
    ids = [c.id for c in classes]
    nb_eleves = _nb_eleves_par_classe(ids)
    nb_matieres = _nb_matieres_par_classe(ids)
    for classe in classes:
        classe.nb_eleves = nb_eleves.get(classe.id, 0)
        classe.nb_matieres = nb_matieres.get(classe.id, 0)
    return classes


def _paiements_ecole(classe_ids):
    """
    Totaux de paiement de TOUTE l'école, en UNE requête (au lieu d'une requête
    par élève + par scolarité comme dans l'ancien template).
    Ne compte que les élèves NON archivés, sur l'année scolaire de LEUR classe.
    Retourne (total_attendu, total_paye, total_restant, nb_soldes).
    """
    if not classe_ids:
        return 0.0, 0.0, 0.0, 0

    lignes = (db.session.query(Scolarite.montant_total,
                               func.coalesce(func.sum(Paiement.montant), 0.0))
             .join(Classe, Classe.id == Scolarite.classe_id)
             .join(Eleve, Eleve.id == Scolarite.eleve_id)
             .outerjoin(Paiement, Paiement.scolarite_id == Scolarite.id)
             .filter(Scolarite.classe_id.in_(classe_ids),
                     Scolarite.annee_scolaire == Classe.annee_scolaire,
                     Eleve.archive == False)  # noqa: E712
             .group_by(Scolarite.id)
             .all())

    attendu = paye = restant = 0.0
    soldes = 0
    for total, p in lignes:
        attendu += total
        paye += p
        r = max(0.0, total - p)
        restant += r
        if r <= 0:
            soldes += 1
    return attendu, paye, restant, soldes


def _impayes_par_classe(classe_ids):
    """
    Signal « scolarité impayée » du tableau de bord, en UNE requête pour toute l'école.
    Élèves NON archivés, dans leur classe actuelle, sur l'année scolaire de cette classe.

    {classe_id: {'total':      élèves de la classe,
                 'avec_frais': élèves dont les frais sont définis,
                 'non_soldes': élèves qui doivent encore de l'argent,
                 'rien_paye':  parmi eux, ceux qui n'ont fait aucun versement,
                 'sans_frais': élèves dont les frais n'ont pas été définis}}
    """
    if not classe_ids:
        return {}

    lignes = (db.session.query(Eleve.classe_id, Scolarite.montant_total,
                               func.coalesce(func.sum(Paiement.montant), 0.0))
              .select_from(Eleve)
              .join(Classe, Classe.id == Eleve.classe_id)
              .outerjoin(Scolarite, db.and_(Scolarite.eleve_id == Eleve.id,
                                            Scolarite.annee_scolaire == Classe.annee_scolaire))
              .outerjoin(Paiement, Paiement.scolarite_id == Scolarite.id)
              .filter(Eleve.classe_id.in_(classe_ids), Eleve.archive == False)  # noqa: E712
              .group_by(Eleve.id, Eleve.classe_id, Scolarite.id, Scolarite.montant_total)
              .all())

    resultat = {}
    for classe_id, total, paye in lignes:
        r = resultat.setdefault(classe_id, {'total': 0, 'avec_frais': 0, 'non_soldes': 0,
                                            'rien_paye': 0, 'sans_frais': 0})
        r['total'] += 1
        if total is None:
            r['sans_frais'] += 1
            continue
        r['avec_frais'] += 1
        if total - paye > 0:                 # même règle que Scolarite.est_solde
            r['non_soldes'] += 1
            if paye == 0:
                r['rien_paye'] += 1
    return resultat


def _paiements_classe(classe, eleve_ids):
    """
    {eleve_id: {'montant_total', 'montant_paye', 'montant_restant',
               'est_solde', 'pourcentage_paye'}} pour les élèves de CETTE classe,
    sur l'année scolaire de la classe, en UNE requête.
    Un élève sans scolarité enregistrée n'apparaît pas dans le dict (comme avant,
    où `sc` valait None pour lui).
    """
    if not eleve_ids:
        return {}

    lignes = (db.session.query(Scolarite.eleve_id, Scolarite.montant_total,
                               func.coalesce(func.sum(Paiement.montant), 0.0))
             .outerjoin(Paiement, Paiement.scolarite_id == Scolarite.id)
             .filter(Scolarite.eleve_id.in_(eleve_ids),
                     Scolarite.annee_scolaire == classe.annee_scolaire)
             .group_by(Scolarite.id)
             .all())

    resultat = {}
    for eleve_id, total, paye in lignes:
        restant = max(0.0, total - paye)
        pct = 100 if total == 0 else min(100, int(paye / total * 100))
        resultat[eleve_id] = {
            'montant_total': total,
            'montant_paye': paye,
            'montant_restant': restant,
            'est_solde': restant <= 0,
            'pourcentage_paye': pct,
        }
    return resultat


def _vue_classe(template, classe_id):
    """Logique commune à voir_classe / gestion_classe (et leurs versions arabes) :
    élèves, matières et paiements de la classe, calculés en un nombre de requêtes fixe."""
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != session['ecole_id']:
        return None, None

    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).all()
    matieres = matieres_de_classe(classe_id)
    paiements = _paiements_classe(classe, [e.id for e in eleves])

    contexte = dict(
        classe=classe,
        eleves=eleves,
        matieres=matieres,
        nb_eleves=len(eleves),
        nb_matieres=len(matieres),
        paiements=paiements,
        total_paye_cl=sum(p['montant_paye'] for p in paiements.values()),
        total_attend_cl=sum(p['montant_total'] for p in paiements.values()),
        nb_sold_cl=sum(1 for p in paiements.values() if p['est_solde']),
        rp={
            'paye': sum(p['montant_paye'] for p in paiements.values()),
            'total': sum(p['montant_total'] for p in paiements.values()),
            'soldes': sum(1 for p in paiements.values() if p['est_solde']),
            'avec_scol': len(paiements),
        },
    )
    return template, contexte


# ══════════════════════════════════════════════════════════════
#  Dashboard
# ══════════════════════════════════════════════════════════════

@main_bp.route('/dashboard')
@login_required
def dashboard():
    """Tableau de bord principal de l'école"""
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole:
        flash("École introuvable.", "error")
        return redirect(url_for('auth.login'))

    classes = Classe.query.filter_by(ecole_id=ecole.id).all()
    _enrichir_classes(classes)

    attendu, paye, restant, soldes = _paiements_ecole([c.id for c in classes])

    return render_template('ecole_dashboard.html', ecole=ecole, classes=classes,
                           impayes=_impayes_par_classe([c.id for c in classes]),
                           total_attendu_ecole=attendu,
                           total_paye_ecole=paye,
                           total_restant_ecole=restant,
                           nb_soldes_ecole=soldes)


@main_bp.route('/dashboard_ar')
@login_required
def dashboard_ar():
    """Dashboard en arabe pour les écoles franco-arabes"""
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole:
        flash("يجب تسجيل الدخول أولاً", "error")
        return redirect(url_for('auth.login'))
    if ecole.type_ecole != 'franco-arabe':
        return redirect(url_for('main.dashboard'))

    classes = Classe.query.filter_by(ecole_id=ecole.id).all()
    classe_ids = [c.id for c in classes]

    total_classes = len(classes)
    total_eleves = (Eleve.query.join(Classe, Eleve.classe_id == Classe.id)
                    .filter(Classe.ecole_id == ecole.id, Eleve.archive == False)  # noqa: E712
                    .count())
    attendu, paye, restant, soldes = _paiements_ecole(classe_ids)

    return render_template('dashboard_ar.html',
                           ecole=ecole,
                           classes=classes,
                           impayes=_impayes_par_classe(classe_ids),
                           total_classes=total_classes,
                           total_eleves=total_eleves,
                           total_attendu_ecole=attendu,
                           total_paye_ecole=paye,
                           total_restant_ecole=restant,
                           nb_soldes_ecole=soldes)


# ══════════════════════════════════════════════════════════════
#  Vue d'une classe (française)
# ══════════════════════════════════════════════════════════════

@main_bp.route('/ecole/classe/<int:classe_id>')
@login_required
def voir_classe(classe_id):
    """Vue d'ensemble d'une classe"""
    template, ctx = _vue_classe('voir_classe.html', classe_id)
    if template is None:
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))
    return render_template(template, **ctx)


@main_bp.route('/ecole/gestion/<int:classe_id>')
@login_required
def gestion_classe(classe_id):
    """Page de gestion complète d'une classe"""
    template, ctx = _vue_classe('voir_classe.html', classe_id)  # Utilise le template existant
    if template is None:
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))
    return render_template(template, **ctx)


# ══════════════════════════════════════════════════════════════
#  Vue d'une classe (arabe)
# ══════════════════════════════════════════════════════════════

@main_bp.route('/ecole/classe_ar/<int:classe_id>')
@login_required
def voir_classe_ar(classe_id):
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole or ecole.type_ecole != 'franco-arabe':
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))

    template, ctx = _vue_classe('voir_classe_ar.html', classe_id)
    if template is None:
        flash("Accès non autorisé à cette classe.", "error")
        return redirect(url_for('main.dashboard_ar'))
    return render_template(template, ecole=ecole, **ctx)


@main_bp.route('/ecole/gestion_ar/<int:classe_id>')
@login_required
def gestion_classe_ar(classe_id):
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole or ecole.type_ecole != 'franco-arabe':
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))

    template, ctx = _vue_classe('voir_classe_ar.html', classe_id)
    if template is None:
        flash("Accès non autorisé à cette classe.", "error")
        return redirect(url_for('main.dashboard_ar'))
    return render_template(template, ecole=ecole, **ctx)


# ══════════════════════════════════════════════════════════════
#  Changement de mot de passe
# ══════════════════════════════════════════════════════════════

@main_bp.route('/changer_mot_de_passe', methods=['GET', 'POST'])
@login_required
def changer_mot_de_passe():
    """Permettre à l'école de changer son mot de passe"""
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole:
        flash("École introuvable.", "error")
        return redirect(url_for('auth.login'))

    if request.method == 'POST':
        ancien_mdp = request.form.get('ancien_mdp')
        nouveau_mdp = request.form.get('nouveau_mdp')
        confirmer_mdp = request.form.get('confirmer_mdp')

        if not all([ancien_mdp, nouveau_mdp, confirmer_mdp]):
            flash("Tous les champs sont obligatoires", "error")
            return render_template('changer_mot_de_passe.html', ecole=ecole)

        if not check_password_hash(ecole.mot_de_passe, ancien_mdp):
            flash("L'ancien mot de passe est incorrect", "error")
            return render_template('changer_mot_de_passe.html', ecole=ecole)

        if nouveau_mdp != confirmer_mdp:
            flash("Les nouveaux mots de passe ne correspondent pas", "error")
            return render_template('changer_mot_de_passe.html', ecole=ecole)

        if len(nouveau_mdp) < 6:
            flash("Le mot de passe doit contenir au moins 6 caractères", "error")
            return render_template('changer_mot_de_passe.html', ecole=ecole)

        try:
            ecole.mot_de_passe = generate_password_hash(nouveau_mdp)
            db.session.commit()
            flash("Mot de passe changé avec succès !", "success")
            return redirect(url_for('main.dashboard'))
        except Exception:
            db.session.rollback()
            flash("Erreur lors du changement de mot de passe", "error")
            return render_template('changer_mot_de_passe.html', ecole=ecole)

    return render_template('changer_mot_de_passe.html', ecole=ecole)


@main_bp.route('/changer_mot_de_passe_ar', methods=['GET', 'POST'])
@login_required
def changer_mot_de_passe_ar():
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole:
        return redirect(url_for('auth.login'))

    if request.method == 'POST':
        ancien_mdp    = request.form.get('ancien_mdp')
        nouveau_mdp   = request.form.get('nouveau_mdp')
        confirmer_mdp = request.form.get('confirmer_mdp')

        if not all([ancien_mdp, nouveau_mdp, confirmer_mdp]):
            flash("جميع الحقول إلزامية", "error")
            return render_template('changer_mot_de_passe_ar.html', ecole=ecole)
        if not check_password_hash(ecole.mot_de_passe, ancien_mdp):
            flash("كلمة المرور الحالية غير صحيحة", "error")
            return render_template('changer_mot_de_passe_ar.html', ecole=ecole)
        if nouveau_mdp != confirmer_mdp:
            flash("كلمتا المرور غير متطابقتين", "error")
            return render_template('changer_mot_de_passe_ar.html', ecole=ecole)
        if len(nouveau_mdp) < 6:
            flash("كلمة المرور يجب أن تحتوي على 6 أحرف على الأقل", "error")
            return render_template('changer_mot_de_passe_ar.html', ecole=ecole)

        try:
            ecole.mot_de_passe = generate_password_hash(nouveau_mdp)
            db.session.commit()
            flash("تم تغيير كلمة المرور بنجاح!", "success")
            return redirect(url_for('main.dashboard_ar'))
        except Exception:
            db.session.rollback()
            flash("خطأ أثناء تغيير كلمة المرور", "error")
            return render_template('changer_mot_de_passe_ar.html', ecole=ecole)

    return render_template('changer_mot_de_passe_ar.html', ecole=ecole)
