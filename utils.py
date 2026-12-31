from collections import defaultdict
from functools import wraps
from urllib.parse import quote

from flask import session, redirect, url_for
from sqlalchemy import func

from models import db, Note, Matiere, Eleve, Creneau
from coefficients import calculer_moyenne, classement_pondere, coefs_si_actifs

TRIMESTRES = ['T1', 'T2', 'T3']


def login_required(f):
    """Décorateur pour vérifier l'authentification"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'ecole_id' not in session:
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function


# ─────────────────────────────────────────────
#  MATIÈRES / CRÉNEAUX
#  La matière est partagée par toute l'école ; une classe "possède"
#  une matière dès qu'elle a au moins un créneau pour elle.
# ─────────────────────────────────────────────

# Matière supprimée du catalogue alors que des élèves ARCHIVÉS y ont des notes :
#   • matiere.ecole_id = NULL  → elle disparaît du catalogue, ses notes d'archive restent ;
#   • un créneau jour = RETIRE → garde seulement le coefficient, pour les anciens bulletins.
RETIRE = 'ARCHIVE'


def creneau_visible():
    """Filtre SQL : ignore les créneaux gardés uniquement pour les archives."""
    return Creneau.jour.is_distinct_from(RETIRE)


def matieres_de_classe(classe_id):
    """Matières DISTINCTES d'une classe (via ses créneaux), triées par nom."""
    ids = db.session.query(Creneau.matiere_id).filter(Creneau.classe_id == classe_id, creneau_visible())
    return (Matiere.query
            .filter(Matiere.id.in_(ids))
            .order_by(Matiere.nom)
            .all())


def matieres_du_bulletin(eleve):
    """
    Matières à afficher sur le bulletin d'un élève : celles de sa classe et, s'il est
    archivé, toutes celles où il a une note, même retirées depuis.
    """
    matieres = matieres_de_classe(eleve.classe_id)
    if not eleve.archive:
        return matieres
    ids = db.session.query(Note.matiere_id).filter(Note.eleve_id == eleve.id)
    notees = Matiere.query.filter(Matiere.id.in_(ids)).all()
    noms = {m.nom.strip().lower() for m in notees}       # matière recréée sous le même nom
    return sorted(notees + [m for m in matieres if m.nom.strip().lower() not in noms],
                  key=lambda m: m.nom)


def nb_matieres_classe(classe_id):
    """Nombre de matières distinctes d'une classe."""
    return (db.session.query(func.count(func.distinct(Creneau.matiere_id)))
            .filter(Creneau.classe_id == classe_id, creneau_visible())
            .scalar() or 0)


def notes_classe(classe_id, matiere_id, trimestre=None, statut=None):
    """
    Notes d'une matière pour les élèves de CETTE classe uniquement
    (la matière étant partagée par l'école, filtrer par matiere_id seul
    mélangerait les notes de toutes les classes).

    Retourne une query : on peut ajouter .all(), .count(), .with_entities(...)
    """
    q = (Note.query
         .join(Eleve, Note.eleve_id == Eleve.id)
         .filter(Eleve.classe_id == classe_id,
                 Note.matiere_id == matiere_id))
    if trimestre:
        q = q.filter(Note.trimestre == trimestre)
    if statut:
        q = q.filter(Note.statut == statut)
    return q


# ─────────────────────────────────────────────
#  MOYENNES / CLASSEMENT
# ─────────────────────────────────────────────

def calculer_moyennes(eleve_id, trimestre='T1'):
    """
    Calcule la moyenne générale d'un élève pour un trimestre donné
    (pondérée si l'école a activé les coefficients).
    """
    notes = Note.query.filter_by(
        eleve_id=eleve_id,
        trimestre=trimestre,
        statut='active'
    ).all()

    if not notes:
        return 0.0, []

    # Une seule requête pour toutes les matières concernées (au lieu d'une par note)
    matiere_ids = list({n.matiere_id for n in notes})
    matieres = Matiere.query.filter(Matiere.id.in_(matiere_ids)).all()
    matiere_dict = {m.id: m.nom for m in matieres}

    eleve = db.session.get(Eleve, eleve_id)
    coefs = coefs_si_actifs(eleve.classe_id) if eleve else {}

    matieres_notes = []

    for note in notes:
        matieres_notes.append({
            'matiere': matiere_dict.get(note.matiere_id, 'Matière supprimée'),
            'note': note.note,
            'coef': coefs.get(note.matiere_id, 1)
        })

    return calculer_moyenne(notes, coefs) or 0.0, matieres_notes


def calculer_classement(classe_id, inclure_archives=False):
    """
    Calcule le classement des élèves d'une classe.

    Retourne une liste triée (moyenne décroissante) de tuples :
        (eleve_id, moyenne_generale, eleve)

    Moyenne générale = moyenne des moyennes trimestrielles disponibles,
    pondérées si l'école a activé les coefficients.
    Seulement 2 requêtes SQL, quel que soit le nombre d'élèves.
    Les élèves archivés sont exclus par défaut (inclure_archives=True
    pour retrouver l'ancien comportement).
    """
    coefs = coefs_si_actifs(classe_id)
    if coefs:
        return classement_pondere(classe_id, coefs, inclure_archives)

    q = Eleve.query.filter_by(classe_id=classe_id)
    if not inclure_archives:
        q = q.filter_by(archive=False)
    eleves = {e.id: e for e in q.all()}

    if not eleves:
        return []

    # Moyenne par (élève, trimestre), calculée directement en SQL
    rows = (
        db.session.query(Note.eleve_id, Note.trimestre, func.avg(Note.note))
        .filter(
            Note.eleve_id.in_(list(eleves.keys())),
            Note.statut == 'active',
            Note.trimestre.in_(TRIMESTRES),
        )
        .group_by(Note.eleve_id, Note.trimestre)
        .all()
    )

    moyennes_trimestres = defaultdict(list)
    for eleve_id, _trimestre, moyenne in rows:
        if moyenne is not None:
            moyennes_trimestres[eleve_id].append(float(moyenne))

    classement_data = [
        (eleve_id, sum(moyennes) / len(moyennes), eleves[eleve_id])
        for eleve_id, moyennes in moyennes_trimestres.items()
    ]

    # Trier par moyenne décroissante
    classement_data.sort(key=lambda x: x[1], reverse=True)
    return classement_data


def get_eleve_rang(eleve_id, classe_id, classement=None):
    """
    Obtient le rang d'un élève dans sa classe.

    Passez `classement` (résultat de calculer_classement) pour éviter
    tout recalcul quand on traite plusieurs élèves de la même classe.
    """
    if classement is None:
        classement = calculer_classement(classe_id)

    for rang, (eid, _moyenne, _eleve) in enumerate(classement, 1):
        if eid == eleve_id:
            return rang, len(classement)
    return "N/A", len(classement)


# ─────────────────────────────────────────────
#  DIVERS
# ─────────────────────────────────────────────

def format_filename(filename, prefix=""):
    """Formate un nom de fichier en supprimant les caractères spéciaux"""
    if not filename:
        return None

    # Remplacer les caractères problématiques
    safe_filename_str = filename.replace(' ', '_')
    safe_filename_str = safe_filename_str.replace('@', '_').replace('.', '_')

    if prefix:
        safe_filename_str = f"{prefix}_{safe_filename_str}"

    return safe_filename_str


def validate_note(note_value):
    """Valide une note (doit être entre 0 et 20)"""
    try:
        note = float(note_value)
        return 0 <= note <= 20, note
    except (ValueError, TypeError):
        return False, None


def get_trimestre_choices():
    """Retourne les choix de trimestres"""
    return [
        ('', 'Tous les trimestres'),
        ('T1', 'Premier Trimestre'),
        ('T2', 'Deuxième Trimestre'),
        ('T3', 'Troisième Trimestre')
    ]


def safe_filename(filename: str, filename_utf8: str = None) -> str:
    """
    Génère une chaîne Content-Disposition sécurisée compatible avec HTTP.
    Respecte la norme RFC 2231 pour les caractères non-ASCII.

    Args:
        filename: Nom de fichier ASCII (obligatoire)
        filename_utf8: Nom de fichier UTF-8 optionnel (pour navigateurs modernes)

    Usage:
        # Avec un seul nom (ASCII uniquement)
        response.headers['Content-Disposition'] = 'attachment; ' + safe_filename("bulletin.pdf")

        # Avec deux noms (ASCII + UTF-8)
        response.headers['Content-Disposition'] = 'attachment; ' + safe_filename(
            "bulletin_ar.pdf",
            "نشرة_أحمد.pdf"
        )

    Returns:
        str: Chaîne formatée pour Content-Disposition (compatible latin-1)
    """
    # Nettoyer le nom ASCII
    ascii_name = filename.replace(' ', '_').replace('/', '_').replace('\\', '_')

    # Supprimer les caractères non-ASCII du nom de base
    ascii_clean = ""
    for c in ascii_name:
        if ord(c) < 128 and c not in '<>:"|?*':
            ascii_clean += c
        else:
            ascii_clean += "_"

    # Si le nom nettoyé est vide, utiliser un nom par défaut
    if not ascii_clean.strip("._"):
        ascii_clean = "document.pdf" if filename.endswith('.pdf') else "document.zip"

    # Si un nom UTF-8 est fourni, l'ajouter selon RFC 2231
    if filename_utf8:
        utf8_clean = filename_utf8.replace(' ', '_').replace('/', '_').replace('\\', '_')
        # IMPORTANT: quote() retourne une chaîne ASCII, donc pas de problème d'encodage
        encoded = quote(utf8_clean)
        return f'filename="{ascii_clean}"; filename*=UTF-8\'\'{encoded}'
    else:
        return f'filename="{ascii_clean}"'

