"""
routes/eleve.py
Gestion des élèves : ajout / modification / archivage / restauration (FR + AR)
"""
from flask import (Blueprint, render_template, request, redirect,
                   url_for, session, flash, current_app)
from models import db, Classe, Creneau, Eleve, Matiere, Note, Ecole, MatriculeUsed
from utils import login_required, RETIRE
from security import clean_text, like_escape, preparer_image, security_log
from import_eleves import (CHAMPS, TAILLE_MAX, FichierRefuse, analyser, deballer,
                           detecter_entete, deviner_colonnes, deviner_ordre, emballer,
                           lire_fichier)
from datetime import date, datetime
import re
import uuid
import os

ARABIC_TYPES = ('arabe', 'franco_arabe', 'franco-arabe')
_MATRICULE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,19}$')
_NUMERIQUE_RE = re.compile(r'^[0-9]{1,9}$')

eleve_bp = Blueprint('eleve', __name__, url_prefix='/ecole')


# ─────────────────────────────────────────────
#  MESSAGES BILINGUES
# ─────────────────────────────────────────────
MSG = {
    'fr': {
        'non_autorise': "Accès non autorisé.",
        'nom_requis':   "Le prénom et le nom sont obligatoires.",
        'date_invalide': "Date de naissance invalide. Utilisez AAAA-MM-JJ.",
        'mat_invalide': "{err}",
        'photo_invalide': "Photo refusée : fournissez une image JPG, PNG ou WEBP valide (5 Mo maximum).",
        'ajoute':       "Élève {prenom} {nom} ajouté avec le matricule {mat}.",
        'maj':          "Informations de {prenom} {nom} ({mat}) mises à jour.",
        'archive_un':   "Élève {nom} archivé. Ses données sont conservées dans l'archive.",
        'archive_tous': "{n} élève(s) archivé(s). Leurs données sont conservées.",
        'erreur':       "Une erreur est survenue. Veuillez réessayer.",
        'restaure':     "Élève {nom} restauré dans {classe}.",
        'supprime':     "Élève {nom} supprimé définitivement.",
        'pas_archive':  "Cet élève n'est pas archivé.",
    },
    'ar': {
        'non_autorise': "إجراء غير مصرح به.",
        'nom_requis':   "الاسم واللقب إلزاميان.",
        'date_invalide': "تاريخ الميلاد غير صحيح. استخدم YYYY-MM-DD.",
        'mat_invalide': "رقم التسجيل غير صالح: {err}",
        'photo_invalide': "الصورة مرفوضة: يلزم ملف JPG أو PNG أو WEBP صالح (5 ميغابايت كحد أقصى).",
        'ajoute':       "تمت إضافة التلميذ {prenom} {nom} برقم تسجيل {mat}.",
        'maj':          "تم تحديث معلومات {prenom} {nom} ({mat}).",
        'archive_un':   "تمت أرشفة التلميذ {nom}. بياناته محفوظة في الأرشيف.",
        'archive_tous': "تمت أرشفة {n} تلميذ(ة). البيانات محفوظة.",
        'erreur':       "حدث خطأ. يرجى المحاولة مرة أخرى.",
        'restaure':     "تمت استعادة التلميذ {nom} إلى {classe}.",
        'supprime':     "تم حذف التلميذ {nom} نهائياً.",
        'pas_archive':  "هذا التلميذ غير مؤرشف.",
    },
}


def _langue_courante():
    """'ar' ou 'fr' : langue de session en priorité, sinon type d'école"""
    lang = session.get('lang') or session.get('langue') or session.get('language') or ''
    if lang in ('ar', 'arabic', 'arabe'):
        return 'ar'
    if lang in ('fr', 'francais', 'français', 'french'):
        return 'fr'
    ecole = db.session.get(Ecole, session.get('ecole_id'))
    return 'ar' if ecole and ecole.type_ecole in ARABIC_TYPES else 'fr'


# ─────────────────────────────────────────────
#  UPLOAD PHOTO → SUPABASE STORAGE
# ─────────────────────────────────────────────

def save_photo(file):
    """
    Valide la photo (contenu réel vérifié), la ré-encode en JPEG sans métadonnées
    (EXIF / GPS supprimés), puis l'envoie vers Supabase Storage.
    Fallback : sauvegarde locale si Supabase n'est pas configuré ou en erreur.

    Retourne l'URL de la photo, ou None si aucun fichier n'a été envoyé.
    Lève ValueError si le fichier est refusé.
    """
    data = preparer_image(file)          # None si aucun fichier, ValueError si refusé
    if data is None:
        return None

    filename = f"photos/{uuid.uuid4().hex}.jpg"
    supabase_url = os.environ.get('SUPABASE_URL')
    supabase_key = os.environ.get('SUPABASE_KEY')

    if supabase_url and supabase_key:
        try:
            from supabase import create_client
            supabase = create_client(supabase_url, supabase_key)
            bucket   = os.environ.get('SUPABASE_BUCKET', 'eleves')

            supabase.storage.from_(bucket).upload(
                path=filename,
                file=data,
                file_options={"content-type": "image/jpeg", "upsert": "false"}
            )
            return supabase.storage.from_(bucket).get_public_url(filename)

        except Exception as e:
            print(f"❌ Erreur upload Supabase Storage : {e}")
            return _save_photo_local(data)

    return _save_photo_local(data)


def _save_photo_local(data):
    """Sauvegarde locale en fallback (octets déjà validés et ré-encodés)"""
    try:
        local_name    = f"{uuid.uuid4().hex}.jpg"
        upload_folder = os.path.join(current_app.root_path, 'static/uploads/photos')
        os.makedirs(upload_folder, exist_ok=True)
        with open(os.path.join(upload_folder, local_name), 'wb') as f:
            f.write(data)
        return f"/static/uploads/photos/{local_name}"
    except Exception as e:
        print(f"❌ Erreur sauvegarde locale : {e}")
        return None


# ─────────────────────────────────────────────
#  UTILITAIRES MATRICULE (scopés par école)
# ─────────────────────────────────────────────

def generate_matricule(ecole_id):
    """Prochain matricule numérique. Calculé en Python : un matricule non numérique
    saisi par un utilisateur ne peut plus faire échouer la requête SQL (CAST)."""
    rows = db.session.query(MatriculeUsed.matricule) \
                     .filter(MatriculeUsed.ecole_id == ecole_id).all()
    nums = [int(r[0]) for r in rows if r[0] and _NUMERIQUE_RE.match(r[0])]
    return str(1001 if not nums else max(nums) + 1)


def reserve_matricule(matricule, ecole_id):
    exists = MatriculeUsed.query.filter_by(matricule=matricule, ecole_id=ecole_id).first()
    if not exists:
        db.session.add(MatriculeUsed(matricule=matricule, ecole_id=ecole_id))


def validate_matricule(matricule, ecole_id, exclude_eleve_id=None):
    matricule = matricule.strip()
    if not matricule:
        return False, "Le matricule est obligatoire."
    if not _MATRICULE_RE.match(matricule):
        return False, ("Format invalide : lettres, chiffres et . _ / - uniquement "
                       "(20 caractères maximum).")

    # Élèves de l'école, archivés inclus : un matricule archivé reste pris
    query = db.session.query(Eleve).join(Classe).filter(
        Classe.ecole_id == ecole_id,
        Eleve.matricule == matricule
    )
    if exclude_eleve_id:
        query = query.filter(Eleve.id != int(exclude_eleve_id))
    if query.first():
        return False, f"Le matricule {matricule} est déjà utilisé dans votre établissement."

    if MatriculeUsed.query.filter_by(matricule=matricule, ecole_id=ecole_id).first():
        return False, (
            f"Le matricule {matricule} a déjà été attribué dans votre établissement "
            f"et ne peut pas être réutilisé."
        )
    return True, None


# ─────────────────────────────────────────────
#  SUPPRESSION DÉFINITIVE (depuis les archives uniquement)
# ─────────────────────────────────────────────

def supprimer_eleve_complet(eleve):
    """
    Supprime un élève et TOUTES ses données liées via SQL direct
    (évite les problèmes de backref / autoflush).
    Les requêtes sont fixes et paramétrées : aucune donnée utilisateur dans le SQL.
    """
    eid = eleve.id
    p = {"id": eid}
    db.session.execute(db.text("DELETE FROM absence               WHERE eleve_id = :id"), p)
    db.session.execute(db.text("DELETE FROM bulletin_verification WHERE eleve_id = :id"), p)
    db.session.execute(db.text("DELETE FROM note                  WHERE eleve_id = :id"), p)
    db.session.execute(db.text("""
        DELETE FROM paiement WHERE scolarite_id IN
        (SELECT id FROM scolarite WHERE eleve_id = :id)
    """), p)
    db.session.execute(db.text("DELETE FROM scolarite WHERE eleve_id = :id"), p)
    db.session.execute(db.text("DELETE FROM eleve     WHERE id = :id"), p)


# ─────────────────────────────────────────────
#  LOGIQUE PARTAGÉE FR / AR
# ─────────────────────────────────────────────

def _compter_notes(eleves):
    """nb_notes de chaque élève en UNE requête (au lieu d'une par élève)"""
    ids = [e.id for e in eleves]
    counts = {}
    if ids:
        rows = db.session.query(Note.eleve_id, db.func.count(Note.id)) \
                         .filter(Note.eleve_id.in_(ids)) \
                         .group_by(Note.eleve_id).all()
        counts = dict(rows)
    for e in eleves:
        e.nb_notes = counts.get(e.id, 0)


def _parse_date_naissance(valeur):
    """'' → None ; date valide entre 1950 et aujourd'hui → date ; sinon ValueError"""
    if not valeur:
        return None
    d = date.fromisoformat(valeur)
    if d < date(1950, 1, 1) or d > date.today():
        raise ValueError("date hors limites")
    return d


def _post_eleves(classe_id, ecole_id, lang):
    """Traite add / edit / archive / archive_all. Retourne toujours une redirection."""
    m        = MSG[lang]
    endpoint = 'eleve.add_eleve_ar' if lang == 'ar' else 'eleve.add_eleve'
    retour   = lambda: redirect(url_for(endpoint, classe_id=classe_id))
    action   = request.form.get('action')

    try:
        # ── AJOUTER / MODIFIER ───────────────────────────────
        if action in ('add', 'edit'):
            prenom           = clean_text(request.form.get('prenom'), 100)
            nom              = clean_text(request.form.get('nom'), 100)
            matricule        = clean_text(request.form.get('matricule'), 20)
            tuteur           = clean_text(request.form.get('tuteur'), 150) or None
            telephone_tuteur = clean_text(request.form.get('telephone_tuteur'), 30) or None

            eleve = None
            if action == 'edit':
                eid   = request.form.get('eleve_id', type=int)
                eleve = db.session.get(Eleve, eid) if eid else None
                if not eleve or eleve.classe_id != classe_id:
                    flash(m['non_autorise'], 'error')
                    return retour()

            if not prenom or not nom:
                flash(m['nom_requis'], 'error')
                return retour()

            try:
                date_naissance = _parse_date_naissance(request.form.get('date_naissance', ''))
            except ValueError:
                flash(m['date_invalide'], 'error')
                return retour()

            sexe = request.form.get('sexe', '')
            if sexe not in ('M', 'F'):
                sexe = None

            if not matricule:
                matricule = generate_matricule(ecole_id)

            # Pas de revalidation si le matricule n'a pas changé
            if not (eleve and eleve.matricule == matricule):
                ok, err = validate_matricule(
                    matricule, ecole_id,
                    exclude_eleve_id=eleve.id if eleve else None
                )
                if not ok:
                    flash(m['mat_invalide'].format(err=err), 'warning')
                    return retour()

            # Photo : validée et nettoyée AVANT toute écriture en base
            try:
                nouvelle_photo = save_photo(request.files.get('photo'))
            except ValueError:
                flash(m['photo_invalide'], 'warning')
                return retour()

            if action == 'add':
                db.session.add(Eleve(
                    prenom=prenom, nom=nom, matricule=matricule,
                    date_naissance=date_naissance, sexe=sexe,
                    tuteur=tuteur, telephone_tuteur=telephone_tuteur,
                    classe_id=classe_id, archive=False,
                    photo_url=nouvelle_photo
                ))
                reserve_matricule(matricule, ecole_id)
                db.session.commit()
                flash(m['ajoute'].format(prenom=prenom, nom=nom, mat=matricule), 'success')

            else:  # edit
                if eleve.matricule != matricule:
                    reserve_matricule(matricule, ecole_id)
                eleve.photo_url        = nouvelle_photo or eleve.photo_url
                eleve.prenom           = prenom
                eleve.nom              = nom
                eleve.matricule        = matricule
                eleve.date_naissance   = date_naissance
                eleve.sexe             = sexe
                eleve.tuteur           = tuteur
                eleve.telephone_tuteur = telephone_tuteur
                db.session.commit()
                flash(m['maj'].format(prenom=prenom, nom=nom, mat=matricule), 'success')

        # ── ARCHIVER UN ÉLÈVE ────────────────────────────────
        elif action == 'archive':
            eid   = request.form.get('eleve_id', type=int)
            eleve = db.session.get(Eleve, eid) if eid else None
            if not eleve or eleve.classe_id != classe_id:
                flash(m['non_autorise'], 'error')
                return retour()

            eleve.archive       = True
            eleve.date_archive  = datetime.utcnow()
            eleve.motif_archive = clean_text(request.form.get('motif_archive'), 300) or None
            db.session.commit()
            flash(m['archive_un'].format(nom=f"{eleve.prenom} {eleve.nom}"), 'success')

        # ── ARCHIVER TOUTE LA CLASSE ─────────────────────────
        elif action == 'archive_all':
            eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False).all()
            motif  = clean_text(request.form.get('motif_archive'), 300) or None
            now    = datetime.utcnow()
            for e in eleves:
                e.archive, e.date_archive, e.motif_archive = True, now, motif
            db.session.commit()
            security_log('classe_archivee', classe=classe_id, nb=len(eleves))
            flash(m['archive_tous'].format(n=len(eleves)), 'success')

    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur gestion des élèves")
        flash(m['erreur'], 'error')

    return retour()


def _gerer_eleves(classe_id, lang):
    ar       = lang == 'ar'
    classe   = Classe.query.get_or_404(classe_id)
    ecole_id = session.get('ecole_id')

    if classe.ecole_id != ecole_id:
        flash(MSG[lang]['non_autorise'], 'error')
        return redirect(url_for('main.dashboard_ar' if ar else 'main.dashboard'))

    if request.method == 'POST':
        return _post_eleves(classe_id, ecole_id, lang)

    # GET : uniquement les élèves NON archivés
    eleves = Eleve.query.filter_by(classe_id=classe_id, archive=False) \
                        .order_by(Eleve.nom, Eleve.prenom).all()
    _compter_notes(eleves)

    return render_template(
        'add_eleve_ar.html' if ar else 'add_eleve.html',
        classe=classe,
        eleves=eleves,
        suggested_matricule=generate_matricule(ecole_id)
    )


# ─────────────────────────────────────────────
#  ROUTES FR / AR
# ─────────────────────────────────────────────

@eleve_bp.route('/add_eleve/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def add_eleve(classe_id):
    return _gerer_eleves(classe_id, 'fr')


@eleve_bp.route('/add_eleve_ar/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def add_eleve_ar(classe_id):
    return _gerer_eleves(classe_id, 'ar')


# ─────────────────────────────────────────────
#  IMPORT D'UNE LISTE (Excel / CSV) — lecture du fichier : voir import_eleves.py
#  1) envoi du fichier  2) vérification des colonnes et aperçu  3) enregistrement
# ─────────────────────────────────────────────

MSG_IMPORT = {
    'fr': {
        'format':    "Format non reconnu. Envoyez un fichier Excel (.xlsx ou .xls) ou CSV.",
        'taille':    "Fichier trop lourd (5 Mo maximum).",
        'vide':      "Ce fichier est vide.",
        'lignes':    "Trop de lignes : 1000 élèves maximum par feuille.",
        'illisible': "Fichier illisible. Ouvrez-le dans Excel, enregistrez-le en .xlsx, puis réessayez.",
        'rien':      "Aucun élève à importer.",
        'importe':   "{n} élève(s) importé(s) dans {classe}.",
    },
    'ar': {
        'format':    "صيغة غير معروفة. أرسل ملف Excel (.xlsx أو .xls) أو CSV.",
        'taille':    "الملف كبير جداً (5 ميغابايت كحد أقصى).",
        'vide':      "هذا الملف فارغ.",
        'lignes':    "عدد الأسطر كبير جداً: 1000 تلميذ كحد أقصى لكل ورقة.",
        'illisible': "تعذرت قراءة الملف. افتحه في Excel واحفظه بصيغة .xlsx ثم أعد المحاولة.",
        'rien':      "لا يوجد تلاميذ للاستيراد.",
        'importe':   "تم استيراد {n} تلميذ(ة) إلى {classe}.",
    },
}


def _matricules_pris(ecole_id):
    """Tous les matricules déjà attribués dans l'école (archives comprises)."""
    pris = {r[0] for r in db.session.query(MatriculeUsed.matricule).filter_by(ecole_id=ecole_id)}
    pris |= {r[0] for r in db.session.query(Eleve.matricule).join(Classe)
                                     .filter(Classe.ecole_id == ecole_id)}
    return pris


def _enregistrer_import(classe, lignes, pris):
    """Ajoute tous les élèves en UNE transaction (tout ou rien)."""
    pris = pris | {l['matricule'] for l in lignes if l['matricule']}
    suivant = int(generate_matricule(classe.ecole_id))
    for l in lignes:
        mat = l['matricule']
        if not mat:
            while str(suivant) in pris:
                suivant += 1
            mat = str(suivant)
            pris.add(mat)
        db.session.add(Eleve(
            prenom=clean_text(l['prenom'], 100), nom=clean_text(l['nom'], 100), matricule=mat,
            date_naissance=l['date_naissance'], sexe=l['sexe'],
            tuteur=clean_text(l['tuteur'], 150) or None,
            telephone_tuteur=clean_text(l['telephone'], 30) or None,
            classe_id=classe.id, archive=False))
        db.session.add(MatriculeUsed(matricule=mat, ecole_id=classe.ecole_id))
    db.session.commit()


@eleve_bp.route('/importer_eleves/<int:classe_id>', methods=['GET', 'POST'])
@login_required
def importer_eleves(classe_id):
    lang   = request.args.get('lang') if request.args.get('lang') in ('fr', 'ar') else _langue_courante()
    m      = MSG_IMPORT[lang]
    classe = Classe.query.get_or_404(classe_id)
    if classe.ecole_id != session['ecole_id']:
        flash(MSG[lang]['non_autorise'], 'error')
        return redirect(url_for('main.dashboard_ar' if lang == 'ar' else 'main.dashboard'))

    liste = url_for('eleve.add_eleve_ar' if lang == 'ar' else 'eleve.add_eleve', classe_id=classe_id)
    ctx   = dict(classe=classe, lang=lang, url_liste=liste)
    if request.method == 'GET':
        return render_template('importer_eleves.html', **ctx)

    form, etape = request.form, request.form.get('etape')
    try:
        if etape == 'fichier':
            f = request.files.get('fichier')
            feuilles = lire_fichier(f.filename if f else '', f.read(TAILLE_MAX + 1) if f else b'')
            # Une feuille par classe : on propose celle qui porte le nom de la classe
            idx = next((i for i, x in enumerate(feuilles)
                        if x['nom'].strip().lower() == classe.nom.strip().lower()), 0)
        else:
            feuilles = deballer(form.get('donnees'))
            idx = form.get('feuille', 0, type=int)
    except FichierRefuse as e:
        flash(m[str(e)], 'error')
        return redirect(url_for('eleve.importer_eleves', classe_id=classe_id, lang=lang))

    idx    = idx if 0 <= idx < len(feuilles) else 0
    lignes = feuilles[idx]['lignes']

    # Nouvelle feuille ou nouvelle ligne de titres : on refait les propositions
    entete = form.get('entete', type=int)
    if etape in ('fichier', 'feuille') or entete is None or not -1 <= entete < min(15, len(lignes)):
        entete = detecter_entete(lignes)
        proposer = True
    else:
        proposer = etape == 'entete'
    if proposer:
        colonnes = deviner_colonnes(lignes, entete)
    else:
        colonnes = [form.get(f'col_{j}', '') for j in range(len(lignes[0][1]))]
        colonnes = [c if c in CHAMPS and c not in colonnes[:j] else '' for j, c in enumerate(colonnes)]
    ordre = form.get('ordre')
    if proposer or ordre not in ('nom_prenom', 'prenom_nom'):
        j = colonnes.index('nom_complet') if 'nom_complet' in colonnes else None
        ordre = deviner_ordre([c[j] for _, c in lignes[entete + 1:] if c[j]]) if j is not None else 'nom_prenom'

    complet = 'nom_complet' in colonnes or ('nom' in colonnes and 'prenom' in colonnes)
    forcer  = {int(x) for x in form.getlist('forcer') if x.isdigit()} if not proposer else set()
    pris    = _matricules_pris(classe.ecole_id)
    existants = [dict(prenom=p, nom=n, date_naissance=d, tuteur=t, ici=cid == classe_id, classe=cn)
                 for p, n, d, t, cid, cn in
                 db.session.query(Eleve.prenom, Eleve.nom, Eleve.date_naissance, Eleve.tuteur,
                                  Eleve.classe_id, Classe.nom)
                 .join(Classe).filter(Classe.ecole_id == classe.ecole_id, Eleve.archive == False)]  # noqa: E712
    resultat = analyser(lignes, entete, colonnes, ordre, existants, pris, forcer) if complet else []
    prets    = [r for r in resultat if r['statut'] == 'ok']

    if etape == 'importer':
        if not prets:
            flash(m['rien'], 'warning')
        else:
            try:
                _enregistrer_import(classe, prets, pris)
                security_log('eleves_importes', classe=classe_id, nb=len(prets))
                flash(m['importe'].format(n=len(prets), classe=classe.nom), 'success')
                return redirect(liste)
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Erreur import d'élèves")
                flash(MSG[lang]['erreur'], 'error')

    return render_template(
        'importer_eleves.html', **ctx,
        feuilles=[f['nom'] for f in feuilles], feuille=idx, donnees=emballer(feuilles),
        lignes=lignes, entete=entete, colonnes=colonnes, ordre=ordre, champs=CHAMPS,
        complet=complet, resultat=resultat, forcer=forcer, nb_prets=len(prets),
        nb_doublons=sum(r['statut'] == 'doublon' for r in resultat),
        nb_erreurs=sum(r['statut'] == 'erreur' for r in resultat),
        manque={c: sum(not r[c] for r in prets)
                for c in ('date_naissance', 'sexe', 'tuteur', 'telephone')})


# ─────────────────────────────────────────────
#  ARCHIVES
# ─────────────────────────────────────────────

@eleve_bp.route('/archives', methods=['GET'])
@login_required
def archives_eleves():
    """Tous les élèves archivés de l'école, filtrables par classe / année / texte"""
    ecole_id = session['ecole_id']

    classe_id_filter = request.args.get('classe_id', type=int)
    annee_filter     = clean_text(request.args.get('annee'), 20)
    search           = clean_text(request.args.get('q'), 100).lower()

    classes = Classe.query.filter_by(ecole_id=ecole_id) \
                          .order_by(Classe.annee_scolaire.desc(), Classe.nom).all()

    query = db.session.query(Eleve).join(Classe).filter(
        Classe.ecole_id == ecole_id,
        Eleve.archive   == True
    )
    if classe_id_filter:
        query = query.filter(Eleve.classe_id == classe_id_filter)
    if annee_filter:
        query = query.filter(Classe.annee_scolaire == annee_filter)
    if search:
        motif = f'%{like_escape(search)}%'
        query = query.filter(db.or_(
            Eleve.prenom.ilike(motif, escape='\\'),
            Eleve.nom.ilike(motif, escape='\\'),
            Eleve.matricule.ilike(motif, escape='\\'),
        ))

    eleves_archives = query.order_by(Eleve.date_archive.desc()).all()

    annees = [a[0] for a in db.session.query(Classe.annee_scolaire)
                                      .filter(Classe.ecole_id == ecole_id)
                                      .distinct()
                                      .order_by(Classe.annee_scolaire.desc()).all()]

    return render_template(
        'archives_eleves_ar.html' if _langue_courante() == 'ar' else 'archives_eleves.html',
        eleves_archives=eleves_archives,
        classes=classes,
        annees=annees,
        classe_id_filter=classe_id_filter,
        annee_filter=annee_filter,
        search=search,
    )


def _rattacher_matieres(eleve, ecole_id):
    """
    Élève restauré : ses notes dans une matière supprimée entre-temps reviennent dans le
    catalogue, soit vers la matière recréée sous le même nom, soit en rétablissant l'ancienne.
    """
    ids = db.session.query(Note.matiere_id).filter(Note.eleve_id == eleve.id)
    for ancienne in Matiere.query.filter(Matiere.id.in_(ids), Matiere.ecole_id.is_(None)).all():
        nouvelle = Matiere.query.filter(Matiere.ecole_id == ecole_id,
                                        db.func.lower(Matiere.nom) == ancienne.nom.lower()).first()
        if nouvelle:
            Note.query.filter_by(eleve_id=eleve.id, matiere_id=ancienne.id) \
                      .update({'matiere_id': nouvelle.id}, synchronize_session=False)
        else:
            ancienne.ecole_id = ecole_id
            Creneau.query.filter_by(matiere_id=ancienne.id, jour=RETIRE) \
                         .update({'jour': None}, synchronize_session=False)


@eleve_bp.route('/archives/restaurer/<int:eleve_id>', methods=['POST'])
@login_required
def restaurer_eleve(eleve_id):
    """Remet un élève archivé dans sa classe d'origine"""
    m      = MSG[_langue_courante()]
    eleve  = Eleve.query.get_or_404(eleve_id)
    classe = db.session.get(Classe, eleve.classe_id)

    if not classe or classe.ecole_id != session['ecole_id']:
        flash(m['non_autorise'], 'error')
        return redirect(url_for('eleve.archives_eleves'))

    eleve.archive       = False
    eleve.date_archive  = None
    eleve.motif_archive = None
    _rattacher_matieres(eleve, session['ecole_id'])
    db.session.commit()

    flash(m['restaure'].format(nom=f"{eleve.prenom} {eleve.nom}", classe=classe.nom), 'success')
    return redirect(url_for('eleve.archives_eleves'))


@eleve_bp.route('/archives/supprimer/<int:eleve_id>', methods=['POST'])
@login_required
def supprimer_archive(eleve_id):
    """Suppression définitive — réservée aux élèves déjà archivés"""
    m      = MSG[_langue_courante()]
    eleve  = Eleve.query.get_or_404(eleve_id)
    classe = db.session.get(Classe, eleve.classe_id)

    if not classe or classe.ecole_id != session['ecole_id']:
        flash(m['non_autorise'], 'error')
        return redirect(url_for('eleve.archives_eleves'))

    if not eleve.archive:
        flash(m['pas_archive'], 'warning')
        return redirect(url_for('eleve.archives_eleves'))

    nom = f"{eleve.prenom} {eleve.nom}"
    try:
        supprimer_eleve_complet(eleve)
        db.session.commit()
        security_log('eleve_supprime_definitivement', eleve=eleve_id, ecole=session['ecole_id'])
        flash(m['supprime'].format(nom=nom), 'success')
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Erreur suppression définitive")
        flash(m['erreur'], 'error')

    return redirect(url_for('eleve.archives_eleves'))

