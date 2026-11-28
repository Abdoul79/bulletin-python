"""
routes/professeurs.py
Blueprint gestion des professeurs + authentification professeur
"""
from flask import (Blueprint, render_template, request, redirect,
                   url_for, flash as _flash, session, jsonify)
from models import db, Ecole, Classe, Matiere, Professeur, ProfesseurAffectation, Note, Eleve
from utils import matieres_de_classe
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
import os

professeurs_bp = Blueprint('professeurs', __name__)

# ═════════════ LANGUE (FR / AR) ═════════════
import re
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
    (r'^Le mot de passe doit contenir au moins 6 caractères\.$', 'يجب أن تحتوي كلمة المرور على 6 أحرف على الأقل.'),
    (r"^L'email (.+) est déjà utilisé\.$", 'البريد الإلكتروني {0} مستخدم مسبقاً.'),
    (r'^Professeur (.+) ajouté avec succès\.$', 'تمت إضافة الأستاذ {0} بنجاح.'),
    (r'^Professeur (.+) supprimé\.$', 'تم حذف الأستاذ {0}.'),
    (r'^Professeur (.+) activé\.$', 'تم تفعيل الأستاذ {0}.'),
    (r'^Professeur (.+) désactivé\.$', 'تم تعطيل الأستاذ {0}.'),
    (r'^Le nouveau mot de passe doit contenir au moins 6 caractères\.$', 'يجب أن تحتوي كلمة المرور الجديدة على 6 أحرف على الأقل.'),
    (r'^Mot de passe de (.+) réinitialisé\.$', 'تمت إعادة تعيين كلمة مرور {0}.'),
    (r'^Sélectionnez une classe et une matière\.$', 'اختر قسماً ومادة.'),
    (r"^Cette matière n'est pas dans l'emploi du temps de cette classe\.$", 'هذه المادة غير موجودة في جدول هذا القسم.'),
    (r'^Accès non autorisé\.$', 'إجراء غير مصرح به.'),
    (r'^Cette affectation existe déjà\.$', 'هذا التعيين موجود مسبقاً.'),
    (r'^Affectation ajoutée\.$', 'تمت إضافة التعيين.'),
    (r'^Affectation supprimée\.$', 'تم حذف التعيين.'),
    (r'^Email ou mot de passe incorrect\.$', 'البريد الإلكتروني أو كلمة المرور غير صحيحة.'),
    (r'^Votre compte est désactivé\. Contactez votre école\.$', 'حسابك معطل. اتصل بمدرستك.'),
    (r'^Bienvenue, (.+) !$', 'مرحباً، {0}!'),
    (r"^Vous n'êtes pas autorisé à saisir des notes pour cette matière\.$", 'غير مصرح لك بإدخال نقاط هذه المادة.'),
    (r'^Notes (.+) — (.+) enregistrées\.$', 'تم حفظ نقاط {0} — {1}.'),
]
_FLASH_AR = [(re.compile(rx), ar) for rx, ar in _FLASH_AR]


def _current_is_arabic():
    if request.path.startswith('/prof/'):          # espace professeur
        pid = session.get('professeur_id')
        return prof_is_arabic(Professeur.query.get(pid) if pid else None)
    eid = session.get('ecole_id')                  # espace école
    return school_is_arabic(Ecole.query.get(eid) if eid else None)


def flash(message, category='message'):
    """flash() qui traduit automatiquement en arabe si besoin"""
    if _current_is_arabic():
        for rx, ar_fmt in _FLASH_AR:
            m = rx.match(message)
            if m:
                message = ar_fmt.format(*m.groups())
                break
    _flash(message, category)



# ── Décorateurs ──────────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'ecole_id' not in session:
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated


def prof_login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'professeur_id' not in session:
            return redirect(url_for('professeurs.prof_login'))
        return f(*args, **kwargs)
    return decorated


# ════════════════════════════════════════════════════════════════
#  SECTION ÉCOLE — Gérer les professeurs
# ════════════════════════════════════════════════════════════════

@professeurs_bp.route('/professeurs', methods=['GET', 'POST'])
@login_required
def gerer_professeurs():
    """Page de gestion des professeurs (accessible à l'école)"""
    ecole    = Ecole.query.get(session['ecole_id'])
    classes  = Classe.query.filter_by(ecole_id=ecole.id).all()
    profs    = Professeur.query.filter_by(ecole_id=ecole.id).order_by(Professeur.nom).all()

    if request.method == 'POST':
        action = request.form.get('action')

        # ── Ajouter un professeur ──
        if action == 'add':
            nom      = request.form.get('nom', '').strip()
            prenom   = request.form.get('prenom', '').strip()
            email    = request.form.get('email', '').strip().lower()
            tel      = request.form.get('telephone', '').strip() or None
            password = request.form.get('password', '').strip()

            if not nom or not prenom or not email or not password:
                flash("Tous les champs obligatoires doivent être remplis.", "error")
            elif len(password) < 6:
                flash("Le mot de passe doit contenir au moins 6 caractères.", "error")
            elif Professeur.query.filter_by(email=email).first():
                flash(f"L'email {email} est déjà utilisé.", "error")
            else:
                prof = Professeur(
                    ecole_id=ecole.id,
                    nom=nom, prenom=prenom,
                    email=email, telephone=tel,
                    mot_de_passe=generate_password_hash(password)
                )
                db.session.add(prof)
                db.session.commit()
                flash(f"Professeur {prenom} {nom} ajouté avec succès.", "success")

        # ── Supprimer un professeur ──
        elif action == 'delete':
            prof_id = request.form.get('prof_id')
            prof    = Professeur.query.filter_by(id=prof_id, ecole_id=ecole.id).first_or_404()
            db.session.delete(prof)
            db.session.commit()
            flash(f"Professeur {prof.nom_complet} supprimé.", "success")

        # ── Activer / Désactiver ──
        elif action == 'toggle':
            prof_id = request.form.get('prof_id')
            prof    = Professeur.query.filter_by(id=prof_id, ecole_id=ecole.id).first_or_404()
            prof.actif = not prof.actif
            db.session.commit()
            etat = "activé" if prof.actif else "désactivé"
            flash(f"Professeur {prof.nom_complet} {etat}.", "success")

        # ── Réinitialiser le mot de passe ──
        elif action == 'reset_password':
            prof_id      = request.form.get('prof_id')
            new_password = request.form.get('new_password', '').strip()
            prof         = Professeur.query.filter_by(id=prof_id, ecole_id=ecole.id).first_or_404()
            if len(new_password) < 6:
                flash("Le nouveau mot de passe doit contenir au moins 6 caractères.", "error")
            else:
                prof.mot_de_passe = generate_password_hash(new_password)
                db.session.commit()
                flash(f"Mot de passe de {prof.nom_complet} réinitialisé.", "success")

        return redirect(url_for('professeurs.gerer_professeurs'))

    return render_template(tpl('gerer_professeurs.html', school_is_arabic(ecole)),
        ecole=ecole, profs=profs, classes=classes)


# ── Affectations (classes & matières) ──────────────────────────

@professeurs_bp.route('/professeurs/<int:prof_id>/affectations', methods=['GET', 'POST'])
@login_required
def gerer_affectations(prof_id):
    ecole = Ecole.query.get(session['ecole_id'])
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
            if aff.professeur_id == prof.id:
                db.session.delete(aff)
                db.session.commit()
                flash("Affectation supprimée.", "success")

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

@professeurs_bp.route('/prof/connexion', methods=['GET', 'POST'])
def prof_login():
    """Page de connexion pour les professeurs"""
    if request.args.get('lang') in ('ar', 'fr'):
        session['prof_lang'] = request.args.get('lang')
    if 'professeur_id' in session:
        return redirect(url_for('professeurs.prof_dashboard'))

    if request.method == 'POST':
        email    = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        prof = Professeur.query.filter_by(email=email).first()

        if not prof or not check_password_hash(prof.mot_de_passe, password):
            flash("Email ou mot de passe incorrect.", "error")
            return redirect(url_for('professeurs.prof_login'))

        if not prof.actif:
            flash("Votre compte est désactivé. Contactez votre école.", "error")
            return redirect(url_for('professeurs.prof_login'))

        session['professeur_id'] = prof.id
        session['professeur_nom'] = prof.nom_complet
        session['user_type']     = 'professeur'
        flash(f"Bienvenue, {prof.prenom} !", "success")
        return redirect(url_for('professeurs.prof_dashboard'))

    return render_template(tpl('prof_login.html', session.get('prof_lang') == 'ar'))


@professeurs_bp.route('/prof/deconnexion')
def prof_logout():
    session.pop('professeur_id', None)
    session.pop('professeur_nom', None)
    if session.get('user_type') == 'professeur':
        session.pop('user_type', None)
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
        flash("Vous n'êtes pas autorisé à saisir des notes pour cette matière.", "error")
        return redirect(url_for('professeurs.prof_dashboard'))

    classe  = aff.classe
    matiere = aff.matiere
    eleves  = Eleve.query.filter_by(classe_id=classe_id, archive=False).order_by(Eleve.nom, Eleve.prenom).all()
    trimestre = request.args.get('trimestre', 'T1')

    if request.method == 'POST':
        trimestre = request.form.get('trimestre', 'T1')
        for eleve in eleves:
            val_str = request.form.get(f'note_{eleve.id}', '').strip()
            if val_str == '':
                continue
            try:
                val = float(val_str.replace(',', '.'))
                val = max(0.0, min(20.0, val))
            except ValueError:
                continue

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
