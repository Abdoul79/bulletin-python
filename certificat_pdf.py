"""
certificat_pdf.py  (à placer à côté de utils.py)

Génère des certificats scolaires en PDF, A4 paysage, prêts à imprimer.
  - Certificat d'excellence / شهادة التميّز : mention « Très bien »
  - Certificat d'honneur   / شهادة الشرف   : mention « Bien »

Langues : 'fr' (défaut) ou 'ar' (écriture de droite à gauche).

Dépendances :
    pip install reportlab arabic-reshaper python-bidi
Pour l'arabe, le dossier fonts/ (Amiri-Regular.ttf, Amiri-Bold.ttf) doit être
à côté de ce fichier.
"""
import math
import os
from datetime import date
from io import BytesIO

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = landscape(A4)

INK = HexColor('#0d1117')
MUTED = HexColor('#5b6573')
CREAM = HexColor('#fbf7ee')

_DOSSIER_FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fonts')
_ar_pret = False


def _preparer_arabe():
    """Enregistre la police Amiri une seule fois."""
    global _ar_pret
    if _ar_pret:
        return
    pdfmetrics.registerFont(TTFont('Amiri', os.path.join(_DOSSIER_FONTS, 'Amiri-Regular.ttf')))
    pdfmetrics.registerFont(TTFont('Amiri-Bold', os.path.join(_DOSSIER_FONTS, 'Amiri-Bold.ttf')))
    _ar_pret = True


def _ar(texte):
    """Met un texte arabe en forme (lettres liées + ordre visuel RTL)."""
    import re
    import arabic_reshaper
    from bidi.algorithm import get_display
    # Chaque nombre / date est isolé en bloc gauche->droite (LRE ... PDF) pour que
    # « 2026-2027 » ou « 03/12/2026 » ne soient pas inversés dans une ligne arabe.
    texte = re.sub(r'\d+(?:[.\-/]\d+)*', lambda m: '\u202a' + m.group(0) + '\u202c', texte or '')
    return get_display(arabic_reshaper.reshape(texte))


# ── Textes et polices par langue ─────────────────────────────
LANGUES = {
    'fr': {
        'rtl': False, 'echelle': 1.0,
        'f_ecole': 'Helvetica-Bold', 'f_titre': 'Times-Bold', 'f_nom': 'Times-BoldItalic',
        'f_texte': 'Times-Roman', 'f_ital': 'Times-Italic', 'f_gras': 'Times-Bold',
        'decerne': 'est décerné à',
        'classe': lambda classe: "Classe de %s  ·  Année scolaire %s" % (classe.nom, classe.annee_scolaire),
        'resultat': lambda l: "Mention %s  ·  Moyenne annuelle : %.2f / 20" % (l['mention'], l['moyenne']),
        'fait_le': lambda d: "Fait le %s" % d,
        'directeur': 'Le Directeur',
        'types': {
            'excellence': {'titre': "CERTIFICAT D'EXCELLENCE", 'texte': "pour l'excellence de ses résultats scolaires"},
            'honneur':    {'titre': "CERTIFICAT D'HONNEUR",    'texte': "pour la qualité de ses résultats scolaires"},
        },
    },
    'ar': {
        'rtl': True, 'echelle': 1.18,
        'f_ecole': 'Amiri-Bold', 'f_titre': 'Amiri-Bold', 'f_nom': 'Amiri-Bold',
        'f_texte': 'Amiri', 'f_ital': 'Amiri', 'f_gras': 'Amiri-Bold',
        'decerne': 'تُمنح هذه الشهادة إلى',
        'classe': lambda classe: "القسم : %s  ·  السنة الدراسية : %s" % (classe.nom, classe.annee_scolaire),
        'resultat': lambda l: "التقدير : %s  ·  المعدل السنوي : %.2f من 20" % (MENTIONS_AR.get(l['mention'], l['mention']), l['moyenne']),
        'fait_le': lambda d: "حُرّر بتاريخ : %s" % d,
        'directeur': 'المدير',
        'types': {
            'excellence': {'titre': 'شهادة التميّز', 'texte': 'تقديراً للنتائج الدراسية المتميّزة'},
            'honneur':    {'titre': 'شهادة الشرف',   'texte': 'تقديراً للنتائج الدراسية الجيّدة'},
        },
    },
}

MENTIONS_AR = {
    'Très bien': 'جيد جداً', 'Bien': 'جيد', 'Assez bien': 'حسن',
    'Passable': 'مقبول', 'Insuffisant': 'ضعيف',
}

COULEURS = {
    'excellence': {'accent': HexColor('#b8923a'), 'clair': HexColor('#e8d5a3')},
    'honneur':    {'accent': HexColor('#4f6178'), 'clair': HexColor('#c9d3df')},
}


def _centre(c, y, texte, police, taille, couleur=INK, largeur_max=None, ar=False):
    """Texte centré ; réduit la taille s'il dépasse largeur_max."""
    if ar:
        texte = _ar(texte)
    if largeur_max:
        while stringWidth(texte, police, taille) > largeur_max and taille > 10:
            taille -= 1
    c.setFont(police, taille)
    c.setFillColor(couleur)
    c.drawCentredString(PAGE_W / 2, y, texte)


def _cadre(c, accent):
    c.setFillColor(CREAM)
    c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
    c.setStrokeColor(accent)
    c.setLineWidth(3)
    c.rect(10 * mm, 10 * mm, PAGE_W - 20 * mm, PAGE_H - 20 * mm, stroke=1, fill=0)
    c.setLineWidth(0.8)
    c.rect(14 * mm, 14 * mm, PAGE_W - 28 * mm, PAGE_H - 28 * mm, stroke=1, fill=0)

    coins = ((10 * mm, 10 * mm), (PAGE_W - 10 * mm, 10 * mm),
             (10 * mm, PAGE_H - 10 * mm), (PAGE_W - 10 * mm, PAGE_H - 10 * mm))
    c.setFillColor(accent)
    for x, y in coins:
        c.rect(x - 4.5 * mm, y - 4.5 * mm, 9 * mm, 9 * mm, stroke=0, fill=1)
    c.setFillColor(CREAM)
    for x, y in coins:
        c.rect(x - 2 * mm, y - 2 * mm, 4 * mm, 4 * mm, stroke=0, fill=1)


def _filet(c, y, accent, largeur=70 * mm):
    c.setStrokeColor(accent)
    c.setLineWidth(1)
    c.line(PAGE_W / 2 - largeur, y, PAGE_W / 2 - 4 * mm, y)
    c.line(PAGE_W / 2 + 4 * mm, y, PAGE_W / 2 + largeur, y)
    c.setFillColor(accent)
    c.circle(PAGE_W / 2, y, 1.4 * mm, stroke=0, fill=1)


def _sceau(c, cx, cy, accent, clair):
    c.setFillColor(accent)
    c.circle(cx, cy, 15 * mm, stroke=0, fill=1)
    c.setStrokeColor(clair)
    c.setLineWidth(1)
    c.circle(cx, cy, 13 * mm, stroke=1, fill=0)
    c.setFillColor(clair)
    p = c.beginPath()
    for i in range(10):
        r = 9 * mm if i % 2 == 0 else 3.8 * mm
        a = math.pi / 2 + i * math.pi / 5
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        p.moveTo(x, y) if i == 0 else p.lineTo(x, y)
    p.close()
    c.drawPath(p, stroke=0, fill=1)


def _page(c, ecole, classe, laureat, date_txt, langue):
    L = LANGUES[langue]
    ar = L['rtl']
    k = L['echelle']
    cfg = L['types'][laureat['type']]
    accent, clair = COULEURS[laureat['type']]['accent'], COULEURS[laureat['type']]['clair']

    _cadre(c, accent)

    _centre(c, PAGE_H - 33 * mm, (ecole.nom or '') if ar else (ecole.nom or '').upper(),
            L['f_ecole'], 13 * k, MUTED, PAGE_W - 80 * mm, ar)
    _centre(c, PAGE_H - 58 * mm, cfg['titre'], L['f_titre'], 40 * k, accent, PAGE_W - 70 * mm, ar)
    _filet(c, PAGE_H - 66 * mm, accent)

    _centre(c, PAGE_H - 83 * mm, L['decerne'], L['f_ital'], 16 * k, MUTED, None, ar)
    _centre(c, PAGE_H - 106 * mm, laureat['nom'], L['f_nom'], 38 * (1.1 if ar else 1), INK,
            PAGE_W - 70 * mm, ar)
    c.setStrokeColor(clair)
    c.setLineWidth(1.2)
    c.line(PAGE_W / 2 - 85 * mm, PAGE_H - 111 * mm, PAGE_W / 2 + 85 * mm, PAGE_H - 111 * mm)

    _centre(c, PAGE_H - 124 * mm, cfg['texte'], L['f_texte'], 16 * k, INK, PAGE_W - 70 * mm, ar)
    _centre(c, PAGE_H - 134 * mm, L['classe'](classe), L['f_texte'], 14 * k, INK, PAGE_W - 70 * mm, ar)
    _centre(c, PAGE_H - 145 * mm, L['resultat'](laureat), L['f_gras'], 15 * k, accent, PAGE_W - 70 * mm, ar)

    # Pied : date / sceau / signature (côtés inversés en arabe)
    base = 32 * mm
    _sceau(c, PAGE_W / 2, base + 6 * mm, accent, clair)

    marge = 34 * mm
    x_date = PAGE_W - marge if ar else marge
    x_sign = marge if ar else PAGE_W - marge
    ecrire_date = c.drawRightString if ar else c.drawString
    ecrire_sign = c.drawString if ar else c.drawRightString

    c.setFillColor(MUTED)
    c.setFont(L['f_texte'], 12 * k)
    txt_date = L['fait_le'](date_txt)
    ecrire_date(x_date, base + 8 * mm, _ar(txt_date) if ar else txt_date)

    c.setFont(L['f_ital'], 12 * k)
    txt_dir = L['directeur']
    ecrire_sign(x_sign, base + 8 * mm, _ar(txt_dir) if ar else txt_dir)
    c.setStrokeColor(MUTED)
    c.setLineWidth(0.7)
    c.line(x_sign, base - 2 * mm, x_sign + (60 * mm if ar else -60 * mm), base - 2 * mm)
    if getattr(ecole, 'directeur', None):
        c.setFont(L['f_gras'], 12 * k)
        c.setFillColor(INK)
        ecrire_sign(x_sign, base - 8 * mm, _ar(ecole.directeur) if ar else ecole.directeur)

    c.showPage()


def generer_certificats(ecole, classe, laureats, langue='fr'):
    """
    laureats : liste de dicts
        {'nom': 'Prénom NOM', 'moyenne': 16.45, 'mention': 'Très bien',
         'type': 'excellence' | 'honneur'}
    (la mention reste en français : elle est traduite automatiquement en arabe)
    langue   : 'fr' ou 'ar'
    Retourne un BytesIO contenant le PDF (une page par certificat).
    """
    if langue not in LANGUES:
        langue = 'fr'
    if langue == 'ar':
        _preparer_arabe()

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=landscape(A4))
    c.setTitle(('شهادات - %s' if langue == 'ar' else 'Certificats - %s') % classe.nom)
    c.setAuthor(ecole.nom or 'EduBulletin')
    date_txt = date.today().strftime('%d/%m/%Y')
    for laureat in laureats:
        _page(c, ecole, classe, laureat, date_txt, langue)
    c.save()
    buf.seek(0)
    return buf