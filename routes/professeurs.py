"""
routes/professeurs.py
Blueprint gestion des professeurs + authentification professeur
"""
import re
from functools import wraps

from flask import (Blueprint, render_template, request, redirect,
                   url_for, flash as _flash, session, jsonify)
from werkzeug.security import generate_password_hash

from login_guard import MAX_ECHECS, enregistrer_echec, minutes_restantes

from models import db, Ecole, Classe, Matiere, Professeur, ProfesseurAffectation, Note, Eleve
from utils import login_required, matieres_de_classe, validate_note
from security import (check_password_safe, clean_text, security_log,
                      start_session, valider_mot_de_passe)

professeurs_bp = Blueprint('professeurs', __name__)

TRIMESTRES = ('T1', 'T2', 'T3')
_EMAIL_RE = re.compile(r'^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$')
_LANG_KEYS = ('prof_lang', 'lang', 'langue', 'language')

# ═════════════ LANGUE (FR / AR) ═════════════
ARABIC_TYPES = ('arabe', 'franco_arabe', 'franco-arabe')


def school_is_arabic(ecole):
    """Côté école : langue de session en priorité, sinon type d'école"""
    lang = session.get('lang') or session.get('langue') or session.get('language') or ''
    if lang in ('ar', 'arabic', 'arabe'):
        return True
    return bool(ecole) and ecole.type_ecole in ARABIC_TYPES


def prof_is_arabic(prof=None):
    """Côté professeur : choix explicite (?lang=) sinon école purement arabe"""
    pl = session.get('prof_lang')
    if pl:
        return pl == 'ar'
    return bool(prof) and prof.ecole.type_ecole == 'arabe'


def tpl(name, arabic):
    return name.replace('.html', '_ar.html') if arabic else name


_FLASH_AR = [
    (r'^Tous les champs obligatoires doivent être remplis\.$', 'يجب ملء جميع الحقول الإلزامية.'),
    (r'^Adresse email invalide\.$', 'عنوان البريد الإلكتروني غير صالح.'),
    # Règles de mot de passe (security.valider_mot_de_passe)
    (r'^Le mot de passe doit contenir au moins 8 caractères\.$', 'يجب أن تحتوي كلمة المرور على 8 أحرف على الأقل.'),
    (r'^Le mot de passe est trop long \(128 caractères maximum\)\.$', 'كلمة المرور طويلة جداً (128 حرفاً كحد أقصى).'),
    (r'^Le mot de passe doit contenir au moins une lettre et un chiffre\.$', 'يجب أن تحتوي كلمة المرور على حرف ورقم على الأقل.'),
    (r'^Ce mot de passe est trop courant\. Choisissez-en un autre\.$', 'كلمة المرور شائعة جداً. اختر كلمة أخرى.'),
    (r"^Le mot de passe ne doit pas être identique à l'e-mail\.$", 'يجب ألا تكون كلمة المرور مطابقة للبريد الإلكتروني.'),
    (r"^L'email (.+) est déjà utilisé\.$", 'البريد الإلكتروني {0} مستخدم مسبقاً.'),
    (r'^Professeur (.+) ajouté avec succès\.$', 'تمت إضافة الأستاذ {0} بنجاح.'),
    (r'^Professeur (.+) supprimé\.$', 'تم حذف الأستاذ {0}.'),
    (r'^Professeur (.+) activé\.$', 'تم تفعيل الأستاذ {0}.'),
    (r'^Professeur (.+) désactivé\.$', 'تم تعطيل الأستاذ {0}.'),
    (r'^Mot de passe de (.+) réinitialisé\.$', 'تمت إعادة تعيين كلمة مرور {0}.'),
    (r'^Sélectionnez une classe et une matière\.$', 'اختر قسماً ومادة.'),
    (r"^Cette matière n'est pas dans l'emploi du temps de cette classe\.$", 'هذه المادة غير موجودة في جدول هذا القسم.'),
    (r'^Accès non autorisé\.$', 'إجراء غير مصرح به.'),
    (r'^Cette affectation existe déjà\.$', 'هذا التعيين موجود مسبقاً.'),
    (r'^Affectation ajoutée\.$', 'تمت إضافة التعيين.'),
    (r'^Affectation supprimée\.$', 'تم حذف التعيين.'),
    (r'^Email ou mot de passe incorrect\.$', 'البريد الإلكتروني أو كلمة المرور غير صحيحة.'),
    (r'^Votre compte est désactivé\. Contactez votre école\.$', 'حسابك معطل. اتصل بمدرستك.'),
    (r'^Mot de passe actuel incorrect\.$', 'كلمة المرور الحالية غير صحيحة.'),
    (r'^Les deux mots de passe ne sont pas identiques\.$', 'كلمتا المرور غير متطابقتين.'),
    (r"^Le nouveau mot de passe doit être différent de l'ancien\.$", 'يجب أن تكون كلمة المرور الجديدة مختلفة عن القديمة.'),
    (r'^Votre mot de passe a été modifié\.$', 'تم تغيير كلمة المرور بنجاح.'),
    (r'^Bienvenue, (.+) !$', 'مرحباً، {0}!'),
    (r"^Vous n'êtes pas autorisé à saisir des notes pour cette matière\.$", 'غير مصرح لك بإدخال نقاط هذه المادة.'),
    (r'^Notes (.+) — (.+) enregistrées\.$', 'تم حفظ نقاط {0} — {1}.'),
    (r'^(\d+) note\(s\) invalide\(s\) ignorée\(s\) \(valeur de 0 à 20\)\.$', 'تم تجاهل {0} نقطة(ات) غير صالحة (القيمة من 0 إلى 20).'),
]
_FLASH_AR = [(re.compile(rx), ar) for rx, ar in _FLASH_AR]


def _current_is_arabic():
    if request.path.startswith('/prof/'):          # espace professeur
        pid = session.get('professeur_id')
        return prof_is_arabic(db.session.get(Professeur, pid) if pid else None)
    eid = session.get('ecole_id')                  # espace école
    return school_is_arabic(db.session.get(Ecole, eid) if eid else None)


def flash(message, category='message'):
    """flash() qui traduit automatiquement en arabe si besoin"""
    if _current_is_arabic():
        for rx, ar_fmt in _FLASH_AR:
            m = rx.match(message)
            if m:
                message = ar_fmt.format(*m.groups())
                break
    _flash(message, category)


def _langue_session():
    return {k: session[k] for k in _LANG_KEYS if k in session}


# ── Décorateurs ──────────────────────────────────────────────
# login_required (école) vient de utils.py

def prof_login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'professeur_id' not in session:
            return redirect(url_for('professeurs.prof_login'))
        # Mot de passe provisoire (donné par l'école) : aucune page de l'espace
        # professeur n'est accessible tant qu'il n'a pas été changé
        prof = db.session.get(Professeur, session['professeur_id'])
        if prof and prof.doit_changer_mdp:
            return redirect(url_for('professeurs.prof_changer_mdp'))
        return f(*args, **kwargs)
    return decorated


# ════════════════════════════════════════════════════════════════
#  SECTION ÉCOLE — Gérer les professeurs
# ════════════════════════════════════════════════════════════════

@professeurs_bp.route('/professeurs', methods=['GET', 'POST'])
@login_required
def gerer_professeurs():
    """Page de gestion des professeurs (accessible à l'école)"""
    ecole    = db.session.get(Ecole, session['ecole_id'])
    classes  = Classe.query.filter_by(ecole_id=ecole.id).all()
    profs    = Professeur.query.filter_by(ecole_id=ecole.id).order_by(Professeur.nom).all()

    if request.method == 'POST':
        action = request.form.get('action')

        # ── Ajouter un professeur ──
        if action == 'add':
            nom      = clean_text(request.form.get('nom'), 100)
            prenom   = clean_text(request.form.get('prenom'), 100)
            email    = clean_text(request.form.get('email'), 254).lower()
            tel      = clean_text(request.form.get('telephone'), 30) or None
            password = request.form.get('password', '').strip()

            erreurs = valider_mot_de_passe(password, email=email) if password else []

            if not nom or not prenom or not email or not password:
                flash("Tous les champs obligatoires doivent être remplis.", "error")
            elif not _EMAIL_RE.match(email):
                flash("Adresse email invalide.", "error")
            elif erreurs:
                flash(erreurs[0], "error")
            elif Professeur.query.filter(db.func.lower(Professeur.email) == email).first():
                flash(f"L'email {email} est déjà utilisé.", "error")
            else:
                prof = Professeur(
                    ecole_id=ecole.id,
                    nom=nom, prenom=prenom,
                    email=email, telephone=tel,
                    mot_de_passe=generate_password_hash(password),
                    doit_changer_mdp=True      # à changer à la première connexion
                )
                db.session.add(prof)
                db.session.commit()
                security_log('prof_cree', prof=prof.id, ecole=ecole.id)
                flash(f"Professeur {prenom} {nom} ajouté avec succès.", "success")

        # ── Supprimer un professeur ──
        elif action == 'delete':
            prof_id = request.form.get('prof_id', type=int)
            prof    = Professeur.query.filter_by(id=prof_id, ecole_id=ecole.id).first_or_404()
            nom_complet = prof.nom_complet
            db.session.delete(prof)
            db.session.commit()
            security_log('prof_supprime', prof=prof_id, ecole=ecole.id)
            flash(f"Professeur {nom_complet} supprimé.", "success")

        # ── Activer / Désactiver ──
        elif action == 'toggle':
            prof_id = request.form.get('prof_id', type=int)
            prof    = Professeur.query.filter_by(id=prof_id, ecole_id=ecole.id).first_or_404()
            prof.actif = not prof.actif
            db.session.commit()
            security_log('prof_statut', prof=prof.id, actif=prof.actif)
            etat = "activé" if prof.actif else "désactivé"
            flash(f"Professeur {prof.nom_complet} {etat}.", "success")

        # ── Réinitialiser le mot de passe ──
        elif action == 'reset_password':
            prof_id      = request.form.get('prof_id', type=int)
            new_password = request.form.get('new_password', '').strip()
            prof         = Professeur.query.filter_by(id=prof_id, ecole_id=ecole.id).first_or_404()
            erreurs = valider_mot_de_passe(new_password, email=prof.email)
            if erreurs:
                flash(erreurs[0], "error")
            else:
                prof.mot_de_passe = generate_password_hash(new_password)
                prof.doit_changer_mdp = True   # de nouveau provisoire
                db.session.commit()
                security_log('prof_mdp_reinitialise', prof=prof.id)
                flash(f"Mot de passe de {prof.nom_complet} réinitialisé.", "success")

        return redirect(url_for('professeurs.gerer_professeurs'))

    return render_template(tpl('gerer_professeurs.html', school_is_arabic(ecole)),
        ecole=ecole, profs=profs, classes=classes)


# ── Affectations (classes & matières) ──────────────────────────

@professeurs_bp.route('/professeurs/<int:prof_id>/affectations', methods=['GET', 'POST'])
@login_required
def gerer_affectations(prof_id):
    ecole = db.session.get(Ecole, session['ecole_id'])
    prof  = Professeur.query.filter_by(id=prof_id, ecole_id=ecole.id).first_or_404()
    classes = Classe.query.filter_by(ecole_id=ecole.id).all()

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'add':
            classe_id  = request.form.get('classe_id', type=int)
            matiere_id = request.form.get('matiere_id', type=int)

            if not classe_id or not matiere_id:
                flash("Sélectionnez une classe et une matière.", "error")

            # La classe doit appartenir à l'école connectée
            elif not Classe.query.filter_by(id=classe_id, ecole_id=ecole.id).first():
                flash("Accès non autorisé.", "error")

            # La matière doit être dans l'emploi du temps de la classe (créneau)
            elif matiere_id not in {m.id for m in matieres_de_classe(classe_id)}:
                flash("Cette matière n'est pas dans l'emploi du temps de cette classe.", "error")

            else:
                existing = ProfesseurAffectation.query.filter_by(
                    professeur_id=prof.id,
                    classe_id=classe_id,
                    matiere_id=matiere_id
                ).first()
                if existing:
                    flash("Cette affectation existe déjà.", "warning")
                else:
                    aff = ProfesseurAffectation(
                        professeur_id=prof.id,
                        classe_id=classe_id,
                        matiere_id=matiere_id
                    )
                    db.session.add(aff)
                    db.session.commit()
                    flash("Affectation ajoutée.", "success")

        elif action == 'remove':
            aff_id = request.form.get('aff_id', type=int)
            aff    = ProfesseurAffectation.query.get_or_404(aff_id)
            # L'affectation doit appartenir à CE professeur (donc à cette école)
            if aff.professeur_id == prof.id:
                db.session.delete(aff)
                db.session.commit()
                flash("Affectation supprimée.", "success")
            else:
                flash("Accès non autorisé.", "error")

        return redirect(url_for('professeurs.gerer_affectations', prof_id=prof.id))

    # Matières par classe pour le sélecteur AJAX
    # (matières distinctes de chaque classe, via ses créneaux)
    matieres_par_classe = {}
    for c in classes:
        matieres_par_classe[c.id] = [
            {'id': m.id, 'nom': m.nom}
            for m in matieres_de_classe(c.id)
        ]

    return render_template(tpl('affectations_prof.html', school_is_arabic(ecole)),
        ecole=ecole, prof=prof, classes=classes,
        affectations=prof.affectations,
        matieres_par_classe=matieres_par_classe)


# ════════════════════════════════════════════════════════════════
#  AUTHENTIFICATION PROFESSEUR
# ════════════════════════════════════════════════════════════════
def _tp(fr, ar):
    """Message dans la langue de la page de connexion professeur."""
    return ar if session.get('prof_lang') == 'ar' else fr


@professeurs_bp.route('/prof/connexion', methods=['GET', 'POST'])
def prof_login():
    """Page de connexion pour les professeurs"""
    if request.args.get('lang') in ('ar', 'fr'):
        session['prof_lang'] = request.args.get('lang')
    if 'professeur_id' in session:
        return redirect(url_for('professeurs.prof_dashboard'))

    if request.method == 'POST':
        email    = clean_text(request.form.get('email'), 254).lower()
        password = request.form.get('password', '')

        # ── IP bloquée ? (refusé même avec le bon mot de passe) ──
        minutes = minutes_restantes()
        if minutes:
            security_log('prof_connexion_bloquee')
            flash(_tp(f"Trop de tentatives échouées. Réessayez dans {minutes} minute(s).",
                      f"محاولات فاشلة كثيرة. أعد المحاولة بعد {minutes} دقيقة."), "error")
            return redirect(url_for('professeurs.prof_login'))

        prof = Professeur.query.filter(db.func.lower(Professeur.email) == email).first()

        # Vérification en temps constant, même si le compte n'existe pas
        mot_de_passe_ok = check_password_safe(prof.mot_de_passe if prof else None, password)

        if not prof or not mot_de_passe_ok:
            # ── Échec : on compte la tentative pour cette IP ──
            restantes = enregistrer_echec()
            security_log('prof_connexion_echec', email=email[:80])
            if restantes == 0:
                flash(_tp(f"{MAX_ECHECS} tentatives échouées : connexion bloquée pendant 1 heure.",
                          f"{MAX_ECHECS} محاولات فاشلة: تم إيقاف الدخول لمدة ساعة واحدة."), "error")
            else:
                flash(_tp(f"Email ou mot de passe incorrect. Il vous reste {restantes} tentative(s).",
                          f"البريد أو كلمة المرور غير صحيحة. تبقّى لك {restantes} محاولة."), "error")
            return redirect(url_for('professeurs.prof_login'))

        # Compte désactivé OU école suspendue
        if not prof.actif or getattr(prof.ecole, 'statut', 'actif') != 'actif':
            security_log('prof_connexion_refusee', prof=prof.id)
            flash("Votre compte est désactivé. Contactez votre école.", "error")
            return redirect(url_for('professeurs.prof_login'))

        # Nouvelle session propre (anti fixation de session), langue conservée
        start_session(**_langue_session(), professeur_id=prof.id,
                      professeur_nom=prof.nom_complet, user_type='professeur')
        security_log('prof_connexion_ok', prof=prof.id)
        if prof.doit_changer_mdp:
            return redirect(url_for('professeurs.prof_changer_mdp'))
        flash(f"Bienvenue, {prof.prenom} !", "success")
        return redirect(url_for('professeurs.prof_dashboard'))

    return render_template(tpl('prof_login.html', session.get('prof_lang') == 'ar'))


@professeurs_bp.route('/prof/changer-mot-de-passe', methods=['GET', 'POST'])
def prof_changer_mdp():
    """
    Changement du mot de passe, dans deux cas :
      - OBLIGATOIRE : mot de passe provisoire (première connexion, ou après une
        réinitialisation par l'école) ;
      - VOLONTAIRE, depuis le tableau de bord : le mot de passe actuel est demandé.
    Pas de @prof_login_required ici : il redirige vers cette page dans le 1er cas.
    """
    pid  = session.get('professeur_id')
    prof = db.session.get(Professeur, pid) if pid else None
    if not prof:
        session.pop('professeur_id', None)
        return redirect(url_for('professeurs.prof_login'))
    obligatoire = prof.doit_changer_mdp

    if request.method == 'POST':
        nouveau      = request.form.get('nouveau', '')
        confirmation = request.form.get('confirmation', '')
        erreurs      = valider_mot_de_passe(nouveau, email=prof.email)

        if not obligatoire and not check_password_safe(prof.mot_de_passe,
                                                       request.form.get('actuel', '')):
            security_log('prof_mdp_actuel_faux', prof=prof.id)
            flash("Mot de passe actuel incorrect.", "error")
        elif erreurs:
            flash(erreurs[0], "error")
        elif nouveau != confirmation:
            flash("Les deux mots de passe ne sont pas identiques.", "error")
        elif check_password_safe(prof.mot_de_passe, nouveau):
            flash("Le nouveau mot de passe doit être différent de l'ancien.", "error")
        else:
            prof.mot_de_passe     = generate_password_hash(nouveau)
            prof.doit_changer_mdp = False
            db.session.commit()
            security_log('prof_mdp_change', prof=prof.id)
            flash("Votre mot de passe a été modifié.", "success")
            return redirect(url_for('professeurs.prof_dashboard'))
        return redirect(url_for('professeurs.prof_changer_mdp'))

    return render_template(tpl('prof_changer_mdp.html', prof_is_arabic(prof)),
                           prof=prof, obligatoire=obligatoire)


@professeurs_bp.route('/prof/deconnexion')
def prof_logout():
    keep = _langue_session()
    session.clear()
    session.update(keep)
    return redirect(url_for('professeurs.prof_login'))


# ════════════════════════════════════════════════════════════════
#  ESPACE PROFESSEUR — Dashboard + Saisie notes
# ════════════════════════════════════════════════════════════════

@professeurs_bp.route('/prof/tableau-de-bord')
@prof_login_required
def prof_dashboard():
    """Dashboard du professeur — ses classes & matières affectées"""
    prof  = Professeur.query.get_or_404(session['professeur_id'])
    ecole = prof.ecole

    # Grouper les affectations par classe
    classes_matieres = {}
    for aff in prof.affectations:
        if aff.classe_id not in classes_matieres:
            classes_matieres[aff.classe_id] = {
                'classe':   aff.classe,
                'matieres': []
            }
        classes_matieres[aff.classe_id]['matieres'].append(aff.matiere)

    return render_template(tpl('prof_dashboard.html', prof_is_arabic(prof)),
        prof=prof, ecole=ecole,
        classes_matieres=classes_matieres.values())


@professeurs_bp.route('/prof/notes/<int:classe_id>/<int:matiere_id>', methods=['GET', 'POST'])
@prof_login_required
def prof_saisir_notes(classe_id, matiere_id):
    """Saisie des notes par le professeur pour sa matière"""
    prof = Professeur.query.get_or_404(session['professeur_id'])

    # Vérifier que le prof est bien affecté à cette classe/matière
    aff = ProfesseurAffectation.query.filter_by(
        professeur_id=prof.id,
        classe_id=classe_id,
        matiere_id=matiere_id
    ).first()
    if not aff:
        security_log('prof_acces_refuse', prof=prof.id, classe=classe_id, matiere=matiere_id)
        flash("Vous n'êtes pas autorisé à saisir des notes pour cette matière.", "error")
        return redirect(url_for('professeurs.prof_dashboard'))

    classe  = aff.classe
    matiere = aff.matiere
    eleves  = Eleve.query.filter_by(classe_id=classe_id, archive=False).order_by(Eleve.nom, Eleve.prenom).all()

    trimestre = request.args.get('trimestre', 'T1')
    if trimestre not in TRIMESTRES:
        trimestre = 'T1'

    if request.method == 'POST':
        trimestre = request.form.get('trimestre', 'T1')
        if trimestre not in TRIMESTRES:          # jamais de valeur libre en base
            trimestre = 'T1'

        invalides = 0
        for eleve in eleves:
            val_str = request.form.get(f'note_{eleve.id}', '').strip()
            if val_str == '':
                continue

            # Valeur numérique finie, entre 0 et 20 (NaN / inf / hors limites refusés)
            valide, val = validate_note(val_str.replace(',', '.'))
            if not valide:
                invalides += 1
                continue
            val = round(val, 2)

            note = Note.query.filter_by(
                eleve_id=eleve.id,
                matiere_id=matiere.id,
                trimestre=trimestre
            ).first()

            if note:
                note.note = val
            else:
                note = Note(
                    eleve_id=eleve.id,
                    matiere_id=matiere.id,
                    trimestre=trimestre,
                    note=val,
                    professeur_id=prof.id
                )
                db.session.add(note)

        db.session.commit()
        flash(f"Notes {trimestre} — {matiere.nom} enregistrées.", "success")
        if invalides:
            flash(f"{invalides} note(s) invalide(s) ignorée(s) (valeur de 0 à 20).", "warning")
        return redirect(url_for('professeurs.prof_saisir_notes',
                                classe_id=classe_id, matiere_id=matiere_id,
                                trimestre=trimestre))

    # Charger les notes existantes (uniquement les élèves de cette classe)
    notes_existantes = {
        n.eleve_id: n.note
        for n in Note.query.filter_by(
            matiere_id=matiere.id,
            trimestre=trimestre
        ).filter(Note.eleve_id.in_([e.id for e in eleves])).all()
    }

    return render_template(tpl('prof_saisir_notes.html', prof_is_arabic(prof)),
        prof=prof, classe=classe, matiere=matiere,
        eleves=eleves, trimestre=trimestre,
        notes_existantes=notes_existantes)


# ── API AJAX — matières par classe ─────────────────────────────
@professeurs_bp.route('/api/matieres/<int:classe_id>')
@login_required
def api_matieres_classe(classe_id):
    # La classe doit appartenir à l'école connectée
    classe = Classe.query.filter_by(id=classe_id,
                                    ecole_id=session['ecole_id']).first_or_404()
    return jsonify([{'id': m.id, 'nom': m.nom}
                    for m in matieres_de_classe(classe.id)])