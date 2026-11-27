"""
routes/matiere.py
Gestion des matières + emploi du temps (FR + AR) avec choix du professeur
"""
from flask import (Blueprint, render_template, request, redirect,
                   url_for, session, flash, current_app)
from models import db, Classe, Matiere, Note, Ecole, Professeur, ProfesseurAffectation
from utils import login_required
from datetime import datetime, timedelta, date

matiere_bp = Blueprint('matiere', __name__, url_prefix='/ecole')

ARABIC_TYPES = ('arabe', 'franco_arabe', 'franco-arabe')

MSG = {
    'fr': {
        'non_autorise':   "Accès non autorisé.",
        'nom_requis':     "Le nom de la matière est obligatoire.",
        'horaire_requis': "Le nom, le jour et l'heure sont obligatoires.",
        'heure_invalide': "Format d'heure invalide. Utilisez HH:MM.",
        'conflit':        "Conflit d'horaire : la matière « {autre} » occupe déjà ce créneau le {jour} à {heure}.",
        'ajoutee':        "Matière « {nom} » ajoutée.",
        'modifiee':       "Matière « {nom} » mise à jour.",
        'supprimee':      "Matière « {nom} » supprimée avec {n} note(s).",
        'erreur':         "Une erreur est survenue : {e}",
    },
    'ar': {
        'non_autorise':   "إجراء غير مصرح به.",
        'nom_requis':     "اسم المادة إلزامي.",
        'horaire_requis': "اسم المادة واليوم والساعة إلزامية.",
        'heure_invalide': "صيغة الساعة غير صحيحة. استخدم HH:MM",
        'conflit':        "تعارض في الجدول: المادة '{autre}' تشغل هذا الوقت يوم {jour} الساعة {heure}.",
        'ajoutee':        "تمت إضافة المادة '{nom}' بنجاح.",
        'modifiee':       "تم تعديل المادة '{nom}'.",
        'supprimee':      "تم حذف المادة '{nom}' مع {n} نقطة(ات).",
        'erreur':         "حدث خطأ أثناء المعالجة.",
    },
}


# ─────────────────────────────────────────────
#  UTILITAIRES
# ─────────────────────────────────────────────

def check_horaire_conflict(classe_id, jour, heure_obj, duree, exclude_id=None):
    """
    Cherche une matière de la même classe qui occupe déjà ce créneau.
    Retourne TOUJOURS un tuple : (True, matiere_en_conflit) ou (False, None).
    """
    if not jour or not heure_obj:
        return False, None

    query = Matiere.query.filter_by(classe_id=classe_id, jour=jour)
    if exclude_id:
        query = query.filter(Matiere.id != int(exclude_id))

    base      = date.today()
    new_start = datetime.combine(base, heure_obj)
    new_end   = new_start + timedelta(hours=duree)

    for m in query.all():
        if m.heure is None:
            continue
        ex_start = datetime.combine(base, m.heure)
        ex_end   = ex_start + timedelta(hours=m.duree or 1)
        if new_start < ex_end and new_end > ex_start:     # plages qui se croisent
            return True, m
    return False, None


def parse_heure(heure_str, redirect_url=None):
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
        return 1
    d = min(max(d, 0.5), 8)
    return int(d) if d == int(d) else d


def _ecole_arabe(ecole):
    lang = session.get('lang') or session.get('langue') or session.get('language') or ''
    return lang in ('ar', 'arabic', 'arabe') or bool(ecole and ecole.type_ecole in ARABIC_TYPES)


def _compter_notes(matieres):
    """nb_notes de chaque matière en UNE requête"""
    ids = [m.id for m in matieres]
    counts = {}
    if ids:
        rows = db.session.query(Note.matiere_id, db.func.count(Note.id)) \
                         .filter(Note.matiere_id.in_(ids)) \
                         .group_by(Note.matiere_id).all()
        counts = dict(rows)
    for m in matieres:
        m.nb_notes = counts.get(m.id, 0)


# ─────────────────────────────────────────────
#  LOGIQUE PARTAGÉE FR / AR
# ─────────────────────────────────────────────

def _post_matieres(classe_id, lang):
    m        = MSG[lang]
    endpoint = 'matiere.add_matiere_ar' if lang == 'ar' else 'matiere.add_matiere'
    retour   = lambda: redirect(url_for(endpoint, classe_id=classe_id))
    action   = request.form.get('action')

    try:
        # ── AJOUTER / MODIFIER ───────────────────────────────
        if action in ('add', 'edit'):
            matiere = None
            if action == 'edit':
                mid     = request.form.get('matiere_id', type=int)
                matiere = db.session.get(Matiere, mid) if mid else None
                if not matiere or matiere.classe_id != classe_id:
                    flash(m['non_autorise'], 'error')
                    return retour()

            nom        = request.form.get('nom', '').strip()
            professeur = request.form.get('professeur', '').strip() or None
            jour       = request.form.get('jour', '').strip() or None
            heure_str  = request.form.get('heure', '').strip()
            duree      = parse_duree(request.form.get('duree', '1'))

            if not nom:
                flash(m['nom_requis'], 'error')
                return retour()
            # Version française : jour et heure obligatoires (comme avant)
            if lang == 'fr' and (not jour or not heure_str):
                flash(m['horaire_requis'], 'error')
                return retour()

            heure_obj, err = parse_heure(heure_str)
            if err:
                flash(m['heure_invalide'], 'error')
                return retour()

            conflit, autre = check_horaire_conflict(
                classe_id, jour, heure_obj, duree,
                exclude_id=matiere.id if matiere else None
            )
            if conflit:
                flash(m['conflit'].format(
                    autre=autre.nom, jour=jour,
                    heure=autre.heure.strftime('%H:%M') if autre.heure else ''
                ), 'warning')
                return retour()

            if action == 'add':
                db.session.add(Matiere(
                    nom=nom, classe_id=classe_id, professeur=professeur,
                    jour=jour, heure=heure_obj, duree=duree
                ))
                db.session.commit()
                flash(m['ajoutee'].format(nom=nom), 'success')
            else:
                # Les affectations du professeur ne sont PAS touchées ici :
                # modifier un horaire ne doit pas retirer ses classes.
                matiere.nom        = nom
                matiere.professeur = professeur
                matiere.jour       = jour
                matiere.heure      = heure_obj
                matiere.duree      = duree
                db.session.commit()
                flash(m['modifiee'].format(nom=nom), 'success')

        # ── SUPPRIMER ────────────────────────────────────────
        elif action == 'delete':
            mid     = request.form.get('matiere_id', type=int)
            matiere = db.session.get(Matiere, mid) if mid else None
            if not matiere or matiere.classe_id != classe_id:
                flash(m['non_autorise'], 'error')
                return retour()

            nom      = matiere.nom
            nb_notes = Note.query.filter_by(matiere_id=matiere.id).count()
            # Ordre obligatoire : affectations → notes → matière
            ProfesseurAffectation.query.filter_by(matiere_id=matiere.id) \
                                       .delete(synchronize_session=False)
            Note.query.filter_by(matiere_id=matiere.id) \
                      .delete(synchronize_session=False)
            db.session.delete(matiere)
            db.session.commit()
            flash(m['supprimee'].format(nom=nom, n=nb_notes), 'success')

    except Exception as e:
        db.session.rollback()
        current_app.logger.exception("Erreur gestion des matières")
        flash(m['erreur'].format(e=e), 'error')

    return retour()


def _gerer_matieres(classe_id, lang):
    ar       = lang == 'ar'
    classe   = Classe.query.get_or_404(classe_id)
    ecole_id = session.get('ecole_id')

    if classe.ecole_id != ecole_id:
        flash(MSG[lang]['non_autorise'], 'error')
        return redirect(url_for('main.dashboard_ar' if ar else 'main.dashboard'))

    if request.method == 'POST':
        return _post_matieres(classe_id, lang)

    matieres = Matiere.query.filter_by(classe_id=classe_id) \
                            .order_by(Matiere.jour, Matiere.heure).all()
    _compter_notes(matieres)

    # Professeurs enregistrés (actifs) proposés dans la liste déroulante
    professeurs = Professeur.query.filter_by(ecole_id=ecole_id, actif=True) \
                                  .order_by(Professeur.nom, Professeur.prenom).all()

    return render_template(
        'add_matiere_ar.html' if ar else 'add_matiere.html',
        classe=classe,
        matieres=matieres,
        professeurs=professeurs,
    )


# ─────────────────────────────────────────────
#  ROUTES FR / AR
# ─────────────────────────────────────────────

@matiere_bp.route('/add_matiere/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def add_matiere(classe_id):
    return _gerer_matieres(classe_id, 'fr')


@matiere_bp.route('/add_matiere_ar/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def add_matiere_ar(classe_id):
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not _ecole_arabe(ecole):
        flash("Accès non autorisé à cette page.", "error")
        return redirect(url_for('main.dashboard'))
    return _gerer_matieres(classe_id, 'ar')
