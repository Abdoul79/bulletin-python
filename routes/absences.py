"""
routes/absences.py
Blueprint de gestion des absences
"""
from collections import defaultdict
from datetime import date, timedelta

from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, session, abort)

from models import db, Eleve, Classe, Absence, Ecole
from utils import login_required      # redirige vers auth.login si non connecté
from security import clean_text

absences_bp = Blueprint('absences', __name__)

# Une date saisie ne peut pas être plus éloignée que ça d'aujourd'hui (anti valeurs absurdes)
MAX_ECART_JOURS = 800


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


def _parse_date(valeur):
    """Date valide et raisonnable, sinon aujourd'hui."""
    try:
        d = date.fromisoformat(valeur) if valeur else date.today()
    except ValueError:
        return date.today()
    if abs((d - date.today()).days) > MAX_ECART_JOURS:
        return date.today()
    return d


# ══════════════════════════════════════════════════════════════
#  PAGE PRINCIPALE — FEUILLE D'ABSENCES
# ══════════════════════════════════════════════════════════════

@absences_bp.route('/classe/<int:classe_id>/absences', methods=['GET', 'POST'])
@login_required
def feuille_absences(classe_id):
    ecole  = get_ecole()
    classe = Classe.query.get_or_404(classe_id)

    if classe.ecole_id != ecole.id:
        abort(403)

    # Date sélectionnée (aujourd'hui par défaut)
    date_sel = _parse_date(request.args.get('date') or request.form.get('date'))

    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False)\
                        .order_by(Eleve.nom, Eleve.prenom).all()

    # ── POST : enregistrer les absences ──────────────────#
    if request.method == 'POST':
        # On n'enregistre pas d'absence pour une date future
        if date_sel > date.today():
            flash("Impossible d'enregistrer des absences pour une date future.", 'warning')
            return redirect(url_for('absences.feuille_absences',
                                    classe_id=classe_id, date=date.today().isoformat()))

        # Absences déjà enregistrées ce jour-là : UNE seule requête
        existantes = {
            a.eleve_id: a
            for a in Absence.query.filter_by(classe_id=classe_id, date_absence=date_sel).all()
        }

        for eleve in eleves:
            matin      = f'matin_{eleve.id}'      in request.form
            apres_midi = f'apres_midi_{eleve.id}' in request.form
            justifiee  = f'justifie_{eleve.id}'   in request.form
            motif      = clean_text(request.form.get(f'motif_{eleve.id}'), 200) or None

            absence = existantes.get(eleve.id)

            if matin or apres_midi:
                if absence:
                    absence.matin      = matin
                    absence.apres_midi = apres_midi
                    absence.justifiee  = justifiee
                    absence.motif      = motif
                else:
                    db.session.add(Absence(
                        eleve_id=eleve.id,
                        classe_id=classe_id,
                        date_absence=date_sel,
                        matin=matin,
                        apres_midi=apres_midi,
                        justifiee=justifiee,
                        motif=motif
                    ))
            elif absence:
                # Plus d'absence → supprimer si elle existait
                db.session.delete(absence)

        db.session.commit()
        flash(f'Absences du {date_sel.strftime("%d/%m/%Y")} enregistrées.', 'success')
        return redirect(url_for('absences.feuille_absences',
                                classe_id=classe_id,
                                date=date_sel.isoformat()))

    # ── GET : charger les absences du jour ───────────────
    absences_jour = {
        a.eleve_id: a
        for a in Absence.query.filter_by(
            classe_id=classe_id,
            date_absence=date_sel
        ).all()
    }

    # Navigation semaine
    lundi = date_sel - timedelta(days=date_sel.weekday())
    semaine = [lundi + timedelta(days=i) for i in range(6)]  # lun → sam

    # Stats du mois pour chaque élève (UNE requête pour toute la classe)
    debut_mois = date_sel.replace(day=1)
    fin_mois   = (debut_mois.replace(month=debut_mois.month + 1, day=1)
                  if debut_mois.month < 12
                  else debut_mois.replace(year=debut_mois.year + 1, month=1, day=1))

    par_eleve = defaultdict(list)
    for a in Absence.query.filter(
            Absence.classe_id == classe_id,
            Absence.date_absence >= debut_mois,
            Absence.date_absence <  fin_mois).all():
        par_eleve[a.eleve_id].append(a)

    stats_mois = {}
    for eleve in eleves:
        abs_mois = par_eleve.get(eleve.id, [])
        total_dj = sum(a.nb_demi_journees for a in abs_mois)
        stats_mois[eleve.id] = {
            'total_demi':   total_dj,
            'total_jours':  total_dj / 2,
            'justifiees':   sum(1 for a in abs_mois if a.justifiee),
            'injustifiees': sum(1 for a in abs_mois if not a.justifiee),
        }

    template = 'absences_ar.html' if is_arabe(ecole) else 'absences.html'
    return render_template(template,
        ecole=ecole, classe=classe, eleves=eleves,
        date_sel=date_sel, semaine=semaine,
        absences_jour=absences_jour, stats_mois=stats_mois,
        aujourd_hui=date.today()
    )


# ══════════════════════════════════════════════════════════════
#  BILAN DES ABSENCES — vue mensuelle/annuelle
# ══════════════════════════════════════════════════════════════

@absences_bp.route('/classe/<int:classe_id>/absences/bilan')
@login_required
def bilan_absences(classe_id):
    ecole  = get_ecole()
    classe = Classe.query.get_or_404(classe_id)

    if classe.ecole_id != ecole.id:
        abort(403)

    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False)\
                        .order_by(Eleve.nom, Eleve.prenom).all()

    # Toutes les absences de la classe, regroupées par élève
    par_eleve = defaultdict(list)
    for a in Absence.query.filter_by(classe_id=classe_id)\
                          .order_by(Absence.date_absence).all():
        par_eleve[a.eleve_id].append(a)

    # Construire le bilan par élève
    bilan = {}
    for eleve in eleves:
        abs_eleve = par_eleve.get(eleve.id, [])
        total_dj  = sum(a.nb_demi_journees for a in abs_eleve)
        bilan[eleve.id] = {
            'eleve':        eleve,
            'total_demi':   total_dj,
            'total_jours':  total_dj / 2,
            'justifiees':   sum(a.nb_demi_journees for a in abs_eleve if a.justifiee),
            'injustifiees': sum(a.nb_demi_journees for a in abs_eleve if not a.justifiee),
            'jours_entiers': sum(1 for a in abs_eleve if a.journee_entiere),
            'historique':   abs_eleve,
        }

    template = 'bilan_absences_ar.html' if is_arabe(ecole) else 'bilan_absences.html'
    return render_template(template,
        ecole=ecole, classe=classe,
        eleves=eleves, bilan=bilan
    )