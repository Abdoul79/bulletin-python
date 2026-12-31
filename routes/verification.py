"""
routes/verification.py
Blueprint de vérification des bulletins via QR code
"""

from flask import Blueprint, render_template, request, abort, current_app
from models import db, BulletinVerification, Ecole, Note
from utils import matieres_du_bulletin, calculer_classement, get_eleve_rang
from coefficients import coefs_si_actifs, moyennes_eleve
from datetime import datetime
import os

verification_bp = Blueprint('verification', __name__)


def _get_base_url():
    """Retourne l'URL de base de l'application (Railway ou localhost)"""
    base = os.environ.get('RAILWAY_PUBLIC_DOMAIN')
    if base:
        return f'https://{base}'
    base = os.environ.get('APP_BASE_URL')
    if base:
        return base.rstrip('/')
    return 'http://127.0.0.1:5000'


def generer_qr_base64(url: str) -> str:
    """
    Génère un QR code en base64 pour l'URL donnée.
    Utilise qrcode + Pillow.
    pip install qrcode[pil]
    """
    try:
        import qrcode
        import io
        import base64
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_H,
            box_size=6,
            border=2,
        )
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color='#0d1117', back_color='white')
        buffer = io.BytesIO()
        img.save(buffer, format='PNG')
        buffer.seek(0)
        b64 = base64.b64encode(buffer.getvalue()).decode('utf-8')
        return f'data:image/png;base64,{b64}'
    except Exception as e:
        print(f"⚠️ QR code non généré : {e}")
        return None


def get_verification_url(code: str) -> str:
    """Retourne l'URL publique de vérification d'un bulletin"""
    base = _get_base_url()
    return f'{base}/verifier/{code}'


def obtenir_ou_creer_verif(eleve_id, classe_id, annee_scolaire):
    """
    Raccourci utilisé dans les routes PDF pour obtenir
    le code + l'URL + le QR code d'un bulletin.
    Retourne un dict avec: code, url, qr_base64
    """
    from models import BulletinVerification
    verif = BulletinVerification.generer_ou_obtenir(eleve_id, classe_id, annee_scolaire)
    url   = get_verification_url(verif.code)
    qr    = generer_qr_base64(url)
    return {
        'code':       verif.code,
        'url':        url,
        'qr_base64':  qr,
    }


# ══════════════════════════════════════════════════════════════
#  ROUTE PUBLIQUE — Vérification du bulletin
# ══════════════════════════════════════════════════════════════

@verification_bp.route('/verifier/<string:code>')
def verifier_bulletin(code):
    """
    Page publique accessible sans connexion.
    Scanne le QR code → affiche le bulletin officiel.
    """

    # Chercher le code de vérification
    verif = BulletinVerification.query.filter_by(code=code).first()
    if not verif:
        return render_template('bulletin_verify.html',
                               valide=False,
                               erreur="Ce bulletin n'existe pas ou le code est invalide.")

    # Mettre à jour les stats de scan
    verif.nb_scans += 1
    verif.dernier_scan = datetime.utcnow()
    db.session.commit()

    # Charger les données
    eleve  = verif.eleve
    classe = verif.classe
    ecole  = Ecole.query.get(classe.ecole_id)

    # Les mêmes matières que sur le bulletin (élève archivé : aussi les matières retirées)
    matieres = matieres_du_bulletin(eleve)

    # Notes par trimestre (1 seule requête pour tout le bulletin de l'élève)
    notes_eleve = Note.query.filter(
        Note.eleve_id == eleve.id,
        Note.statut == 'active',      # comme sur le bulletin : pas de note suspendue
        Note.trimestre.in_(['T1', 'T2', 'T3'])
    ).all()
    notes_index = {(n.trimestre, n.matiere_id): n for n in notes_eleve}
    coefs = coefs_si_actifs(classe.id)

    def get_notes_trim(trim):
        notes = []
        for mat in matieres:
            note = notes_index.get((trim, mat.id))
            notes.append({
                'matiere': mat.nom,
                'coef':    coefs.get(mat.id, 1),
                'note':    note.note if note else None,
            })
        return notes

    matieres_notes_t1 = get_notes_trim('T1')
    matieres_notes_t2 = get_notes_trim('T2')
    matieres_notes_t3 = get_notes_trim('T3')

    # MÊMES calculs que le bulletin PDF : la page de vérification doit afficher
    # exactement la moyenne et le rang imprimés
    moyennes, moyenne = moyennes_eleve(notes_eleve, coefs)
    rang, total_eleves = get_eleve_rang(eleve.id, classe.id,
                                        classement=calculer_classement(classe.id))

    return render_template('bulletin_verify.html',
        valide=True,
        verif=verif,
        eleve=eleve,
        classe=classe,
        ecole=ecole,
        matieres_notes_t1=matieres_notes_t1,
        matieres_notes_t2=matieres_notes_t2,
        matieres_notes_t3=matieres_notes_t3,
        moyennes=moyennes,
        moyenne=moyenne,
        rang=rang,
        total_eleves=total_eleves,
        coefficients_actifs=bool(coefs),
    )


