"""
import_eleves.py  (à placer à côté de utils.py)
─────────────────────────────────────────────────────────────
Lecture d'une liste d'élèves fournie par une école (Excel ou CSV), quel que soit
l'ordre ou le nom de ses colonnes. Aucun accès à la base ici : voir routes/eleve.py.

Règle d'or : on ne devine jamais une donnée. Une information absente ou illisible
reste vide (« à compléter ») et l'école en est avertie avant l'enregistrement.

    pip install openpyxl xlrd
"""
import base64
import csv
import io
import json
import re
import unicodedata
import zipfile
import zlib
from datetime import date, datetime, timedelta

TAILLE_MAX = 5 * 1024 * 1024
LIGNES_MAX, COLONNES_MAX, FEUILLES_MAX = 1000, 30, 30
CHAMPS = ('nom_complet', 'nom', 'prenom', 'date_naissance', 'sexe',
          'tuteur', 'telephone', 'matricule')


class FichierRefuse(ValueError):
    """str(e) = code du message : format | taille | vide | lignes | illisible"""


# ─────────────────────────────────────────────
#  TEXTE
# ─────────────────────────────────────────────

def normaliser(texte):
    """'  Né(e) LE : ' → 'ne e le' (sans accents, majuscules ni ponctuation)"""
    t = unicodedata.normalize('NFD', str(texte or '')).casefold()
    t = ''.join(c for c in t if not unicodedata.combining(c)).replace('ـ', '')
    t = t.replace('ة', 'ه').replace('ى', 'ي')
    return ' '.join(re.sub(r'[\W_]+', ' ', t).split())


def cle_nom(prenom, nom):
    """Même clé pour « KONÉ Awa » et « Awa Koné »."""
    return ' '.join(sorted(normaliser(f'{prenom} {nom}').split()))


def _cellule(v):
    if v is None or isinstance(v, bool):
        return ''
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        v = int(v)                                   # 707123456.0 → 707123456
    t = ''.join(c if c.isprintable() else ' ' for c in str(v))
    return ' '.join(t.split())[:200]


# ─────────────────────────────────────────────
#  LECTURE DU FICHIER
# ─────────────────────────────────────────────

def _nettoyer(nom, brut):
    """Garde les lignes non vides avec leur numéro d'origine, retire les colonnes vides."""
    lignes = []
    for num, valeurs in enumerate(brut, 1):
        cellules = [_cellule(v) for v in list(valeurs)[:COLONNES_MAX]]
        if any(cellules):
            lignes.append([num, cellules])
            if len(lignes) > LIGNES_MAX:
                raise FichierRefuse('lignes')
        if num > 20 * LIGNES_MAX:                    # feuille « infinie » de cellules vides
            break
    if not lignes:
        return None
    largeur = max(len(c) for _, c in lignes)
    for l in lignes:
        l[1] += [''] * (largeur - len(l[1]))
    utiles = [j for j in range(largeur) if any(c[j] for _, c in lignes)]
    return {'nom': str(nom)[:60], 'lignes': [[n, [c[j] for j in utiles]] for n, c in lignes]}


def _lire_xlsx(octets):
    with zipfile.ZipFile(io.BytesIO(octets)) as z:   # fichier piégé : énorme une fois ouvert
        if sum(i.file_size for i in z.infolist()) > 60 * 1024 * 1024:
            raise FichierRefuse('taille')
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(octets), read_only=True, data_only=True)
    try:
        for ws in wb.worksheets[:FEUILLES_MAX]:
            ws.reset_dimensions()
            yield ws.title, ws.iter_rows(values_only=True)
    finally:
        wb.close()


def _lire_xls(octets):
    import xlrd
    wb = xlrd.open_workbook(file_contents=octets)

    def valeur(c):
        if c.ctype == xlrd.XL_CELL_DATE:
            try:
                return xlrd.xldate_as_datetime(c.value, wb.datemode)
            except Exception:
                return c.value
        return None if c.ctype in (xlrd.XL_CELL_ERROR, xlrd.XL_CELL_BOOLEAN) else c.value

    for ws in wb.sheets()[:FEUILLES_MAX]:
        yield ws.name, ([valeur(c) for c in ws.row(i)] for i in range(ws.nrows))


def _lire_csv(octets):
    if octets[:2] in (b'\xff\xfe', b'\xfe\xff'):
        texte = octets.decode('utf-16')
    else:
        try:
            texte = octets.decode('utf-8-sig')
        except UnicodeDecodeError:
            texte = octets.decode('cp1252', errors='replace')
    if '\x00' in texte:
        raise FichierRefuse('illisible')
    debut = '\n'.join(texte.splitlines()[:10])
    sep = max(';\t,|', key=debut.count)
    yield 'CSV', csv.reader(io.StringIO(texte), delimiter=sep)


def lire_fichier(nom, octets):
    """→ [{'nom': feuille, 'lignes': [[numéro, [cellules]], …]}, …]  (feuilles non vides)"""
    ext = (nom or '').rsplit('.', 1)[-1].lower()
    if len(octets) > TAILLE_MAX:
        raise FichierRefuse('taille')
    if octets[:4] == b'PK\x03\x04' and ext in ('xlsx', 'xlsm', 'xls'):
        lecteur = _lire_xlsx
    elif octets[:4] == b'\xd0\xcf\x11\xe0' and ext in ('xls', 'xlsx'):
        lecteur = _lire_xls
    elif ext in ('csv', 'txt'):
        lecteur = _lire_csv
    else:
        raise FichierRefuse('format')
    try:
        feuilles = [f for f in (_nettoyer(n, b) for n, b in lecteur(octets)) if f]
    except FichierRefuse:
        raise
    except Exception as e:
        raise FichierRefuse('illisible') from e
    if not feuilles:
        raise FichierRefuse('vide')
    return feuilles


def emballer(feuilles):
    """Données gardées dans la page entre deux étapes (rien n'est stocké sur le serveur)."""
    brut = json.dumps(feuilles, ensure_ascii=False, separators=(',', ':')).encode()
    return base64.b64encode(zlib.compress(brut, 9)).decode()


def deballer(texte):
    """Inverse d'emballer(). Contenu re-vérifié : il revient du navigateur."""
    try:
        d = zlib.decompressobj()
        brut = d.decompress(base64.b64decode(texte or '', validate=True), 20 * 1024 * 1024)
        if d.unconsumed_tail:
            raise ValueError
        feuilles = []
        for f in json.loads(brut)[:FEUILLES_MAX]:
            lignes = [[int(n), [_cellule(c) for c in cs[:COLONNES_MAX]]]
                      for n, cs in f['lignes'][:LIGNES_MAX]]
            if not lignes or len({len(c) for _, c in lignes}) != 1:
                raise ValueError
            feuilles.append({'nom': str(f['nom'])[:60], 'lignes': lignes})
        if not feuilles:
            raise ValueError
        return feuilles
    except Exception as e:
        raise FichierRefuse('illisible') from e


# ─────────────────────────────────────────────
#  RECONNAISSANCE DES COLONNES
# ─────────────────────────────────────────────

# Ordre important : « Contact du père » est un téléphone, « Nom du père » un tuteur…
_REGLES = [(champ, re.compile(rx)) for champ, rx in [
    ('',               r'^(?!.*\bdate\b).*\b(lieu|profession|metier|adresse|domicile|email|mail|classe|niveau|'
                       r'observations?|nationalite|age|photo|signature|emargement|moyenne|'
                       r'montant|scolarite)\b|^(n|no|num|numero|nr|ordre|n ordre|rang|رقم|ر ت)$'),
    ('telephone',      r'\b(tel\w*|phone|mobile|portable|contacts?|cel|cell\w*|gsm|whatsapp|numero de tel\w*)\b|هاتف|جوال'),
    ('matricule',      r'\b(matricules?|mat|mle|immatriculation|identifiant)\b|رقم التسجيل|رقم التلميذ|الماتريكول'),
    ('date_naissance', r'\bnaiss\w*|\bnee?\b( e)?( le)?$|\bne e\b|^date$|\bbirth\w*|\bdob\b|ميلاد|ازدياد'),
    ('sexe',           r'\b(sexe|sex|genre|gender)\b|^(g f|f g|m f|f m)$|الجنس|^جنس$'),
    ('tuteur',         r'\b(peres?|papa|tuteurs?|tutrice|parents?|responsable|father|guardian)\b|الاب|والد|ولي|وصي'),
    ('mere',           r'\b(meres?|maman|mother)\b|الام\b|والده'),
    ('nom_complet',    r'\bnoms?\b.*\bprenoms?\b|\bprenoms?\b.*\bnoms?\b|\bnom complet\b|^(les )?eleves?$|'
                       r'\bnoms? (de l |des |d )?eleves?\b|\bfull name\b|^name$|الاسم الكامل|الاسم و|اللقب و|^التلميذ|^اسم التلميذ'),
    ('prenom',         r'\bprenoms?\b|\bfirst name\b|^الاسم$|^اسم$|الاسم الشخصي'),
    ('nom',            r'\bnoms?\b|\b(last name|surname|patronyme)\b|اللقب|النسب|الاسم العائلي'),
]]


def _champ(titre):
    t = normaliser(titre)
    if not t or len(t) > 60:
        return ''
    return next((c for c, rx in _REGLES if rx.search(t)), '')


def detecter_entete(lignes):
    """Indice de la ligne des titres parmi les 15 premières, ou -1 s'il n'y en a pas."""
    meilleur, score_max = -1, 0
    for i, (_, cs) in enumerate(lignes[:15]):
        champs = {_champ(c) for c in cs} - {''}
        score = len(champs)
        if score > score_max and champs & {'nom', 'prenom', 'nom_complet'} \
                and (score > 1 or sum(1 for c in cs if c) <= 3):
            meilleur, score_max = i, score
    return meilleur


def _majorite(valeurs, test):
    pleines = [v for v in valeurs if v]
    return bool(pleines) and sum(1 for v in pleines if test(v)) >= 0.7 * len(pleines)


def deviner_colonnes(lignes, entete):
    """Champ proposé pour chaque colonne ('' = ignorée)."""
    nb = len(lignes[0][1])
    corps = [cs for _, cs in lignes[entete + 1:]]
    champs = [''] * nb
    if entete >= 0:
        vus = set()
        for j, titre in enumerate(lignes[entete][1]):
            c = _champ(titre)
            if c and c not in vus:
                champs[j] = c
                vus.add(c)
        if 'mere' in vus:                            # la mère seulement s'il n'y a ni père ni tuteur
            champs[champs.index('mere')] = '' if 'tuteur' in vus else 'tuteur'
    else:
        textes = []
        for j in range(nb):
            col = [c[j] for c in corps]
            if _majorite(col, lambda v: lire_date(v)[0] is not None):
                c = 'date_naissance'
            elif _majorite(col, lambda v: lire_sexe(v) is not None):
                c = 'sexe'
            elif _majorite(col, lambda v: 8 <= len(re.sub(r'\D', '', v)) <= 15 and not re.search(r'[^\W\d]', v)):
                c = 'telephone'
            else:
                c = ''
                if _majorite(col, lambda v: not re.search(r'\d', v)):
                    textes.append(j)
            if c and c not in champs:
                champs[j] = c
        if textes:
            if len(textes) == 1 or _majorite([c[textes[0]] for c in corps], lambda v: ' ' in v):
                champs[textes[0]] = 'nom_complet'
            else:
                champs[textes[0]], champs[textes[1]] = 'nom', 'prenom'
    # « Nom de l'élève » à côté d'une colonne « Prénom » : c'est le nom seul
    if 'nom_complet' in champs and 'prenom' in champs and 'nom' not in champs:
        champs[champs.index('nom_complet')] = 'nom'
    # Une seule des deux colonnes nom / prénom : elle contient sûrement le nom entier
    if 'nom_complet' not in champs and ('nom' in champs) != ('prenom' in champs):
        champs = ['nom_complet' if c in ('nom', 'prenom') else c for c in champs]
    elif 'nom' in champs and 'prenom' in champs:
        champs = ['' if c == 'nom_complet' else c for c in champs]
    return champs


# ─────────────────────────────────────────────
#  LECTURE DES VALEURS
# ─────────────────────────────────────────────

_MOIS = {m: i for i, noms in enumerate((
    'janvier janv jan', 'fevrier fevr fev', 'mars mar', 'avril avr', 'mai', 'juin',
    'juillet juil', 'aout', 'septembre sept sep', 'octobre oct', 'novembre nov',
    'decembre dec'), 1) for m in noms.split()}


def lire_date(texte):
    """→ (date, None) ; vide → (None, None) ; illisible ou impossible → (None, 'date')"""
    t = (texte or '').strip()
    if not t or t in ('-', '–', '—', '/'):
        return None, None
    a = m = j = None
    r = re.search(r'\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b', t)
    if r:
        a, m, j = map(int, r.groups())
    else:
        r = re.search(r'\b(\d{1,2})\s*[-/. ]\s*(\d{1,2})\s*[-/. ]\s*(\d{4}|\d{2})\b', t)
        if r:                                        # toujours jour / mois / année
            j, m, a = map(int, r.groups())
            if len(r.group(3)) == 2:
                a += 2000 if 2000 + a <= date.today().year else 1900
        else:
            r = re.search(r'\b(\d{1,2})(?:er)? ([a-z]+) (\d{4})\b', normaliser(t))
            if r and r.group(2) in _MOIS:
                j, m, a = int(r.group(1)), _MOIS[r.group(2)], int(r.group(3))
            elif re.fullmatch(r'[2-5]\d{4}', t):     # numéro de date Excel
                d = date(1899, 12, 30) + timedelta(days=int(t))
                a, m, j = d.year, d.month, d.day
    try:
        d = date(a, m, j)
    except (TypeError, ValueError):
        return None, 'date'
    return (d, None) if date(1950, 1, 1) <= d <= date.today() else (None, 'date')


_SEXE = {**dict.fromkeys(('m', 'masculin', 'masc', 'garcon', 'g', 'homme', 'h', 'male', 'ذكر'), 'M'),
         **dict.fromkeys(('f', 'feminin', 'fem', 'fille', 'femme', 'female', 'انثي', 'أنثي'), 'F')}


def lire_sexe(texte):
    return _SEXE.get(normaliser(texte))


def _est_maj(mot):
    lettres = [c for c in mot if c.isalpha()]
    return len(lettres) > 1 and all(c.isupper() for c in lettres)


def _coupe_majuscules(mots):
    """« KONÉ Awa Marie » / « Awa Marie KONÉ » → (nom, prénom, ordre), sinon None"""
    maj = [_est_maj(x) for x in mots]
    if all(maj) or not any(maj):
        return None
    k = sum(maj)
    if all(maj[:k]):
        return ' '.join(mots[:k]), ' '.join(mots[k:]), 'nom_prenom'
    if all(maj[-k:]):
        return ' '.join(mots[-k:]), ' '.join(mots[:-k]), 'prenom_nom'
    return None


def deviner_ordre(valeurs):
    """'nom_prenom' ou 'prenom_nom' pour une colonne qui contient les deux."""
    votes = [c[2] for c in (_coupe_majuscules(v.split()) for v in valeurs) if c]
    if votes:
        return max(('nom_prenom', 'prenom_nom'), key=votes.count)
    arabe = sum(1 for v in valeurs if re.search(r'[\u0600-\u06ff]', v))
    return 'prenom_nom' if arabe * 2 > len(valeurs) else 'nom_prenom'


def couper_nom(texte, ordre):
    """→ (nom, prénom). Les MAJUSCULES décident ; sinon un seul mot pour le nom."""
    mots = texte.split()
    c = _coupe_majuscules(mots)
    if c:
        return c[0], c[1]
    if len(mots) < 2:
        return texte, ''
    return (mots[0], ' '.join(mots[1:])) if ordre == 'nom_prenom' else (mots[-1], ' '.join(mots[:-1]))


# ─────────────────────────────────────────────
#  ANALYSE
# ─────────────────────────────────────────────

_MATRICULE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,19}$')


def _contredit(a, b):
    """True si une date de naissance ou un tuteur prouve que ce sont deux personnes."""
    if a['date_naissance'] and b['date_naissance']:
        return a['date_naissance'] != b['date_naissance']
    ta, tb = normaliser(a['tuteur']), normaliser(b['tuteur'])
    return bool(ta and tb and sorted(ta.split()) != sorted(tb.split()))


def analyser(lignes, entete, colonnes, ordre, existants, matricules_pris, forcer=()):
    """
    existants : élèves actifs de l'école, [{'prenom','nom','date_naissance','tuteur','ici','classe'}]
                ('ici' = déjà dans la classe où l'on importe)
    Retourne une liste de dicts : num, statut (ok | doublon | erreur), notes [codes], champs.
    """
    connus = {}
    for e in existants:
        connus.setdefault(cle_nom(e['prenom'], e['nom']), []).append(e)
    titres = [normaliser(c) for c in lignes[entete][1]] if entete >= 0 else None
    pris, resultat = set(matricules_pris), []

    for num, cs in lignes[entete + 1:]:
        if titres and [normaliser(c) for c in cs] == titres:
            continue                                 # titres répétés en haut de chaque page
        brut = {champ: cs[j] for j, champ in enumerate(colonnes) if champ}
        if not any(brut.values()):
            continue
        if 'nom_complet' in brut:
            nom, prenom = couper_nom(brut['nom_complet'], ordre)
        else:
            nom, prenom = brut.get('nom', ''), brut.get('prenom', '')
        r = {'num': num, 'statut': 'ok', 'notes': [], 'nom': nom[:100], 'prenom': prenom[:100],
             'tuteur': brut.get('tuteur', '')[:150], 'telephone': brut.get('telephone', '')[:30],
             'sexe': lire_sexe(brut.get('sexe')), 'matricule': '', 'autre_classe': ''}
        r['date_naissance'], err = lire_date(brut.get('date_naissance'))
        resultat.append(r)

        if re.match(r'(sous )?(total|effectif|nombre)\b', normaliser(f'{nom} {prenom}')):
            r['statut'] = 'erreur'; r['notes'].append('total'); continue
        if not nom or not prenom or not any(c.isalpha() for c in nom + prenom):
            r['statut'] = 'erreur'; r['notes'].append('nom'); continue

        # Doublons : même nom et rien qui prouve que ce sont deux personnes
        memes = connus.setdefault(cle_nom(prenom, nom), [])
        proches = [e for e in memes if not _contredit(r, e)]
        if any(e['ici'] for e in proches):
            r['notes'].append('doublon')
            if num not in forcer:
                r['statut'] = 'doublon'; continue
        elif proches:
            r['notes'].append('autre_classe'); r['autre_classe'] = proches[0]['classe']
        memes.append({**r, 'ici': True, 'classe': ''})

        if err:
            r['notes'].append('date')
        if brut.get('sexe') and not r['sexe']:
            r['notes'].append('sexe')
        if re.fullmatch(r'[1257]\d{8}', re.sub(r'\D', '', r['telephone'])):
            r['notes'].append('tel_zero')            # Excel efface le premier 0
        mat = brut.get('matricule', '').replace(' ', '')
        if mat:
            if _MATRICULE_RE.match(mat) and mat not in pris:
                r['matricule'] = mat
                pris.add(mat)
            else:
                r['notes'].append('matricule')
    return resultat