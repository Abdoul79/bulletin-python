"""
routes/matiere.py
─────────────────────────────────────────────────────────────
1) CATALOGUE : toutes les matières de l'établissement (une seule fois chacune)
   → c'est à cette matière que les notes sont rattachées.
2) EMPLOI DU TEMPS : pour une classe, on choisit des matières du catalogue
   et on crée des CRÉNEAUX (jour / heure / durée / professeur).
   → une matière peut avoir plusieurs créneaux sans jamais dupliquer les notes.
FR + AR
"""
from flask import (Blueprint, render_template, request, redirect,
                   url_for, session, flash, current_app)
from models import (db, Classe, Matiere, Creneau, Note, Ecole,
                    Professeur, ProfesseurAffectation, Eleve)
from utils import login_required, creneau_visible, RETIRE
from coefficients import (coefficients_actifs, coefficients_de_classe,
                          parse_coefficient)
from datetime import datetime, timedelta, date
import re

matiere_bp = Blueprint('matiere', __name__, url_prefix='/ecole')

ARABIC_TYPES = ('arabe', 'franco_arabe', 'franco-arabe')

MSG = {
    'fr': {
        'non_autorise':    "Accès non autorisé.",
        'nom_requis':      "Le nom de la matière est obligatoire.",
        'matiere_requise': "Veuillez choisir une matière.",
        'horaire_requis':  "La matière, le jour et l'heure sont obligatoires.",
        'heure_invalide':  "Format d'heure invalide. Utilisez HH:MM.",
        'coef_invalide':   "Le coefficient doit être un nombre entre 0,5 et 20.",
        'conflit':         "Conflit d'horaire : la matière « {autre} » occupe déjà ce créneau le {jour} à {heure}.",
        'conflit_prof':    "Conflit de professeur : {prof} enseigne déjà « {matiere} » en classe « {classe} » le {jour} de {debut} à {fin}. Un professeur ne peut pas être dans deux classes en même temps.",
        'deja_affectee':   "La matière « {nom} » est déjà dans cette classe (sans horaire).",
        'existe':          "La matière « {nom} » existe déjà.",
        'ajoutee':         "Matière « {nom} » ajoutée.",
        'modifiee':        "Matière « {nom} » mise à jour.",
        'supprimee':       "Matière « {nom} » supprimée avec {n} note(s).",
        'archives_gardees': "Les notes de {n} élève(s) archivé(s) dans « {nom} » sont conservées dans l'archive.",
        'creneau_ajoute':  "Créneau « {nom} » ajouté à l'emploi du temps.",
        'creneau_modifie': "Créneau « {nom} » mis à jour.",
        'creneau_supprime': "Créneau « {nom} » retiré de l'emploi du temps (les notes sont conservées).",
        'erreur':          "Une erreur est survenue : {e}",
    },
    'ar': {
        'non_autorise':    "إجراء غير مصرح به.",
        'nom_requis':      "اسم المادة إلزامي.",
        'matiere_requise': "المرجو اختيار مادة.",
        'horaire_requis':  "المادة واليوم والساعة إلزامية.",
        'heure_invalide':  "صيغة الساعة غير صحيحة. استخدم HH:MM",
        'coef_invalide':   "يجب أن يكون المعامل عددا بين 0.5 و 20.",
        'conflit':         "تعارض في الجدول: المادة '{autre}' تشغل هذا الوقت يوم {jour} الساعة {heure}.",
        'conflit_prof':    "تعارض في توقيت الأستاذ: الأستاذ {prof} يدرّس مادة '{matiere}' في القسم '{classe}' يوم {jour} من {debut} إلى {fin}. لا يمكن للأستاذ أن يكون في قسمين في الوقت نفسه.",
        'deja_affectee':   "المادة '{nom}' مضافة مسبقاً لهذا القسم (بدون توقيت).",
        'existe':          "المادة '{nom}' موجودة مسبقاً.",
        'ajoutee':         "تمت إضافة المادة '{nom}' بنجاح.",
        'modifiee':        "تم تعديل المادة '{nom}'.",
        'supprimee':       "تم حذف المادة '{nom}' مع {n} نقطة(ات).",
        'archives_gardees': "نقط {n} تلميذ(ة) مؤرشف(ين) في المادة '{nom}' محفوظة في الأرشيف.",
        'creneau_ajoute':  "تمت إضافة حصة '{nom}' إلى الجدول.",
        'creneau_modifie': "تم تعديل حصة '{nom}'.",
        'creneau_supprime': "تم حذف حصة '{nom}' من الجدول (النقط محفوظة).",
        'erreur':          "حدث خطأ أثناء المعالجة.",
    },
}


# ─────────────────────────────────────────────
#  UTILITAIRES
# ─────────────────────────────────────────────

def check_horaire_conflict(classe_id, jour, heure_obj, duree, exclude_id=None):
    """
    Cherche un créneau de la même classe qui occupe déjà cette plage.
    Retourne TOUJOURS un tuple : (True, creneau_en_conflit) ou (False, None).
    """
    if not jour or not heure_obj:
        return False, None

    query = Creneau.query.filter_by(classe_id=classe_id, jour=jour)
    if exclude_id:
        query = query.filter(Creneau.id != int(exclude_id))

    base      = date.today()
    new_start = datetime.combine(base, heure_obj)
    new_end   = new_start + timedelta(hours=duree)

    for c in query.all():
        if c.heure is None:
            continue
        ex_start = datetime.combine(base, c.heure)
        ex_end   = ex_start + timedelta(hours=c.duree or 1)
        if new_start < ex_end and new_end > ex_start:     # plages qui se croisent
            return True, c
    return False, None


def _nom_normalise(texte):
    """'  Jean   DUPONT ' -> 'jean dupont' (comparaison insensible à la casse et aux espaces)"""
    return re.sub(r'\s+', ' ', (texte or '').strip()).casefold()


def check_prof_conflict(ecole_id, professeur, jour, heure_obj, duree, exclude_id=None):
    """
    Cherche, dans TOUTES les classes de l'école, un créneau où le même professeur
    enseigne déjà sur cette plage horaire.
    Retourne TOUJOURS un tuple : (True, creneau, classe) ou (False, None, None).
    Sans professeur, sans jour ou sans heure : pas de contrôle possible.
    """
    nom = _nom_normalise(professeur)
    if not nom or not jour or not heure_obj:
        return False, None, None

    query = (db.session.query(Creneau, Classe)
             .join(Classe, Classe.id == Creneau.classe_id)
             .filter(Classe.ecole_id == ecole_id,
                     Creneau.jour == jour,
                     Creneau.heure.isnot(None),
                     Creneau.professeur.isnot(None)))
    if exclude_id:
        query = query.filter(Creneau.id != int(exclude_id))

    base      = date.today()
    new_start = datetime.combine(base, heure_obj)
    new_end   = new_start + timedelta(hours=duree)

    for c, classe in query.all():
        if _nom_normalise(c.professeur) != nom:
            continue
        ex_start = datetime.combine(base, c.heure)
        ex_end   = ex_start + timedelta(hours=c.duree or 1)
        if new_start < ex_end and new_end > ex_start:     # plages qui se croisent
            return True, c, classe
    return False, None, None


def parse_heure(heure_str):
    """'HH:MM' (ou 'HH:MM:SS') → (time, None) ; vide → (None, None) ; invalide → (None, message)"""
    if not heure_str:
        return None, None
    for fmt in ('%H:%M', '%H:%M:%S'):
        try:
            return datetime.strptime(heure_str.strip(), fmt).time(), None
        except ValueError:
            pass
    return None, "Format d'heure invalide. Utilisez HH:MM"


def parse_duree(duree_str):
    """Durée en heures : accepte 1, 1.5, 2, 2.5, 3… (borne 0.5 → 8)"""
    try:
        d = float(str(duree_str).replace(',', '.'))
    except (ValueError, TypeError):
        return 1.0
    d = min(max(d, 0.5), 8)
    return d


def _ecole_arabe(ecole):
    lang = session.get('lang') or session.get('langue') or session.get('language') or ''
    return lang in ('ar', 'arabic', 'arabe') or bool(ecole and ecole.type_ecole in ARABIC_TYPES)


def _compter_notes(matieres):
    """nb_notes de chaque matière en UNE requête (élèves archivés non comptés)"""
    ids = [m.id for m in matieres]
    counts = {}
    if ids:
        rows = db.session.query(Note.matiere_id, db.func.count(Note.id)) \
                         .join(Eleve, Eleve.id == Note.eleve_id) \
                         .filter(Note.matiere_id.in_(ids), Eleve.archive == False) \
                         .group_by(Note.matiere_id).all()
        counts = dict(rows)
    for m in matieres:
        m.nb_notes = counts.get(m.id, 0)


# ─────────────────────────────────────────────
#  1) EMPLOI DU TEMPS D'UNE CLASSE (créneaux)
# ─────────────────────────────────────────────

def _appliquer_coefficient(classe_id, matiere_id, coefficient):
    """Même coefficient sur TOUS les créneaux de cette matière dans la classe."""
    db.session.flush()
    Creneau.query.filter_by(classe_id=classe_id, matiere_id=matiere_id) \
                 .update({'coefficient': coefficient}, synchronize_session=False)


def _post_creneaux(classe_id, lang):
    m        = MSG[lang]
    ecole_id = session.get('ecole_id')
    endpoint = 'matiere.add_matiere_ar' if lang == 'ar' else 'matiere.add_matiere'
    retour   = lambda: redirect(url_for(endpoint, classe_id=classe_id))
    action   = request.form.get('action')

    try:
        # ── AJOUTER / MODIFIER UN CRÉNEAU ────────────────────
        if action in ('add', 'edit'):
            creneau = None
            if action == 'edit':
                cid     = request.form.get('creneau_id', type=int)
                creneau = db.session.get(Creneau, cid) if cid else None
                if not creneau or creneau.classe_id != classe_id:
                    flash(m['non_autorise'], 'error')
                    return retour()

            # Matière choisie dans le catalogue de l'école
            mid     = request.form.get('matiere_id', type=int)
            matiere = db.session.get(Matiere, mid) if mid else None
            if not matiere:
                flash(m['matiere_requise'], 'error')
                return retour()
            if matiere.ecole_id != ecole_id:
                flash(m['non_autorise'], 'error')
                return retour()

            professeur = request.form.get('professeur', '').strip() or None
            jour       = request.form.get('jour', '').strip() or None
            heure_str  = request.form.get('heure', '').strip()
            duree      = parse_duree(request.form.get('duree', '1'))

            # Version française : jour et heure obligatoires
            if lang == 'fr' and (not jour or not heure_str):
                flash(m['horaire_requis'], 'error')
                return retour()

            heure_obj, err = parse_heure(heure_str)
            if err:
                flash(m['heure_invalide'], 'error')
                return retour()

            # Coefficient : lu seulement si l'option est active et le champ présent,
            # sinon on garde celui que la matière a déjà dans cette classe
            coefficient = coefficients_de_classe(classe_id).get(matiere.id, 1)
            if coefficients_actifs(ecole_id) and 'coefficient' in request.form:
                coefficient = parse_coefficient(request.form['coefficient'])
                if coefficient is None:
                    flash(m['coef_invalide'], 'error')
                    return retour()

            # Version arabe : horaire facultatif → éviter 2 lignes "sans horaire" identiques
            if not jour and not heure_obj:
                q = Creneau.query.filter_by(classe_id=classe_id, matiere_id=matiere.id,
                                            jour=None, heure=None)
                if creneau:
                    q = q.filter(Creneau.id != creneau.id)
                if q.first():
                    flash(m['deja_affectee'].format(nom=matiere.nom), 'warning')
                    return retour()

            conflit, autre = check_horaire_conflict(
                classe_id, jour, heure_obj, duree,
                exclude_id=creneau.id if creneau else None
            )
            if conflit:
                flash(m['conflit'].format(
                    autre=autre.matiere.nom, jour=jour,
                    heure=autre.heure.strftime('%H:%M') if autre.heure else ''
                ), 'conflit')
                return retour()

            # Un professeur ne peut pas être dans deux classes à la même heure
            conflit_p, creneau_p, classe_p = check_prof_conflict(
                ecole_id, professeur, jour, heure_obj, duree,
                exclude_id=creneau.id if creneau else None
            )
            if conflit_p:
                debut = creneau_p.heure
                fin   = (datetime.combine(date.today(), debut)
                         + timedelta(hours=creneau_p.duree or 1)).time()
                flash(m['conflit_prof'].format(
                    prof=professeur, matiere=creneau_p.matiere.nom, classe=classe_p.nom,
                    jour=jour, debut=debut.strftime('%H:%M'), fin=fin.strftime('%H:%M')
                ), 'conflit')
                return retour()

            if action == 'add':
                db.session.add(Creneau(
                    classe_id=classe_id, matiere_id=matiere.id,
                    professeur=professeur, jour=jour,
                    heure=heure_obj, duree=duree, coefficient=coefficient
                ))
                _appliquer_coefficient(classe_id, matiere.id, coefficient)
                db.session.commit()
                flash(m['creneau_ajoute'].format(nom=matiere.nom), 'success')
            else:
                creneau.matiere_id = matiere.id
                creneau.professeur = professeur
                creneau.jour       = jour
                creneau.heure      = heure_obj
                creneau.duree      = duree
                _appliquer_coefficient(classe_id, matiere.id, coefficient)
                db.session.commit()
                flash(m['creneau_modifie'].format(nom=matiere.nom), 'success')

        # ── SUPPRIMER UN CRÉNEAU (jamais les notes) ──────────
        elif action == 'delete':
            cid     = request.form.get('creneau_id', type=int)
            creneau = db.session.get(Creneau, cid) if cid else None
            if not creneau or creneau.classe_id != classe_id:
                flash(m['non_autorise'], 'error')
                return retour()

            nom = creneau.matiere.nom
            db.session.delete(creneau)
            db.session.commit()
            flash(m['creneau_supprime'].format(nom=nom), 'success')

    except Exception as e:
        db.session.rollback()
        current_app.logger.exception("Erreur gestion de l'emploi du temps")
        flash(m['erreur'].format(e=e), 'error')

    return retour()


def _gerer_creneaux(classe_id, lang):
    ar       = lang == 'ar'
    classe   = Classe.query.get_or_404(classe_id)
    ecole_id = session.get('ecole_id')

    if classe.ecole_id != ecole_id:
        flash(MSG[lang]['non_autorise'], 'error')
        return redirect(url_for('main.dashboard_ar' if ar else 'main.dashboard'))

    if request.method == 'POST':
        return _post_creneaux(classe_id, lang)

    creneaux = (Creneau.query.filter_by(classe_id=classe_id).filter(creneau_visible())
                .order_by(Creneau.jour, Creneau.heure).all())

    # Matières du catalogue proposées dans la liste déroulante
    catalogue = (Matiere.query.filter_by(ecole_id=ecole_id)
                 .order_by(Matiere.nom).all())

    # Professeurs enregistrés (actifs)
    professeurs = (Professeur.query.filter_by(ecole_id=ecole_id, actif=True)
                   .order_by(Professeur.nom, Professeur.prenom).all())

    return render_template(
        'add_matiere_ar.html' if ar else 'add_matiere.html',
        classe=classe,
        creneaux=creneaux,
        catalogue=catalogue,
        professeurs=professeurs,
        coefficients_actifs=coefficients_actifs(ecole_id),
        coefs_matieres=coefficients_de_classe(classe_id),
    )


@matiere_bp.route('/add_matiere/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def add_matiere(classe_id):
    return _gerer_creneaux(classe_id, 'fr')


@matiere_bp.route('/add_matiere_ar/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def add_matiere_ar(classe_id):
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not _ecole_arabe(ecole):
        flash("Accès non autorisé à cette page.", "error")
        return redirect(url_for('main.dashboard'))
    return _gerer_creneaux(classe_id, 'ar')





@matiere_bp.route('/ecole/matieres/coefficients/toggle', methods=['POST'])
@login_required
def toggle_coefficients():
    """Active ou désactive les coefficients par matière pour l'école (off par défaut)."""
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole:
        flash("École introuvable.", "error")
        return redirect(url_for('auth.login'))

    ecole.coefficients_actifs = not ecole.coefficients_actifs
    db.session.commit()
    if request.form.get('lang') == 'ar':
        flash("تم تفعيل المعاملات." if ecole.coefficients_actifs else "تم إيقاف المعاملات.", "success")
    else:
        flash("Coefficients " + ("activés" if ecole.coefficients_actifs else "désactivés") + ".", "success")
    return redirect(request.referrer or url_for('main.dashboard'))
# ─────────────────────────────────────────────
#  2) CATALOGUE DES MATIÈRES DE L'ÉTABLISSEMENT
# ─────────────────────────────────────────────

def _supprimer_matiere(mat):
    """
    Supprime une matière et les notes des élèves ACTIFS (pas de commit ici).
    Si des élèves archivés y ont des notes, la matière est seulement retirée du
    catalogue et des classes : l'archive et ses bulletins ne changent pas.
    Retourne (notes supprimées, élèves archivés dont les notes sont gardées).
    """
    archives = (db.session.query(Note.eleve_id, Eleve.classe_id)
                .join(Eleve, Eleve.id == Note.eleve_id)
                .filter(Note.matiere_id == mat.id, Eleve.archive == True)  # noqa: E712
                .distinct().all())
    actifs = db.session.query(Eleve.id).filter(Eleve.archive == False)     # noqa: E712

    # Ordre obligatoire : affectations → notes → créneaux → matière
    # (si ProfesseurAffectation est lié à creneau_id, adapter cette ligne)
    ProfesseurAffectation.query.filter_by(matiere_id=mat.id) \
                               .delete(synchronize_session=False)
    nb_notes = Note.query.filter(Note.matiere_id == mat.id, Note.eleve_id.in_(actifs)) \
                         .delete(synchronize_session=False)

    # Coefficient à garder pour les bulletins archivés de chaque classe
    classes = {classe_id for _, classe_id in archives}
    coefs = dict(db.session.query(Creneau.classe_id, db.func.max(Creneau.coefficient))
                 .filter(Creneau.matiere_id == mat.id)
                 .group_by(Creneau.classe_id).all())
    Creneau.query.filter_by(matiere_id=mat.id).delete(synchronize_session=False)

    if archives:
        for classe_id in classes & coefs.keys():
            db.session.add(Creneau(classe_id=classe_id, matiere_id=mat.id, jour=RETIRE,
                                   coefficient=coefs[classe_id] or 1))
        mat.ecole_id = None
    else:
        db.session.expire(mat)
        db.session.delete(mat)
    return nb_notes, len(archives)


def _gerer_catalogue(lang):
    m        = MSG[lang]
    ar       = lang == 'ar'
    ecole_id = session['ecole_id']
    endpoint = 'matiere.catalogue_matieres_ar' if ar else 'matiere.catalogue_matieres'
    retour   = lambda: redirect(url_for(endpoint))

    if request.method == 'POST':
        action = request.form.get('action')
        try:
            # ── AJOUTER / MODIFIER ───────────────────────────
            if action in ('add', 'edit'):
                nom = request.form.get('nom', '').strip()
                if not nom:
                    flash(m['nom_requis'], 'error')
                    return retour()

                mid = request.form.get('matiere_id', 0, type=int)
                doublon = Matiere.query.filter(
                    Matiere.ecole_id == ecole_id,
                    db.func.lower(Matiere.nom) == nom.lower(),
                    Matiere.id != mid
                ).first()

                if doublon:
                    flash(m['existe'].format(nom=nom), 'warning')
                    return retour()

                if action == 'add':
                    db.session.add(Matiere(nom=nom, ecole_id=ecole_id))
                    db.session.commit()
                    flash(m['ajoutee'].format(nom=nom), 'success')
                else:
                    mat = db.session.get(Matiere, mid) if mid else None
                    if not mat or mat.ecole_id != ecole_id:
                        flash(m['non_autorise'], 'error')
                        return retour()
                    mat.nom = nom
                    db.session.commit()
                    flash(m['modifiee'].format(nom=nom), 'success')

            # ── SUPPRIMER (matière + notes + créneaux) ───────
            elif action == 'delete':
                mid = request.form.get('matiere_id', type=int)
                mat = db.session.get(Matiere, mid) if mid else None
                if not mat or mat.ecole_id != ecole_id:
                    flash(m['non_autorise'], 'error')
                    return retour()

                nom = mat.nom
                nb_notes, nb_archives = _supprimer_matiere(mat)
                db.session.commit()
                flash(m['supprimee'].format(nom=nom, n=nb_notes), 'success')
                if nb_archives:
                    flash(m['archives_gardees'].format(nom=nom, n=nb_archives), 'success')

        except Exception as e:
            db.session.rollback()
            current_app.logger.exception("Erreur catalogue matières")
            flash(m['erreur'].format(e=e), 'error')

        return retour()

    matieres = (Matiere.query.filter_by(ecole_id=ecole_id)
                .order_by(Matiere.nom).all())
    _compter_notes(matieres)

    return render_template(
        'catalogue_matieres_ar.html' if ar else 'catalogue_matieres.html',
        matieres=matieres,
    )


@matiere_bp.route('/matieres', methods=['GET', 'POST'])
@login_required
def catalogue_matieres():
    return _gerer_catalogue('fr')


@matiere_bp.route('/matieres_ar', methods=['GET', 'POST'])
@login_required
def catalogue_matieres_ar():
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not _ecole_arabe(ecole):
        flash("Accès non autorisé à cette page.", "error")
        return redirect(url_for('main.dashboard'))
    return _gerer_catalogue('ar')

