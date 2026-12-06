from flask import Blueprint, render_template, session, redirect, url_for, flash, request
from sqlalchemy import func

from models import db, Ecole, Classe, Eleve, Matiere, Creneau
from utils import login_required, matieres_de_classe
from werkzeug.security import generate_password_hash, check_password_hash

main_bp = Blueprint('main', __name__)


# ══════════════════════════════════════════════════════════════
#  Outils : statistiques par classe en requêtes groupées
#  (remplace une requête par classe par 1 ou 2 requêtes au total)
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
                                  .filter(Creneau.classe_id.in_(classe_ids)).all()):
        if (classe_id, matiere_id) not in vus:
            vus.add((classe_id, matiere_id))
            compte[classe_id] = compte.get(classe_id, 0) + 1
    return compte


def _enrichir_classes(classes):
    """Ajoute .nb_eleves et .nb_matieres à chaque classe, en 2 requêtes au total
    (au lieu de 2 requêtes PAR classe comme avant)."""
    ids = [c.id for c in classes]
    nb_eleves = _nb_eleves_par_classe(ids)
    nb_matieres = _nb_matieres_par_classe(ids)
    for classe in classes:
        classe.nb_eleves = nb_eleves.get(classe.id, 0)
        classe.nb_matieres = nb_matieres.get(classe.id, 0)
    return classes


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
    _enrichir_classes(classes)   # 2 requêtes au total, quel que soit le nombre de classes

    return render_template('ecole_dashboard.html', ecole=ecole, classes=classes)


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

    # Total des élèves non archivés de l'école, en UNE requête
    # (avant : classe.eleves chargeait les élèves classe par classe, archivés inclus)
    total_classes = len(classes)
    total_eleves = (Eleve.query.join(Classe, Eleve.classe_id == Classe.id)
                    .filter(Classe.ecole_id == ecole.id, Eleve.archive == False)  # noqa: E712
                    .count())

    return render_template('dashboard_ar.html',
                           ecole=ecole,
                           classes=classes,
                           total_classes=total_classes,
                           total_eleves=total_eleves)


# ══════════════════════════════════════════════════════════════
#  Vue d'une classe (française)
# ══════════════════════════════════════════════════════════════

@main_bp.route('/ecole/classe/<int:classe_id>')
@login_required
def voir_classe(classe_id):
    """Vue d'ensemble d'une classe"""
    classe = Classe.query.get_or_404(classe_id)

    if classe.ecole_id != session['ecole_id']:
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))

    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).all()
    matieres = matieres_de_classe(classe_id)

    return render_template(
        'voir_classe.html',
        classe=classe,
        eleves=eleves,
        matieres=matieres,
        nb_eleves=len(eleves),
        nb_matieres=len(matieres)
    )


@main_bp.route('/ecole/gestion/<int:classe_id>')
@login_required
def gestion_classe(classe_id):
    """Page de gestion complète d'une classe"""
    classe = Classe.query.get_or_404(classe_id)

    if classe.ecole_id != session['ecole_id']:
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))

    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).all()
    matieres = matieres_de_classe(classe_id)

    return render_template(
        'voir_classe.html',  # Utilise le template existant
        classe=classe,
        eleves=eleves,
        matieres=matieres,
        nb_eleves=len(eleves),
        nb_matieres=len(matieres)
    )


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

    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != session['ecole_id']:
        flash("Accès non autorisé à cette classe.", "error")
        return redirect(url_for('main.dashboard_ar'))

    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).all()
    matieres = matieres_de_classe(classe_id)

    return render_template(
        'voir_classe_ar.html',
        ecole=ecole,
        classe=classe,
        eleves=eleves,
        matieres=matieres,
        nb_eleves=len(eleves),
        nb_matieres=len(matieres)
    )


@main_bp.route('/ecole/gestion_ar/<int:classe_id>')
@login_required
def gestion_classe_ar(classe_id):
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole or ecole.type_ecole != 'franco-arabe':
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))

    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != session['ecole_id']:
        flash("Accès non autorisé à cette classe.", "error")
        return redirect(url_for('main.dashboard_ar'))

    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).all()
    matieres = matieres_de_classe(classe_id)

    return render_template(
        'voir_classe_ar.html',
        ecole=ecole,
        classe=classe,
        eleves=eleves,
        matieres=matieres,
        nb_eleves=len(eleves),
        nb_matieres=len(matieres)
    )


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