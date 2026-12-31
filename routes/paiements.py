"""
routes/paiements.py
Blueprint de gestion des paiements de scolarité
"""
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation

from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, abort, session)
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from models import db, Eleve, Classe, Scolarite, Paiement, Ecole
from utils import login_required      # redirige vers auth.login si non connecté
from security import clean_text, security_log

paiements_bp = Blueprint('paiements', __name__)

# Plafond de sécurité pour un montant saisi (FCFA)
MONTANT_MAX = 100_000_000


# ── Helpers ─────────────────────────────────────────────────
def get_ecole():
    ecole = db.session.get(Ecole, session['ecole_id'])
    if not ecole:
        abort(403)
    return ecole


def is_arabe(ecole):
    """
    Détecte si on doit afficher la version arabe.
    Priorité :
      1. Langue active dans la session  (session['lang'] / 'langue' / 'language')
      2. type_ecole de l'école          (tiret ET underscore acceptés)
    """
    lang = session.get('lang') or session.get('langue') or session.get('language') or ''
    if lang in ('ar', 'arabic', 'arabe'):
        return True
    return ecole.type_ecole in ('arabe', 'franco_arabe', 'franco-arabe')


def get_template(nom_fr, nom_ar, ecole):
    """Retourne le bon template selon la langue."""
    return nom_ar if is_arabe(ecole) else nom_fr


def flash_msg(msg_fr, msg_ar, ecole, category='success'):
    """Flash bilingue selon la langue active."""
    flash(msg_ar if is_arabe(ecole) else msg_fr, category)


def parse_montant(valeur, autoriser_zero=False):
    """
    Convertit une saisie en montant (float à 2 décimales), ou None si invalide.
    Refuse NaN, infini, négatifs, texte, et tout ce qui dépasse MONTANT_MAX.
    (float('nan') passait les anciens contrôles et corrompait les totaux.)
    """
    try:
        d = Decimal(str(valeur).strip().replace(' ', '').replace(',', '.'))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite():
        return None
    if d < 0 or (d == 0 and not autoriser_zero):
        return None
    if d > MONTANT_MAX:
        return None
    return float(d.quantize(Decimal('0.01')))


def _eleve_de_l_ecole(eleve_id, ecole):
    """Retourne (eleve, classe) si l'élève appartient à l'école, sinon 403."""
    eleve  = Eleve.query.get_or_404(eleve_id)
    classe = db.session.get(Classe, eleve.classe_id)
    if not classe or classe.ecole_id != ecole.id:
        abort(403)
    return eleve, classe


# ══════════════════════════════════════════════════════════════
#  DÉFINIR / MODIFIER LES FRAIS D'UN ÉLÈVE
# ══════════════════════════════════════════════════════════════

@paiements_bp.route('/eleve/<int:eleve_id>/scolarite/definir', methods=['GET', 'POST'])
@login_required
def definir_scolarite(eleve_id):
    ecole = get_ecole()
    eleve, classe = _eleve_de_l_ecole(eleve_id, ecole)

    # Chercher scolarité existante pour l'année en cours
    scolarite = Scolarite.query.filter_by(
        eleve_id=eleve_id,
        annee_scolaire=classe.annee_scolaire
    ).first()

    if request.method == 'POST':
        montant = parse_montant(request.form.get('montant_total'), autoriser_zero=True)
        if montant is None:
            flash_msg('Montant invalide.', 'المبلغ غير صالح.', ecole, 'danger')
            return redirect(url_for('paiements.definir_scolarite', eleve_id=eleve_id))

        # On ne peut pas fixer un total inférieur à ce qui a déjà été payé
        if scolarite and montant + 0.01 < scolarite.montant_paye:
            if is_arabe(ecole):
                flash(f'المبلغ أقل من المدفوع مسبقاً ({scolarite.montant_paye:,.0f} FCFA).', 'danger')
            else:
                flash(f'Le total ne peut pas être inférieur au déjà payé ({scolarite.montant_paye:,.0f} FCFA).', 'danger')
            return redirect(url_for('paiements.definir_scolarite', eleve_id=eleve_id))

        if scolarite:
            scolarite.montant_total = montant
        else:
            scolarite = Scolarite(
                eleve_id=eleve_id,
                classe_id=classe.id,
                montant_total=montant,
                annee_scolaire=classe.annee_scolaire
            )
            db.session.add(scolarite)
        db.session.commit()
        security_log('scolarite_definie', eleve=eleve_id, montant=montant)
        flash_msg(
            'Frais de scolarité enregistrés avec succès.',
            'تم تسجيل رسوم الدراسة بنجاح.',
            ecole, 'success'
        )
        return redirect(url_for('paiements.voir_paiements', eleve_id=eleve_id))

    template = get_template('definir_scolarite.html', 'definir_scolarite_ar.html', ecole)
    return render_template(template, ecole=ecole, eleve=eleve, classe=classe, scolarite=scolarite)


# ══════════════════════════════════════════════════════════════
#  DÉFINIR LES FRAIS DE TOUTE UNE CLASSE
# ══════════════════════════════════════════════════════════════

def _montant_entier(valeur):
    """« 50 000 », « 50.000 » et « 50,000 » valent 50000 (jamais 50) : pas de centimes en FCFA."""
    v = re.sub(r'\s', '', str(valeur or ''))
    if re.fullmatch(r'\d{1,3}([.,]\d{3})+', v):
        v = re.sub(r'[.,]', '', v)
    return parse_montant(v)


def _fcfa(montant):
    return f'{montant:,.0f}'.replace(',', '\u00a0')      # insécable : lisible aussi en arabe


@paiements_bp.route('/classe/<int:classe_id>/scolarite/definir', methods=['GET', 'POST'])
@login_required
def definir_scolarite_classe(classe_id):
    """Un seul montant pour tous les élèves actifs de la classe (année de la classe)."""
    ecole  = get_ecole()
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != ecole.id:
        abort(403)

    lang = request.args.get('lang')
    if lang not in ('fr', 'ar'):
        lang = 'ar' if is_arabe(ecole) else 'fr'
    ar = lang == 'ar'
    ici = url_for('paiements.definir_scolarite_classe', classe_id=classe_id, lang=lang)
    url_retour = url_for('main.dashboard_ar' if ar else 'main.dashboard')

    eleves = Eleve.query.filter(Eleve.classe_id == classe_id, Eleve.archive == False)\
                        .order_by(Eleve.nom, Eleve.prenom).all()
    ids = [e.id for e in eleves]

    # Recherche par élève et par année : un élève transféré garde ses frais et ses paiements
    requete = Scolarite.query.filter(Scolarite.eleve_id.in_(ids),
                                     Scolarite.annee_scolaire == classe.annee_scolaire)
    if request.method == 'POST':
        requete = requete.with_for_update()      # aucun paiement simultané pendant le calcul
    frais = {s.eleve_id: s for s in requete.all()}
    paye = dict(db.session.query(Scolarite.eleve_id, func.sum(Paiement.montant))
                .join(Paiement, Paiement.scolarite_id == Scolarite.id)
                .filter(Scolarite.eleve_id.in_(ids),
                        Scolarite.annee_scolaire == classe.annee_scolaire)
                .group_by(Scolarite.eleve_id).all())

    if request.method == 'POST':
        montant = _montant_entier(request.form.get('montant_total'))
        if montant is None:
            db.session.rollback()
            flash('المبلغ غير صالح.' if ar else 'Montant invalide. Exemple : 50 000', 'error')
            return redirect(ici)

        garder = set(request.form.getlist('garder', type=int))
        appliques = gardes = 0
        trop_payes = []
        for e in eleves:
            s = frais.get(e.id)
            if s and e.id in garder:
                gardes += 1
            elif s and paye.get(e.id, 0) > montant + 0.01:
                trop_payes.append(f'{e.prenom} {e.nom}')     # déjà payé plus que ce montant
            elif s:
                s.montant_total = montant
                s.classe_id = classe.id
                appliques += 1
            else:
                db.session.add(Scolarite(eleve_id=e.id, classe_id=classe.id, montant_total=montant,
                                         annee_scolaire=classe.annee_scolaire))
                appliques += 1
        try:
            db.session.commit()
        except IntegrityError:                   # même formulaire envoyé deux fois en même temps
            db.session.rollback()
            flash('لم يُحفظ شيء. أعد المحاولة.' if ar else "Rien n'a été enregistré. Réessayez.", 'error')
            return redirect(ici)
        security_log('scolarite_classe_definie', classe=classe_id, montant=montant, eleves=appliques)

        if ar:
            msg = f'رسوم {classe.nom}: تم تطبيق {_fcfa(montant)} FCFA على {appliques} تلميذ(ة).'
            if gardes:
                msg += f' احتفظ {gardes} بمبلغه الخاص.'
        else:
            msg = f'Scolarité de {classe.nom} : {_fcfa(montant)} FCFA appliqués à {appliques} élève(s).'
            if gardes:
                msg += f' {gardes} élève(s) gardent leur montant.'
        flash(msg, 'success' if appliques else 'warning')
        if trop_payes:
            noms = ', '.join(trop_payes[:5]) + (f' (+{len(trop_payes) - 5})' if len(trop_payes) > 5 else '')
            flash(f'لم يتغير المبلغ لأنهم دفعوا أكثر منه: {noms}' if ar
                  else f'Non modifiés, car ils ont déjà payé plus que ce montant : {noms}', 'warning')
        return redirect(url_retour)

    # Montant de la classe = celui de la majorité ; les autres sont des cas particuliers à montrer
    actuel = None
    if frais:
        valeur, nb = Counter(s.montant_total for s in frais.values()).most_common(1)[0]
        if nb >= 2 and nb * 2 > len(frais):
            actuel = valeur
    particuliers = [dict(eleve=e, montant=_fcfa(frais[e.id].montant_total), paye=_fcfa(paye.get(e.id, 0)))
                    for e in eleves if e.id in frais and frais[e.id].montant_total != actuel]

    return render_template('definir_scolarite_classe.html', lang=lang, ecole=ecole, classe=classe,
                           nb_eleves=len(eleves), nb_sans=len(eleves) - len(frais),
                           actuel=_fcfa(actuel) if actuel else '', particuliers=particuliers,
                           url_retour=url_retour)


# ══════════════════════════════════════════════════════════════
#  VOIR LES PAIEMENTS D'UN ÉLÈVE + AJOUTER UN PAIEMENT
# ══════════════════════════════════════════════════════════════

@paiements_bp.route('/eleve/<int:eleve_id>/paiements', methods=['GET', 'POST'])
@login_required
def voir_paiements(eleve_id):
    ecole = get_ecole()
    eleve, classe = _eleve_de_l_ecole(eleve_id, ecole)

    requete = Scolarite.query.filter_by(
        eleve_id=eleve_id,
        annee_scolaire=classe.annee_scolaire
    )
    if request.method == 'POST':
        # Verrou de ligne : deux paiements simultanés ne peuvent plus
        # dépasser ensemble le montant restant dû (ignoré par SQLite).
        requete = requete.with_for_update()
    scolarite = requete.first()

    if request.method == 'POST':
        if not scolarite:
            flash_msg(
                "Veuillez d'abord définir les frais de scolarité.",
                'يرجى تحديد رسوم الدراسة أولاً.',
                ecole, 'warning'
            )
            return redirect(url_for('paiements.definir_scolarite', eleve_id=eleve_id))

        montant = parse_montant(request.form.get('montant'))
        if montant is None:
            flash_msg('Montant invalide.', 'المبلغ غير صالح.', ecole, 'danger')
        elif montant > scolarite.montant_restant + 0.01:
            if is_arabe(ecole):
                flash(f'المبلغ يتجاوز المتبقي ({scolarite.montant_restant:,.0f} FCFA).', 'danger')
            else:
                flash(f'Montant dépasse le reste dû ({scolarite.montant_restant:,.0f} FCFA).', 'danger')
        else:
            paiement = Paiement(
                scolarite_id=scolarite.id,
                montant=montant,
                mode_paiement=clean_text(request.form.get('mode_paiement', 'espèces'), 30) or 'espèces',
                notes=clean_text(request.form.get('notes'), 500),
                encaisseur=clean_text(request.form.get('encaisseur'), 100),
                date_paiement=datetime.utcnow()
            )
            db.session.add(paiement)
            db.session.commit()
            security_log('paiement_enregistre', paiement=paiement.id, eleve=eleve_id, montant=montant)
            flash_msg(
                'Paiement enregistré avec succès !',
                'تم تسجيل الدفعة بنجاح!',
                ecole, 'success'
            )
            return redirect(url_for('paiements.recu_paiement', paiement_id=paiement.id))

    paiements_liste = []
    if scolarite:
        paiements_liste = Paiement.query.filter_by(scolarite_id=scolarite.id)\
                                        .order_by(Paiement.date_paiement.desc()).all()

    template = get_template('paiements.html', 'paiements_ar.html', ecole)
    return render_template(template,
        ecole=ecole, eleve=eleve, classe=classe,
        scolarite=scolarite, paiements=paiements_liste
    )


# ══════════════════════════════════════════════════════════════
#  REÇU DE PAIEMENT
# ══════════════════════════════════════════════════════════════

@paiements_bp.route('/paiement/<int:paiement_id>/recu')
@login_required
def recu_paiement(paiement_id):
    ecole     = get_ecole()
    paiement  = Paiement.query.get_or_404(paiement_id)
    scolarite = paiement.scolarite
    eleve     = scolarite.eleve
    classe    = scolarite.classe

    if classe.ecole_id != ecole.id:
        abort(403)

    template = get_template('recu_paiement.html', 'recu_paiement_ar.html', ecole)
    return render_template(template,
        ecole=ecole, paiement=paiement,
        scolarite=scolarite, eleve=eleve, classe=classe
    )


# ══════════════════════════════════════════════════════════════
#  PAIEMENTS PAR CLASSE
# ══════════════════════════════════════════════════════════════
@paiements_bp.route('/classe/<int:classe_id>/paiements')
@login_required
def paiements_classe(classe_id):
    ecole  = get_ecole()
    classe = Classe.query.get_or_404(classe_id)

    if classe.ecole_id != ecole.id:
        abort(403)

    # UNIQUEMENT les élèves actifs
    eleves = Eleve.query.filter(
        Eleve.classe_id == classe_id,
        Eleve.archive == False
    ).order_by(
        Eleve.nom,
        Eleve.prenom
    ).all()

    # IDs des élèves actifs uniquement
    eleve_ids = [eleve.id for eleve in eleves]

    # UNIQUEMENT les scolarités des élèves actifs
    if eleve_ids:
        scolarites = Scolarite.query.filter(
            Scolarite.classe_id == classe_id,
            Scolarite.annee_scolaire == classe.annee_scolaire,
            Scolarite.eleve_id.in_(eleve_ids)
        ).all()
    else:
        scolarites = []

    # Stats globales classe
    total_attendu = sum(s.montant_total for s in scolarites)
    total_paye = sum(s.montant_paye for s in scolarites)
    total_restant = sum(s.montant_restant for s in scolarites)
    nb_soldes = sum(1 for s in scolarites if s.est_solde)

    template = get_template(
        'paiements_classe.html',
        'paiements_classe_ar.html',
        ecole
    )

    return render_template(
        template,
        ecole=ecole,
        classe=classe,
        eleves=eleves,
        scolarites=scolarites,
        total_attendu=total_attendu,
        total_paye=total_paye,
        total_restant=total_restant,
        nb_soldes=nb_soldes
    )


# ══════════════════════════════════════════════════════════════
#  SUPPRIMER UN PAIEMENT
# ══════════════════════════════════════════════════════════════

@paiements_bp.route('/paiement/<int:paiement_id>/supprimer', methods=['POST'])
@login_required
def supprimer_paiement(paiement_id):
    ecole     = get_ecole()
    paiement  = Paiement.query.get_or_404(paiement_id)
    scolarite = paiement.scolarite
    eleve_id  = scolarite.eleve_id

    if scolarite.classe.ecole_id != ecole.id:
        abort(403)

    montant = paiement.montant
    db.session.delete(paiement)
    db.session.commit()
    # Opération financière sensible : toujours tracée
    security_log('paiement_supprime', paiement=paiement_id, eleve=eleve_id, montant=montant)
    flash_msg('Paiement supprimé.', 'تم حذف الدفعة.', ecole, 'info')
    return redirect(url_for('paiements.voir_paiements', eleve_id=eleve_id))

