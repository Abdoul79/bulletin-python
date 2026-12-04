import html
import os
import re
import secrets
from datetime import datetime, timedelta
from login_guard import (MAX_ECHECS, bannir_ip, connexions_recentes, debannir_ip,
                         debloquer_ip, debloquer_tout, enregistrer_echec, ip_client,
                         ips_bannies, ips_bloquees, ips_suspectes, ips_surveillees,
                         journaliser, minutes_restantes)

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, session, url_for)
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail
from werkzeug.security import generate_password_hash

from models import db, Ecole, Classe
from security import (check_password_safe, clean_text, hash_token, is_production,
                      sauvegarder_logo, security_log, start_session,
                      valider_mot_de_passe)

auth_bp = Blueprint('auth', __name__)


# ======================================
# CONFIGURATION ADMINISTRATEUR
# ======================================
ADMIN_CREDENTIALS = {
    'email': os.environ.get('ADMIN_EMAIL'),
    'password_hash': os.environ.get('ADMIN_PASSWORD_HASH'),
}

ALLOWED_TYPES = ('francaise', 'franco-arabe', 'arabe', 'franco_arabe')
_EMAIL_RE = re.compile(r'^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$')
_LANG_KEYS = ('lang', 'langue', 'language')


# ======================================
# FONCTIONS UTILITAIRES
# ======================================

def is_admin_logged_in():
    """Vérifier si un administrateur est connecté"""
    return session.get('user_type') == 'admin' and session.get('admin_logged_in') is True


def is_ecole_logged_in():
    """Vérifier si une école est connectée"""
    return session.get('user_type') == 'ecole' and 'ecole_id' in session


def _email_valide(email):
    return bool(email) and len(email) <= 254 and bool(_EMAIL_RE.match(email))


def _type_ecole(valeur):
    """Seules les valeurs connues sont acceptées."""
    return valeur if valeur in ALLOWED_TYPES else 'francaise'


def _langue_session():
    """Langue choisie avant la connexion (conservée après start_session)."""
    return {k: session[k] for k in _LANG_KEYS if k in session}


def _supprimer_logo(nom):
    """Supprime un logo du dossier static/img (nom nettoyé : pas de traversée de chemin)."""
    if not nom:
        return
    chemin = os.path.join('static/img', os.path.basename(nom))
    try:
        if os.path.isfile(chemin):
            os.remove(chemin)
    except OSError as e:
        print(f"Erreur suppression logo: {e}")


# ======================================
# ROUTES PUBLIQUES
# ======================================

@auth_bp.route('/')
def index():
    """Page d'accueil avec bouton WhatsApp si numéro configuré"""
    from models import Config
    whatsapp_number = Config.get('whatsapp_number', '')
    whatsapp_clean = ''.join(filter(str.isdigit, whatsapp_number))
    return render_template('index.html', whatsapp_number=whatsapp_clean)


# ======================================
# ROUTES ADMINISTRATEUR
# ======================================

@auth_bp.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    """Connexion administrateur"""
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')

        if not email or not password:
            flash("Email et mot de passe administrateur requis.", "error")
            return render_template('admin_login.html')

        # ── IP bloquée ? (refusé même avec les bons identifiants) ──
        minutes = minutes_restantes()
        if minutes:
            security_log('admin_connexion_bloquee')
            flash(_t(f"Trop de tentatives échouées. Réessayez dans {minutes} minute(s).",
                     f"محاولات فاشلة كثيرة. أعد المحاولة بعد {minutes} دقيقة."), "error")
            return render_template('admin_login.html')

        admin_email = ADMIN_CREDENTIALS['email'] or ''
        admin_hash = ADMIN_CREDENTIALS['password_hash']

        # Les deux vérifications sont toujours faites (pas de sortie anticipée mesurable)
        email_ok = secrets.compare_digest(email.lower().encode(), admin_email.lower().encode())
        pass_ok = check_password_safe(admin_hash, password)

        if admin_email and admin_hash and email_ok and pass_ok:
            start_session(**_langue_session(), admin_logged_in=True,
                          user_type='admin', admin_email=admin_email)
            security_log('admin_connexion_ok')
            flash("✅ Connexion administrateur réussie !", "success")
            return redirect(url_for('auth.register_ecole'))

        # ── Échec : on compte la tentative pour cette IP ──
        restantes = enregistrer_echec()
        security_log('admin_connexion_echec', email=email[:80])

        if restantes == 0:
            flash(_t(f"{MAX_ECHECS} tentatives échouées : connexion bloquée pendant 1 heure.",
                     f"{MAX_ECHECS} محاولات فاشلة: تم إيقاف الدخول لمدة ساعة واحدة."), "error")
        else:
            flash(_t(f"❌ Identifiants administrateur incorrects. Il vous reste {restantes} tentative(s).",
                     f"❌ بيانات المسؤول غير صحيحة. تبقّى لك {restantes} محاولة."), "error")

    return render_template('admin_login.html')

@auth_bp.route('/admin/register', methods=['GET', 'POST'])
def register_ecole():
    """Enregistrement et gestion des écoles - RÉSERVÉ AUX ADMINISTRATEURS"""

    if not is_admin_logged_in():
        flash("⚠️ Accès réservé aux administrateurs.", "warning")
        return redirect(url_for('auth.admin_login'))

    # Écoles actives/suspendues (pas les demandes en attente)
    ecoles = Ecole.query.filter(Ecole.statut != 'en_attente').order_by(Ecole.id.desc()).all()
    # Demandes d'inscription en attente de validation
    demandes = Ecole.query.filter_by(statut='en_attente').order_by(Ecole.id.desc()).all()

    if request.method == 'POST':
        nom = clean_text(request.form.get('nom'), 150)
        email = clean_text(request.form.get('email'), 254).lower()
        password = request.form.get('password', '')
        directeur = clean_text(request.form.get('directeur'), 150)
        adresse = clean_text(request.form.get('adresse'), 250)
        telephone = clean_text(request.form.get('telephone'), 30)
        type_ecole = _type_ecole(request.form.get('type_ecole', 'francaise'))

        if not all([nom, email, password]):
            flash("Tous les champs obligatoires doivent être remplis.", "error")
            return render_template('register_ecole.html', ecoles=ecoles, demandes=demandes)

        if not _email_valide(email):
            flash("Adresse email invalide.", "error")
            return render_template('register_ecole.html', ecoles=ecoles, demandes=demandes)

        erreurs = valider_mot_de_passe(password, email=email)
        if erreurs:
            flash(erreurs[0], "error")
            return render_template('register_ecole.html', ecoles=ecoles, demandes=demandes)

        if Ecole.query.filter(db.func.lower(Ecole.email) == email).first():
            flash("❌ Cet email est déjà utilisé par une autre école.", "error")
            return render_template('register_ecole.html', ecoles=ecoles, demandes=demandes)

        try:
            logo = sauvegarder_logo(request.files.get('logo'))
        except ValueError as e:
            flash(str(e), "error")
            return render_template('register_ecole.html', ecoles=ecoles, demandes=demandes)

        try:
            ecole = Ecole(
                nom=nom,
                email=email,
                mot_de_passe=generate_password_hash(password),
                directeur=directeur,
                adresse=adresse,
                telephone=telephone,
                logo=logo,
                type_ecole=type_ecole,
                statut='actif'          # Ajout admin → directement actif
            )
            db.session.add(ecole)
            db.session.commit()

            security_log('admin_ecole_creee', ecole=ecole.id)
            flash(f"✅ École '{nom}' enregistrée avec succès !", "success")
            return redirect(url_for('auth.register_ecole'))

        except Exception:
            db.session.rollback()
            _supprimer_logo(logo)
            current_app.logger.exception("Erreur enregistrement école")
            flash("❌ Erreur lors de l'enregistrement de l'école.", "error")
            return render_template('register_ecole.html', ecoles=ecoles, demandes=demandes)

    return render_template('register_ecole.html', ecoles=ecoles, demandes=demandes)


@auth_bp.route('/admin/settings', methods=['GET', 'POST'])
def admin_settings():
    """Paramètres admin : numéro WhatsApp, etc."""
    if not is_admin_logged_in():
        flash("⚠️ Accès réservé aux administrateurs.", "warning")
        return redirect(url_for('auth.admin_login'))

    from models import Config

    if request.method == 'POST':
        whatsapp = clean_text(request.form.get('whatsapp_number'), 30)
        Config.set('whatsapp_number', whatsapp)
        flash("✅ Paramètres enregistrés avec succès !", "success")
        return redirect(url_for('auth.admin_settings'))

    whatsapp_number = Config.get('whatsapp_number', '')
    return render_template('admin_settings.html', whatsapp_number=whatsapp_number)


@auth_bp.route('/admin/ips-bloquees')
def admin_ips_bloquees():
    """Écran admin : IP bloquées après 3 échecs de connexion"""
    if not is_admin_logged_in():
        flash("⚠️ Accès réservé aux administrateurs.", "warning")
        return redirect(url_for('auth.admin_login'))

    return render_template('admin_ips_bloquees.html',
                           bloquees=ips_bloquees(),
                           surveillees=ips_surveillees(),
                           mon_ip=ip_client())


@auth_bp.route('/admin/debloquer_ip', methods=['POST'])
def admin_debloquer_ip():
    """Débloque une adresse IP (ou remet son compteur à zéro)"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    ip = clean_text(request.form.get('ip'), 64)
    if ip and debloquer_ip(ip):
        security_log('admin_ip_debloquee', ip_debloquee=ip)
        flash(f"✅ L'adresse {ip} peut de nouveau se connecter.", "success")
    else:
        flash("Adresse introuvable (déjà débloquée ?).", "warning")
    return redirect(url_for('auth.admin_ips_bloquees'))


@auth_bp.route('/admin/debloquer_tout', methods=['POST'])
def admin_debloquer_tout():
    """Débloque toutes les adresses IP bloquées"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    n = debloquer_tout()
    security_log('admin_ips_debloquees', nombre=n)
    flash(f"✅ {n} adresse(s) débloquée(s).", "success")
    return redirect(url_for('auth.admin_ips_bloquees'))

@auth_bp.route('/admin/edit_ecole', methods=['POST'])
def admin_edit_ecole():
    """Modifier une école"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    ecole_id = request.form.get('ecole_id', type=int)
    nom = clean_text(request.form.get('nom'), 150)
    email = clean_text(request.form.get('email'), 254).lower()
    directeur = clean_text(request.form.get('directeur'), 150)
    telephone = clean_text(request.form.get('telephone'), 30)
    adresse = clean_text(request.form.get('adresse'), 250)
    type_ecole = _type_ecole(request.form.get('type_ecole', 'francaise'))

    if not nom or not _email_valide(email):
        flash("Nom et adresse email valides obligatoires.", "error")
        return redirect(url_for('auth.register_ecole'))

    try:
        ecole = db.session.get(Ecole, ecole_id) if ecole_id else None
        if ecole:
            autre_ecole = Ecole.query.filter(db.func.lower(Ecole.email) == email,
                                             Ecole.id != ecole.id).first()
            if autre_ecole:
                flash("Cet email est déjà utilisé par une autre école", "error")
                return redirect(url_for('auth.register_ecole'))

            ecole.nom = nom
            ecole.email = email
            ecole.directeur = directeur
            ecole.telephone = telephone
            ecole.adresse = adresse
            ecole.type_ecole = type_ecole
            db.session.commit()
            security_log('admin_ecole_modifiee', ecole=ecole.id)
            flash(f"École '{nom}' modifiée avec succès", "success")
        else:
            flash("École introuvable", "error")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur modification école")
        flash("Erreur lors de la modification", "error")

    return redirect(url_for('auth.register_ecole'))


@auth_bp.route('/admin/toggle_status', methods=['POST'])
def admin_toggle_status():
    """Suspendre/Activer une école"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    ecole_id = request.form.get('ecole_id', type=int)
    action = request.form.get('action')
    if action not in ('suspendre', 'activer'):
        flash("Action invalide.", "error")
        return redirect(url_for('auth.register_ecole'))

    try:
        ecole = db.session.get(Ecole, ecole_id) if ecole_id else None
        if ecole:
            ecole.statut = 'suspendu' if action == 'suspendre' else 'actif'
            db.session.commit()
            security_log('admin_statut_ecole', ecole=ecole.id, statut=ecole.statut)
            action_text = 'suspendue' if ecole.statut == 'suspendu' else 'activée'
            flash(f"École '{ecole.nom}' {action_text} avec succès", "success")
        else:
            flash("École introuvable", "error")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur changement de statut")
        flash("Erreur lors du changement de statut", "error")

    return redirect(url_for('auth.register_ecole'))


@auth_bp.route('/admin/delete_ecole', methods=['POST'])
def admin_delete_ecole():
    """Supprimer une école définitivement avec toutes ses données"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    ecole_id = request.form.get('ecole_id', type=int)

    try:
        ecole = db.session.get(Ecole, ecole_id) if ecole_id else None
        if ecole:
            nom = ecole.nom
            logo = getattr(ecole, 'logo', None)

            from models import (Eleve, Note, Matiere, Creneau, Professeur,
                                ProfesseurAffectation, BulletinVerification,
                                PasswordResetToken)

            # ── Identifiants concernés ──────────────────────────────
            classe_ids = [c.id for c in Classe.query.filter_by(ecole_id=ecole.id).all()]
            eleve_ids = []
            if classe_ids:
                eleve_ids = [e.id for e in
                             Eleve.query.filter(Eleve.classe_id.in_(classe_ids)).all()]
            matiere_ids = [m.id for m in
                           Matiere.query.filter_by(ecole_id=ecole.id).all()]
            prof_ids = [p.id for p in
                        Professeur.query.filter_by(ecole_id=ecole.id).all()]

            # ── Suppression dans l'ordre des dépendances ────────────
            # 1) Notes (élèves de l'école + matières de l'école)
            if eleve_ids:
                Note.query.filter(Note.eleve_id.in_(eleve_ids)) \
                          .delete(synchronize_session=False)
            if matiere_ids:
                Note.query.filter(Note.matiere_id.in_(matiere_ids)) \
                          .delete(synchronize_session=False)

            # 2) Codes de vérification des bulletins
            if eleve_ids:
                BulletinVerification.query \
                    .filter(BulletinVerification.eleve_id.in_(eleve_ids)) \
                    .delete(synchronize_session=False)

            # 3) Affectations des professeurs (par classe, matière ou professeur)
            if classe_ids:
                ProfesseurAffectation.query \
                    .filter(ProfesseurAffectation.classe_id.in_(classe_ids)) \
                    .delete(synchronize_session=False)
            if matiere_ids:
                ProfesseurAffectation.query \
                    .filter(ProfesseurAffectation.matiere_id.in_(matiere_ids)) \
                    .delete(synchronize_session=False)
            if prof_ids:
                ProfesseurAffectation.query \
                    .filter(ProfesseurAffectation.professeur_id.in_(prof_ids)) \
                    .delete(synchronize_session=False)

            # 4) Créneaux des emplois du temps
            if classe_ids:
                Creneau.query.filter(Creneau.classe_id.in_(classe_ids)) \
                             .delete(synchronize_session=False)
            if matiere_ids:
                Creneau.query.filter(Creneau.matiere_id.in_(matiere_ids)) \
                             .delete(synchronize_session=False)

            # 5) Élèves, puis matières du catalogue, puis classes
            if eleve_ids:
                Eleve.query.filter(Eleve.id.in_(eleve_ids)) \
                           .delete(synchronize_session=False)
            if matiere_ids:
                Matiere.query.filter(Matiere.id.in_(matiere_ids)) \
                             .delete(synchronize_session=False)
            if classe_ids:
                Classe.query.filter(Classe.id.in_(classe_ids)) \
                            .delete(synchronize_session=False)

            # 6) Professeurs et jetons de réinitialisation
            if prof_ids:
                Professeur.query.filter(Professeur.id.in_(prof_ids)) \
                                .delete(synchronize_session=False)
            PasswordResetToken.query.filter_by(ecole_id=ecole.id) \
                                    .delete(synchronize_session=False)

            # 7) L'école elle-même
            db.session.expire_all()
            ecole = db.session.get(Ecole, ecole_id)
            if ecole:
                db.session.delete(ecole)
            db.session.commit()

            _supprimer_logo(logo)   # seulement après le succès de la suppression en base
            security_log('admin_ecole_supprimee', ecole=ecole_id)
            flash(f"École '{nom}' et toutes ses données supprimées définitivement", "success")
        else:
            flash("École introuvable", "error")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur suppression école")
        flash("Erreur lors de la suppression. Consultez les journaux du serveur.", "error")

    return redirect(url_for('auth.register_ecole'))


@auth_bp.route('/admin/approve_ecole', methods=['POST'])
def admin_approve_ecole():
    """Accepter une demande d'inscription d'école"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    ecole_id = request.form.get('ecole_id', type=int)

    try:
        ecole = db.session.get(Ecole, ecole_id) if ecole_id else None
        if ecole and ecole.statut == 'en_attente':
            ecole.statut = 'actif'
            db.session.commit()
            security_log('admin_demande_acceptee', ecole=ecole.id)
            flash(f"✅ Demande de '{ecole.nom}' acceptée. L'école est maintenant active.", "success")
        else:
            flash("Demande introuvable ou déjà traitée.", "error")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur approbation")
        flash("Erreur lors de l'approbation.", "error")

    return redirect(url_for('auth.register_ecole', tab='demandes'))


@auth_bp.route('/admin/reject_ecole', methods=['POST'])
def admin_reject_ecole():
    """Refuser et supprimer une demande d'inscription d'école"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    ecole_id = request.form.get('ecole_id', type=int)

    try:
        ecole = db.session.get(Ecole, ecole_id) if ecole_id else None
        if ecole and ecole.statut == 'en_attente':
            nom = ecole.nom
            logo = ecole.logo
            db.session.delete(ecole)
            db.session.commit()
            _supprimer_logo(logo)
            security_log('admin_demande_refusee', ecole=ecole_id)
            flash(f"❌ Demande de '{nom}' refusée et supprimée.", "warning")
        else:
            flash("Demande introuvable ou déjà traitée.", "error")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur refus de demande")
        flash("Erreur lors du refus.", "error")

    return redirect(url_for('auth.register_ecole', tab='demandes'))


@auth_bp.route('/admin/logout')
def admin_logout():
    """Déconnexion administrateur"""
    security_log('admin_deconnexion')
    session.clear()
    flash("Déconnexion administrateur réussie", "info")
    return redirect(url_for('auth.index'))


# ======================================
# ROUTES ÉCOLES
# ======================================
def _t(fr, ar):
    """Message dans la langue choisie sur la page de connexion."""
    lang = request.form.get('lang') or session.get('lang')
    return ar if lang == 'ar' else fr


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    """Connexion d'une école"""
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')

        if not email or not password:
            flash("Email et mot de passe requis.", "error")
            return render_template('login.html')

        # ── IP bloquée ? (refusé même avec le bon mot de passe) ──
        minutes = minutes_restantes()
        if minutes:
            security_log('connexion_bloquee')
            flash(_t(f"Trop de tentatives échouées. Réessayez dans {minutes} minute(s).",
                     f"محاولات فاشلة كثيرة. أعد المحاولة بعد {minutes} دقيقة."), "error")
            return render_template('login.html')

        ecole = Ecole.query.filter(db.func.lower(Ecole.email) == email.lower()).first()

        # Vérification en temps constant, même si le compte n'existe pas
        mot_de_passe_ok = check_password_safe(ecole.mot_de_passe if ecole else None, password)

        if ecole and mot_de_passe_ok:
            statut = getattr(ecole, 'statut', 'actif')

            if statut == 'en_attente':
                flash("⏳ Votre demande d'inscription est en attente de validation par l'administrateur.", "error")
                return render_template('login.html')

            if statut == 'suspendu':
                security_log('connexion_ecole_suspendue', ecole=ecole.id)
                flash("Votre école est actuellement suspendue. Contactez l'administrateur.", "error")
                return render_template('login.html')

            # Nouvelle session propre (anti fixation de session), langue conservée
            start_session(**_langue_session(), ecole_id=ecole.id, ecole_nom=ecole.nom,
                          user_type='ecole', type_ecole=ecole.type_ecole)
            security_log('connexion_ok', ecole=ecole.id)

            flash(f"Bienvenue {ecole.nom} !", "success")

            if ecole.type_ecole == 'franco-arabe':
                return redirect(url_for('main.dashboard_ar'))
            else:
                return redirect(url_for('main.dashboard'))

        # ── Échec : on compte la tentative pour cette IP ──
        restantes = enregistrer_echec()
        security_log('connexion_echec', email=email[:80])

        if restantes == 0:
            flash(_t(f"{MAX_ECHECS} tentatives échouées : connexion bloquée pendant 1 heure.",
                     f"{MAX_ECHECS} محاولات فاشلة: تم إيقاف الدخول لمدة ساعة واحدة."), "error")
        else:
            flash(_t(f"Email ou mot de passe incorrect. Il vous reste {restantes} tentative(s).",
                     f"البريد أو كلمة المرور غير صحيحة. تبقّى لك {restantes} محاولة."), "error")

    return render_template('login.html')



_DUREES_BAN = {'1h': 1, '24h': 24, '7j': 168, 'permanent': None}
@auth_bp.route('/admin/ips-bloquees')
def admin_ips_bloquees():
    """Écran admin : sécurité des connexions (journal, bannissements, blocages)"""
    if not is_admin_logged_in():
        flash("⚠️ Accès réservé aux administrateurs.", "warning")
        return redirect(url_for('auth.admin_login'))

    return render_template('admin_ips_bloquees.html',
                           bannies=ips_bannies(),
                           bloquees=ips_bloquees(),
                           surveillees=ips_surveillees(),
                           suspectes=ips_suspectes(),
                           connexions=connexions_recentes(60),
                           mon_ip=ip_client())


@auth_bp.route('/admin/bannir_ip', methods=['POST'])
def admin_bannir_ip():
    """Bannit une adresse IP : tout le site lui est refusé"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    duree = request.form.get('duree', '24h')
    if duree not in _DUREES_BAN:
        duree = '24h'
    raison = clean_text(request.form.get('raison'), 200)

    try:
        cle = bannir_ip(request.form.get('ip'), raison, _DUREES_BAN[duree])
    except ValueError as e:
        flash(str(e), "error")
    else:
        security_log('admin_ip_bannie', ip_bannie=cle, duree=duree)
        flash(f"🚫 L'adresse {cle} est bannie ({'permanent' if duree == 'permanent' else duree}).", "success")
    return redirect(url_for('auth.admin_ips_bloquees'))


@auth_bp.route('/admin/debannir_ip', methods=['POST'])
def admin_debannir_ip():
    """Retire le bannissement d'une adresse IP"""
    if not is_admin_logged_in():
        flash("Accès réservé aux administrateurs", "error")
        return redirect(url_for('auth.admin_login'))

    ip = clean_text(request.form.get('ip'), 64)
    if debannir_ip(ip):
        security_log('admin_ip_debannie', ip_debannie=ip)
        flash(f"✅ Le bannissement de {ip} est retiré.", "success")
    else:
        flash("Adresse introuvable (déjà retirée ?).", "warning")
    return redirect(url_for('auth.admin_ips_bloquees'))



@auth_bp.route('/register', methods=['GET', 'POST'])
def ecole_register():
    """Auto-inscription d'une école — compte créé avec statut 'en_attente'"""
    if request.method == 'POST':
        nom = clean_text(request.form.get('nom'), 150)
        email = clean_text(request.form.get('email'), 254).lower()
        password = request.form.get('password', '')
        directeur = clean_text(request.form.get('directeur'), 150)
        adresse = clean_text(request.form.get('adresse'), 250)
        telephone = clean_text(request.form.get('telephone'), 30)
        type_ecole = _type_ecole(request.form.get('type_ecole', 'francaise'))

        if not all([nom, email, password]):
            flash("Nom, email et mot de passe sont obligatoires.", "error")
            return render_template('login.html', open_register=True)

        if not _email_valide(email):
            flash("Adresse email invalide.", "error")
            return render_template('login.html', open_register=True)

        erreurs = valider_mot_de_passe(password, email=email)
        if erreurs:
            flash(erreurs[0], "error")
            return render_template('login.html', open_register=True)

        if Ecole.query.filter(db.func.lower(Ecole.email) == email).first():
            flash("❌ Cet email est déjà utilisé.", "error")
            return render_template('login.html', open_register=True)

        try:
            logo = sauvegarder_logo(request.files.get('logo'))
        except ValueError as e:
            flash(str(e), "error")
            return render_template('login.html', open_register=True)

        try:
            ecole = Ecole(
                nom=nom,
                email=email,
                mot_de_passe=generate_password_hash(password),
                directeur=directeur,
                adresse=adresse,
                telephone=telephone,
                logo=logo,
                type_ecole=type_ecole,
                statut='en_attente'     # ← En attente de validation admin
            )
            db.session.add(ecole)
            db.session.commit()
            security_log('inscription_ecole', ecole=ecole.id)

            # Redirige vers login avec indicateur de succès
            return redirect(url_for('auth.login', registered=1))

        except Exception:
            db.session.rollback()
            _supprimer_logo(logo)
            current_app.logger.exception("Erreur inscription école")
            flash("❌ Erreur lors de l'inscription. Veuillez réessayer.", "error")
            return render_template('login.html', open_register=True)

    # GET → affiche le formulaire d'inscription
    return render_template('login.html', open_register=True)


@auth_bp.route('/logout')
def logout():
    """Déconnexion (école ou admin)"""
    user_type = session.get('user_type')
    session.clear()

    if user_type == 'admin':
        flash("Déconnexion administrateur réussie.", "info")
    else:
        flash("Vous avez été déconnecté.", "info")

    return redirect(url_for('auth.index'))


# ════════════════════════════════════════════════════════════════
#  MOT DE PASSE OUBLIÉ (SendGrid)
#  Nécessite la table PasswordResetToken dans models.py
#  ⚠️ La colonne `token` doit accepter au moins 64 caractères (hash SHA-256).
# ════════════════════════════════════════════════════════════════

def envoyer_email_reset(destinataire_email, destinataire_nom, reset_url):
    """Envoie l'email de réinitialisation via SendGrid"""
    api_key = os.environ.get('SENDGRID_API_KEY')
    from_email = os.environ.get('SENDGRID_FROM_EMAIL', 'noreply@edubulletin.app')

    if not api_key:
        print("⚠️ SENDGRID_API_KEY non configuré")
        return False

    # Les données saisies par l'utilisateur sont échappées avant d'entrer dans le HTML
    destinataire_nom = html.escape(destinataire_nom or '')
    destinataire_email_html = html.escape(destinataire_email or '')

    message = Mail(
        from_email=from_email,
        to_emails=destinataire_email,
        subject='🔐 Réinitialisation de votre mot de passe EduBulletin',
        html_content=f"""
<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"></head>
<body style="font-family:'DM Sans',Arial,sans-serif;background:#f5f0e8;margin:0;padding:24px;">
  <div style="max-width:520px;margin:0 auto;background:white;border-radius:18px;overflow:hidden;box-shadow:0 8px 32px rgba(0,0,0,0.08);">

    <!-- Header -->
    <div style="background:#0d1117;padding:24px 32px;text-align:center;">
      <div style="display:inline-flex;align-items:center;gap:10px;">
        <div style="width:36px;height:36px;background:#c9a84c;border-radius:9px;display:inline-flex;align-items:center;justify-content:center;font-size:18px;">🎓</div>
        <span style="font-size:1.1rem;font-weight:800;color:#e8edf2;">EduBulletin</span>
      </div>
    </div>

    <!-- Body -->
    <div style="padding:32px;">
      <h2 style="font-size:1.2rem;color:#0d1117;margin-bottom:8px;">Réinitialisation du mot de passe</h2>
      <p style="color:#6b7685;font-size:13px;line-height:1.7;margin-bottom:24px;">
        Bonjour <strong style="color:#0d1117;">{destinataire_nom}</strong>,<br>
        Vous avez demandé à réinitialiser votre mot de passe EduBulletin.
        Cliquez sur le bouton ci-dessous pour en créer un nouveau.
      </p>

      <!-- Bouton -->
      <div style="text-align:center;margin-bottom:24px;">
        <a href="{reset_url}"
           style="display:inline-block;background:#0d1117;color:#c9a84c;padding:14px 32px;border-radius:12px;text-decoration:none;font-weight:800;font-size:14px;letter-spacing:0.3px;">
          🔐 Réinitialiser mon mot de passe
        </a>
      </div>

      <!-- Lien texte -->
      <p style="color:#6b7685;font-size:11px;text-align:center;margin-bottom:16px;">
        Ou copiez ce lien dans votre navigateur :<br>
        <a href="{reset_url}" style="color:#c9a84c;word-break:break-all;">{reset_url}</a>
      </p>

      <!-- Avertissement -->
      <div style="background:#fff8e7;border:1px solid rgba(201,168,76,0.3);border-radius:10px;padding:12px 16px;">
        <p style="color:#7a5c10;font-size:11px;margin:0;line-height:1.6;">
          ⏰ <strong>Ce lien expire dans 1 heure.</strong><br>
          Si vous n'avez pas demandé cette réinitialisation, ignorez cet email.
          Votre mot de passe ne sera pas modifié.
        </p>
      </div>
    </div>

    <!-- Footer -->
    <div style="background:#f8f9fa;border-top:1px solid #e8edf2;padding:16px 32px;text-align:center;">
      <p style="color:#aab0ba;font-size:10px;margin:0;">
        EduBulletin — Système de gestion scolaire 🇨🇮<br>
        Cet email a été envoyé à {destinataire_email_html}
      </p>
    </div>

  </div>
</body>
</html>
        """
    )

    try:
        sg = SendGridAPIClient(api_key)
        response = sg.send(message)
        print(f"✅ Email reset envoyé — status {response.status_code}")
        return True
    except Exception as e:
        print(f"❌ Erreur SendGrid : {e}")
        return False


@auth_bp.route('/mot-de-passe-oublie', methods=['GET', 'POST'])
def mot_de_passe_oublie():
    if request.method == 'POST':
        from models import PasswordResetToken

        email = request.form.get('email', '').strip().lower()
        if not email:
            flash("Veuillez saisir votre adresse email.", "error")
            return redirect(url_for('auth.mot_de_passe_oublie'))

        ecole = Ecole.query.filter(db.func.lower(Ecole.email) == email).first()

        # Toujours afficher le même message (sécurité — ne pas révéler si l'email existe)
        if ecole:
            # URL de base : variable d'environnement obligatoire en production
            # (l'en-tête Host peut être falsifié → lien de réinitialisation piégé)
            base_url = os.environ.get('APP_BASE_URL')
            if not base_url and not is_production():
                base_url = request.host_url
            if base_url:
                base_url = base_url.rstrip('/')

                # Invalider les anciens tokens
                PasswordResetToken.query.filter_by(ecole_id=ecole.id, used=False).update({'used': True})
                db.session.flush()

                # Créer un nouveau token : seul son HASH est stocké en base
                token = secrets.token_urlsafe(32)
                reset_token = PasswordResetToken(
                    ecole_id=ecole.id,
                    token=hash_token(token),
                    expires_at=datetime.utcnow() + timedelta(hours=1)
                )
                db.session.add(reset_token)
                db.session.commit()
                security_log('reset_mdp_demande', ecole=ecole.id)

                reset_url = f"{base_url}/reinitialiser-mot-de-passe/{token}"
                envoyer_email_reset(ecole.email, ecole.nom, reset_url)
            else:
                current_app.logger.error("APP_BASE_URL non définie : e-mail de réinitialisation non envoyé.")

        flash(
            "Si cette adresse email est enregistrée, vous recevrez un lien de réinitialisation dans quelques minutes.",
            "success"
        )
        return redirect(url_for('auth.mot_de_passe_oublie'))

    return render_template('forgot_password.html')


@auth_bp.route('/reinitialiser-mot-de-passe/<string:token>', methods=['GET', 'POST'])
def reinitialiser_mot_de_passe(token):
    from models import PasswordResetToken

    reset_token = PasswordResetToken.query.filter_by(token=hash_token(token), used=False).first()

    # Vérifier validité du token
    if not reset_token or reset_token.expires_at < datetime.utcnow():
        security_log('reset_mdp_jeton_invalide')
        flash("Ce lien est invalide ou a expiré. Veuillez faire une nouvelle demande.", "error")
        return redirect(url_for('auth.mot_de_passe_oublie'))

    if request.method == 'POST':
        password         = request.form.get('password', '')
        password_confirm = request.form.get('password_confirm', '')

        ecole = reset_token.ecole

        erreurs = valider_mot_de_passe(password, email=ecole.email)
        if erreurs:
            flash(erreurs[0], "error")
            return redirect(url_for('auth.reinitialiser_mot_de_passe', token=token))

        if password != password_confirm:
            flash("Les mots de passe ne correspondent pas.", "error")
            return redirect(url_for('auth.reinitialiser_mot_de_passe', token=token))

        # Mettre à jour le mot de passe
        ecole.mot_de_passe = generate_password_hash(password)

        # Invalider ce jeton ET tous les autres jetons de l'école
        PasswordResetToken.query.filter_by(ecole_id=ecole.id, used=False).update({'used': True})
        db.session.commit()
        security_log('reset_mdp_ok', ecole=ecole.id)

        flash("Mot de passe mis à jour avec succès ! Vous pouvez vous connecter.", "success")
        return redirect(url_for('auth.login'))

    return render_template('reset_password.html', token=token)
