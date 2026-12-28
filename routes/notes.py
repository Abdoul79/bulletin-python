


from flask import (Blueprint, current_app, flash, jsonify, redirect, render_template,
                   request, session, url_for)
from sqlalchemy.orm import contains_eager, joinedload

from models import db, Classe, Matiere, Eleve, Note, Ecole
from utils import (login_required, validate_note, get_trimestre_choices,
                   matieres_de_classe)
from coefficients import (calculer_moyenne, coefficients_actifs,
                          coefficients_de_classe)

notes_bp = Blueprint('notes', __name__, url_prefix='/ecole')

TRIMESTRES = ('T1', 'T2', 'T3')

# Messages de la saisie (français / arabe)
MSG = {
    'fr': {
        'trim_invalide': "Veuillez choisir un trimestre valide.",
        'note_invalide': "Note invalide pour {eleve} en {matiere} (doit être entre 0 et 20)",
        'ajoutees': "{n} nouvelle(s) note(s) ajoutée(s)",
        'modifiees': "{n} note(s) modifiée(s)",
        'erreurs': "{n} erreur(s) de saisie",
        'echec': "Erreur lors de la sauvegarde des notes.",
    },
    'ar': {
        'trim_invalide': "يرجى اختيار ثلاثي صحيح.",
        'note_invalide': "نقطة غير صحيحة لتلميذ {eleve} في مادة {matiere} (يجب أن تكون بين 0 و 20)",
        'ajoutees': "تمت إضافة {n} نقطة(ات) جديدة",
        'modifiees': "تم تعديل {n} نقطة(ات)",
        'erreurs': "{n} خطأ(أخطاء) في الإدخال",
        'echec': "حدث خطأ أثناء حفظ النقاط.",
    },
}


# ══════════════════════════════════════════════════════════════
#  Outils
# ══════════════════════════════════════════════════════════════

def _notes_historique(classe_id):
    """
    TOUTES les notes des élèves non archivés de la classe (aucune limite),
    chargées en une seule requête (élève, matière et professeur inclus),
    triées par élève puis trimestre puis matière.
    """
    return (db.session.query(Note)
            .join(Eleve, Note.eleve_id == Eleve.id)
            .join(Matiere, Note.matiere_id == Matiere.id)
            .options(contains_eager(Note.eleve),
                     contains_eager(Note.matiere),
                     joinedload(Note.professeur))
            .filter(Eleve.classe_id == classe_id, Eleve.archive == False)  # noqa: E712
            .order_by(Eleve.nom, Eleve.prenom, Note.trimestre, Matiere.nom)
            .all())


def _sauver_notes(eleves, matieres, langue):
    """
    Enregistre les notes du formulaire.
    Retourne le trimestre enregistré, ou None en cas d'échec (message déjà affiché).
    Les notes existantes du trimestre sont lues en UNE requête (et non une par case).
    """
    m = MSG[langue]
    trimestre = request.form.get('trimestre', '')
    if trimestre not in TRIMESTRES:
        flash(m['trim_invalide'], "error")
        return None

    notes_saisies = notes_modifiees = erreurs = 0
    try:
        existantes = {}
        if eleves:
            for n in Note.query.filter(Note.eleve_id.in_([e.id for e in eleves]),
                                       Note.trimestre == trimestre,
                                       Note.statut == 'active').all():
                existantes[(n.eleve_id, n.matiere_id)] = n

        for eleve in eleves:
            for matiere in matieres:
                cle = f"note_{eleve.id}_{matiere.id}"
                if cle not in request.form:
                    continue
                valeur = request.form[cle].strip()
                if not valeur:
                    continue

                valide, note_float = validate_note(valeur)
                if not valide:
                    erreurs += 1
                    flash(m['note_invalide'].format(eleve=f"{eleve.prenom} {eleve.nom}",
                                                    matiere=matiere.nom), "error")
                    continue

                existante = existantes.get((eleve.id, matiere.id))
                if existante:
                    existante.note = note_float
                    notes_modifiees += 1
                else:
                    db.session.add(Note(eleve_id=eleve.id, matiere_id=matiere.id,
                                        note=note_float, trimestre=trimestre,
                                        statut='active'))
                    notes_saisies += 1

        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur sauvegarde des notes")
        flash(m['echec'], "error")
        return None

    messages = []
    if notes_saisies:
        messages.append(m['ajoutees'].format(n=notes_saisies))
    if notes_modifiees:
        messages.append(m['modifiees'].format(n=notes_modifiees))
    if erreurs:
        messages.append(m['erreurs'].format(n=erreurs))
    if messages:
        flash(" | ".join(messages), "success" if erreurs == 0 else "warning")
    return trimestre


def _ecole_arabe():
    return session.get('type_ecole') in ('franco-arabe', 'franco_arabe', 'arabe')


def _t(fr, ar):
    """Message des routes AJAX dans la langue de l'école."""
    return ar if _ecole_arabe() else fr


def _note_autorisee(note_id):
    """La note si elle existe ET appartient à l'école connectée, sinon None."""
    note = db.session.get(Note, note_id) if note_id else None
    if note and _verify_note_ownership(note):
        return note
    return None


# ══════════════════════════════════════════════════════════════
#  Pages de saisie
# ══════════════════════════════════════════════════════════════

# === Route HTML française ===
@notes_bp.route('/saisir_notes/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def saisir_notes(classe_id):
    """Saisie et gestion des notes"""
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != session['ecole_id']:
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))

    # Matières DISTINCTES de la classe (via ses créneaux dans l'emploi du temps)
    matieres = matieres_de_classe(classe_id)
    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).order_by(Eleve.nom, Eleve.prenom).all()

    if not matieres:
        flash("Ajoutez d'abord des matières à l'emploi du temps de cette classe.", "warning")
        return redirect(url_for('matiere.add_matiere', classe_id=classe_id))
    if not eleves:
        flash("Ajoutez d'abord des élèves pour cette classe.", "warning")
        return redirect(url_for('eleve.add_eleve', classe_id=classe_id))

    if request.method == 'POST':
        trimestre = _sauver_notes(eleves, matieres, 'fr')
        if trimestre:
            return redirect(url_for('notes.saisir_notes', classe_id=classe_id, trimestre=trimestre))

    return render_template(
        'saisir_notes.html',
        classe=classe,
        matieres=matieres,
        eleves=eleves,
        notes_dict={},
        trimestre_actuel=None,
        notes_enregistrees=_notes_historique(classe_id),
        trimestre_choices=get_trimestre_choices()
    )


# === Route HTML arabe ===
@notes_bp.route('/saisir_notes_ar/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def saisir_notes_ar(classe_id):
    """Saisie et gestion des notes pour les écoles franco-arabes"""
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole or ecole.type_ecole != 'franco-arabe':
        flash("Accès non autorisé à cette page.", "error")
        return redirect(url_for('main.dashboard'))

    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != session['ecole_id']:
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard_ar'))

    # Matières DISTINCTES de la classe (via ses créneaux dans l'emploi du temps)
    matieres = matieres_de_classe(classe_id)
    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).order_by(Eleve.nom, Eleve.prenom).all()

    if not matieres:
        flash("أضف المواد أولاً لهذا القسم.", "warning")
        return redirect(url_for('matiere.add_matiere_ar', classe_id=classe_id))
    if not eleves:
        flash("أضف التلاميذ أولاً لهذا القسم.", "warning")
        return redirect(url_for('eleve.add_eleve_ar', classe_id=classe_id))

    if request.method == 'POST':
        trimestre = _sauver_notes(eleves, matieres, 'ar')
        if trimestre:
            return redirect(url_for('notes.saisir_notes_ar', classe_id=classe_id, trimestre=trimestre))

    return render_template(
        'saisir_notes_ar.html',
        classe=classe,
        matieres=matieres,
        eleves=eleves,
        notes_dict={},
        trimestre_actuel=None,
        notes_enregistrees=_notes_historique(classe_id),
        trimestre_choices=get_trimestre_choices()
    )


# === Routes AJAX (UNE SEULE FOIS, partagées par les deux interfaces) ===
# Les erreurs techniques ne sont jamais renvoyées au navigateur (journal serveur seulement).

@notes_bp.route('/modifier_note', methods=['POST'])
@login_required
def modifier_note():
    try:
        data = request.get_json(silent=True) or {}
        valide, note_value = validate_note(data.get('nouvelle_note'))
        if not valide:
            return jsonify({'success': False,
                            'message': _t("La note doit être comprise entre 0 et 20",
                                          "يجب أن تكون النقطة بين 0 و 20")})
        note = _note_autorisee(data.get('note_id'))
        if not note:
            return jsonify({'success': False, 'message': _t("Non autorisé", "غير مصرح به")})
        ancienne_note = note.note
        note.note = note_value
        db.session.commit()
        return jsonify({
            'success': True,
            'message': _t(f"Note modifiée de {ancienne_note} à {note_value}",
                          f"تم تعديل النقطة من {ancienne_note} إلى {note_value}"),
            'nouvelle_note': note_value
        })
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur modification de note")
        return jsonify({'success': False, 'message': _t("Une erreur est survenue.", "حدث خطأ.")})


@notes_bp.route('/suspendre_note', methods=['POST'])
@login_required
def suspendre_note():
    try:
        data = request.get_json(silent=True) or {}
        note = _note_autorisee(data.get('note_id'))
        if not note:
            return jsonify({'success': False, 'message': _t("Non autorisé", "غير مصرح به")})
        note.statut = 'suspendue'
        db.session.commit()
        return jsonify({'success': True,
                        'message': _t("Note suspendue (exclue du calcul des moyennes)",
                                      "النقطة معلقة (لن تؤخذ بعين الاعتبار في الحساب)")})
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur suspension de note")
        return jsonify({'success': False, 'message': _t("Une erreur est survenue.", "حدث خطأ.")})


@notes_bp.route('/activer_note', methods=['POST'])
@login_required
def activer_note():
    try:
        data = request.get_json(silent=True) or {}
        note = _note_autorisee(data.get('note_id'))
        if not note:
            return jsonify({'success': False, 'message': _t("Non autorisé", "غير مصرح به")})
        note.statut = 'active'
        db.session.commit()
        return jsonify({'success': True, 'message': _t("Note réactivée", "تم تفعيل النقطة")})
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur activation de note")
        return jsonify({'success': False, 'message': _t("Une erreur est survenue.", "حدث خطأ.")})


@notes_bp.route('/supprimer_note', methods=['POST'])
@login_required
def supprimer_note():
    try:
        data = request.get_json(silent=True) or {}
        note = _note_autorisee(data.get('note_id'))
        if not note:
            return jsonify({'success': False, 'message': _t("Non autorisé", "غير مصرح به")})
        eleve_nom = f"{note.eleve.prenom} {note.eleve.nom}"
        matiere_nom = note.matiere.nom
        note_valeur = note.note
        db.session.delete(note)
        db.session.commit()
        return jsonify({
            'success': True,
            'message': _t(f"Note supprimée définitivement : {eleve_nom} - {matiere_nom} ({note_valeur}/20)",
                          f"تم حذف النقطة نهائياً: {eleve_nom} - {matiere_nom} ({note_valeur}/20)")
        })
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur suppression de note")
        return jsonify({'success': False, 'message': _t("Une erreur est survenue.", "حدث خطأ.")})


@notes_bp.route('/supprimer_toutes_notes', methods=['POST'])
@login_required
def supprimer_toutes_notes():
    try:
        data = request.get_json(silent=True) or {}
        classe_id = data.get('classe_id')
        if not classe_id:
            return jsonify({'success': False, 'message': _t("Identifiant de classe manquant", "معرف القسم مفقود")})
        classe = db.session.get(Classe, classe_id)
        if not classe or classe.ecole_id != session['ecole_id']:
            return jsonify({'success': False, 'message': _t("Non autorisé", "غير مصرح به")})
        eleves_ids = [e.id for e in Eleve.query.filter_by(classe_id=classe.id, archive=False).all()]
        if not eleves_ids:
            return jsonify({'success': False, 'message': _t("Aucun élève dans cette classe", "لا يوجد تلاميذ في هذا القسم")})
        count = Note.query.filter(Note.eleve_id.in_(eleves_ids)).count()
        if count == 0:
            return jsonify({'success': False, 'message': _t("Aucune note à supprimer", "لا توجد نقاط للحذف")})
        Note.query.filter(Note.eleve_id.in_(eleves_ids)).delete(synchronize_session=False)
        db.session.commit()
        return jsonify({
            'success': True,
            'message': _t(f"{count} note(s) supprimée(s) définitivement de la classe {classe.nom}",
                          f"تم حذف {count} نقطة(ات) نهائياً من القسم {classe.nom}")
        })
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur suppression des notes de la classe")
        return jsonify({'success': False, 'message': _t("Une erreur est survenue.", "حدث خطأ.")})


# === Route de lecture seule (optionnelle, non dupliquée) ===#
@notes_bp.route('/voir_notes/<int:classe_id>')
@login_required
def voir_notes(classe_id):
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != session['ecole_id']:
        flash("Accès non autorisé.", "error")
        return redirect(url_for('main.dashboard'))

    trimestre = request.args.get('trimestre', 'T1')
    notes = db.session.query(Note)\
        .join(Eleve).join(Matiere)\
        .filter(Eleve.classe_id == classe_id, Eleve.archive == False)\
        .filter(Note.trimestre == trimestre)\
        .filter(Note.statut == 'active')\
        .order_by(Eleve.nom, Eleve.prenom, Matiere.nom)\
        .all()

    notes_par_eleve = {}
    for note in notes:
        eleve_key = f"{note.eleve.nom} {note.eleve.prenom}"
        if eleve_key not in notes_par_eleve:
            notes_par_eleve[eleve_key] = {'eleve': note.eleve, 'notes': [], 'moyenne': 0}
        notes_par_eleve[eleve_key]['notes'].append(note)

    # Coefficients activés → moyenne pondérée ; désactivés → moyenne simple
    actifs = coefficients_actifs(session['ecole_id'])
    coefs = coefficients_de_classe(classe_id) if actifs else None
    for eleve_data in notes_par_eleve.values():
        eleve_data['moyenne'] = calculer_moyenne(eleve_data['notes'], coefs) or 0

    return render_template(
        'voir_notes.html',
        classe=classe,
        notes_par_eleve=notes_par_eleve,
        trimestre_actuel=trimestre,
        coefficients_actifs=actifs,
        coefs_matieres=coefs or {},
        trimestre_choices=get_trimestre_choices()
    )


# === Fonction utilitaire (une seule fois) ===
def _verify_note_ownership(note):
    classe = db.session.get(Classe, note.eleve.classe_id)
    return classe and classe.ecole_id == session.get('ecole_id')


