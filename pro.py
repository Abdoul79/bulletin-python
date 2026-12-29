"""
pro.py  (à placer à côté de models.py et utils.py)
─────────────────────────────────────────────────────────────
Version Pro d'une école (Ecole.version_pro), activée par l'administrateur.
Réservé à la version Pro : télécharger / imprimer TOUS les bulletins d'une
classe, et TOUS les certificats d'une classe.
(Un bulletin ou un certificat à la fois reste accessible à toutes les écoles.)
"""
from functools import wraps
from urllib.parse import urlsplit

from flask import flash, redirect, request, session, url_for

from models import db, Ecole
from security import security_log


def pro_required(f):
    """
    À placer sous @login_required. Bloque la route côté serveur : cacher le bouton
    ne suffit pas, l'adresse peut être tapée directement dans le navigateur.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        ecole = db.session.get(Ecole, session.get('ecole_id')) if session.get('ecole_id') else None
        if ecole and ecole.version_pro:
            return f(*args, **kwargs)
        if ecole and ecole.type_ecole == 'franco-arabe':
            flash("هذه الميزة متاحة في النسخة Pro فقط. اتصل بإدارة EduBulletin لتفعيلها.", "warning")
            return redirect(url_for('main.dashboard_ar'))
        flash("Cette fonction est réservée à la version Pro. "
              "Contactez l'administrateur EduBulletin pour l'activer.", "warning")
        return redirect(url_for('main.dashboard'))
    return decorated


def changer_version_pro():
    """
    Active (pro=1) ou désactive (pro=0) la version Pro d'une école.
    ⚠ À appeler UNIQUEMENT depuis une route protégée pour l'administrateur.
    """
    ecole = db.session.get(Ecole, request.form.get('ecole_id', type=int) or 0)
    if not ecole:
        flash("École introuvable.", "error")
    else:
        ecole.version_pro = request.form.get('pro') == '1'
        db.session.commit()
        security_log('version_pro', ecole=ecole.id, actif=ecole.version_pro)
        flash(f"Version Pro {'activée' if ecole.version_pro else 'désactivée'} pour {ecole.nom}.", "success")
    # Retour à la page d'administration, onglet « Gestion des écoles »
    return redirect((urlsplit(request.referrer or '').path or '/') + '?tab=gestion')