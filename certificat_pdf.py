"""
certificat_pdf.py  (à placer à côté de utils.py)

Génère des certificats scolaires en PDF, A4 paysage, prêts à imprimer.
  - Certificat d'excellence / شهادة التميّز : mention « Très bien »
  - Certificat d'honneur   / شهادة الشرف   : mention « Bien »

Langues :
  - 'fr' (défaut) : certificat en français ;
  - 'ar' : certificat FRANCO-ARABE, les deux langues sur la même page
           (français à gauche, arabe à droite ; voir FRANCAIS_A_DROITE).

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

# Certificat franco-arabe : côté du français (mettre True pour inverser)
FRANCAIS_A_DROITE = False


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


def _fr(texte):
    """Ligne française pouvant contenir un nom arabe (classe, élève, directeur)."""
    import arabic_reshaper
    from bidi.algorithm import get_display
    return get_display(arabic_reshaper.reshape(texte or ''), base_dir='L')


# ── Textes et polices par langue ─────────────────────────────
LANGUES = {
    'fr': {
        'rtl': False,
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
        'rtl': True,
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


def _centre(c, y, texte, police, taille, couleur=INK, largeur_max=None, x=PAGE_W / 2):
    """Texte centré sur x ; réduit la taille s'il dépasse largeur_max."""
    if largeur_max:
        while stringWidth(texte, police, taille) > largeur_max and taille > 10:
            taille -= 1
    c.setFont(police, taille)
    c.setFillColor(couleur)
    c.drawCentredString(x, y, texte)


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


def _page_fr(c, ecole, classe, laureat, date_txt):
    L = LANGUES['fr']
    cfg = L['types'][laureat['type']]
    accent, clair = COULEURS[laureat['type']]['accent'], COULEURS[laureat['type']]['clair']
    large = PAGE_W - 70 * mm

    _cadre(c, accent)

    _centre(c, PAGE_H - 33 * mm, (ecole.nom or '').upper(), L['f_ecole'], 13, MUTED, PAGE_W - 80 * mm)
    _centre(c, PAGE_H - 58 * mm, cfg['titre'], L['f_titre'], 40, accent, large)
    _filet(c, PAGE_H - 66 * mm, accent)

    _centre(c, PAGE_H - 83 * mm, L['decerne'], L['f_ital'], 16, MUTED)
    _centre(c, PAGE_H - 106 * mm, laureat['nom'], L['f_nom'], 38, INK, large)
    c.setStrokeColor(clair)
    c.setLineWidth(1.2)
    c.line(PAGE_W / 2 - 85 * mm, PAGE_H - 111 * mm, PAGE_W / 2 + 85 * mm, PAGE_H - 111 * mm)

    _centre(c, PAGE_H - 124 * mm, cfg['texte'], L['f_texte'], 16, INK, large)
    _centre(c, PAGE_H - 134 * mm, L['classe'](classe), L['f_texte'], 14, INK, large)
    _centre(c, PAGE_H - 145 * mm, L['resultat'](laureat), L['f_gras'], 15, accent, large)

    # Pied : date / sceau / signature
    base = 32 * mm
    marge = 34 * mm
    x_sign = PAGE_W - marge
    _sceau(c, PAGE_W / 2, base + 6 * mm, accent, clair)

    c.setFillColor(MUTED)
    c.setFont(L['f_texte'], 12)
    c.drawString(marge, base + 8 * mm, L['fait_le'](date_txt))

    c.setFont(L['f_ital'], 12)
    c.drawRightString(x_sign, base + 8 * mm, L['directeur'])
    c.setStrokeColor(MUTED)
    c.setLineWidth(0.7)
    c.line(x_sign, base - 2 * mm, x_sign - 60 * mm, base - 2 * mm)
    if getattr(ecole, 'directeur', None):
        c.setFont(L['f_gras'], 12)
        c.setFillColor(INK)
        c.drawRightString(x_sign, base - 8 * mm, ecole.directeur)

    c.showPage()


def _page_bilingue(c, ecole, classe, laureat, date_txt):
    """
    Certificat franco-arabe : une colonne par langue. L'école, le nom de l'élève
    et la signature sont communs aux deux langues, au centre ou en pied de page.
    Tout est en Amiri, seule police qui contient à la fois l'arabe et le français.
    """
    type_ = laureat['type']
    accent, clair = COULEURS[type_]['accent'], COULEURS[type_]['clair']
    milieu = PAGE_W / 2
    ecart  = 64 * mm           # du milieu de la page au centre d'une colonne
    large  = 112 * mm          # largeur maximale du texte d'une colonne
    droite, gauche = milieu + ecart, milieu - ecart
    x_fr, x_ar = (droite, gauche) if FRANCAIS_A_DROITE else (gauche, droite)
    colonnes = ((LANGUES['fr'], x_fr, _fr, 1.0), (LANGUES['ar'], x_ar, _ar, 1.12))

    _cadre(c, accent)
    _centre(c, PAGE_H - 32 * mm, _fr(ecole.nom), 'Amiri-Bold', 17, MUTED, PAGE_W - 80 * mm)
    _filet(c, PAGE_H - 39 * mm, accent)

    # Nom de l'élève, commun aux deux langues
    _centre(c, PAGE_H - 101 * mm, _fr(laureat['nom']), 'Amiri-Bold', 40, INK, PAGE_W - 70 * mm)
    c.setStrokeColor(clair)
    c.setLineWidth(1.2)
    c.line(milieu - 85 * mm, PAGE_H - 108 * mm, milieu + 85 * mm, PAGE_H - 108 * mm)

    # Séparation entre les deux langues
    c.line(milieu, PAGE_H - 48 * mm, milieu, PAGE_H - 80 * mm)
    c.line(milieu, PAGE_H - 114 * mm, milieu, PAGE_H - 147 * mm)

    for L, x, forme, k in colonnes:
        cfg = L['types'][type_]
        titre = 25 if L['rtl'] is False else 36
        _centre(c, PAGE_H - 60 * mm, forme(cfg['titre']), 'Amiri-Bold', titre, accent, large, x)
        _centre(c, PAGE_H - 77 * mm, forme(L['decerne']), 'Amiri', 16 * k, MUTED, large, x)
        _centre(c, PAGE_H - 120 * mm, forme(cfg['texte']), 'Amiri', 15 * k, INK, large, x)
        _centre(c, PAGE_H - 132 * mm, forme(L['classe'](classe)), 'Amiri', 13 * k, INK, large, x)
        _centre(c, PAGE_H - 144 * mm, forme(L['resultat'](laureat)), 'Amiri-Bold', 13.5 * k, accent, large, x)

    # Pied : date / sceau / signature, dans les deux langues
    base = 32 * mm
    _sceau(c, milieu, base + 6 * mm, accent, clair)

    x_date, x_sign = 64 * mm, PAGE_W - 64 * mm
    fr, ar = LANGUES['fr'], LANGUES['ar']
    _centre(c, base + 8 * mm, _fr(fr['fait_le'](date_txt)), 'Amiri', 13, MUTED, x=x_date)
    _centre(c, base, _ar(ar['fait_le'](date_txt)), 'Amiri', 14, MUTED, x=x_date)

    c.setFillColor(MUTED)
    c.setFont('Amiri', 13)
    a_gauche, a_droite = ((_ar(ar['directeur']), fr['directeur']) if FRANCAIS_A_DROITE
                          else (fr['directeur'], _ar(ar['directeur'])))
    c.drawString(x_sign - 30 * mm, base + 11 * mm, a_gauche)
    c.drawRightString(x_sign + 30 * mm, base + 11 * mm, a_droite)
    c.setStrokeColor(MUTED)
    c.setLineWidth(0.7)
    c.line(x_sign - 30 * mm, base - 2 * mm, x_sign + 30 * mm, base - 2 * mm)
    if getattr(ecole, 'directeur', None):
        _centre(c, base - 8 * mm, _fr(ecole.directeur), 'Amiri-Bold', 13, INK, 70 * mm, x_sign)

    c.showPage()


def generer_certificats(ecole, classe, laureats, langue='fr'):
    """
    laureats : liste de dicts
        {'nom': 'Prénom NOM', 'moyenne': 16.45, 'mention': 'Très bien',
         'type': 'excellence' | 'honneur'}
    (la mention reste en français : elle est traduite automatiquement en arabe)
    langue   : 'fr' (français) ou 'ar' (franco-arabe)
    Retourne un BytesIO contenant le PDF (une page par certificat).
    """
    if langue not in LANGUES:
        langue = 'fr'
    page = _page_fr
    if langue == 'ar':
        _preparer_arabe()
        page = _page_bilingue

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=landscape(A4))
    c.setTitle(('Certificats - شهادات - %s' if langue == 'ar' else 'Certificats - %s') % classe.nom)
    c.setAuthor(ecole.nom or 'EduBulletin')
    date_txt = date.today().strftime('%d/%m/%Y')
    for laureat in laureats:
        page(c, ecole, classe, laureat, date_txt)
    c.save()
    buf.seek(0)
    return buf