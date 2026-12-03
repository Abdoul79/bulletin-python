"""
certificat_pdf.py  (à placer à côté de utils.py)

Génère des certificats scolaires en PDF, format A4 paysage, prêts à imprimer.
  - Certificat d'excellence : mention « Très bien »
  - Certificat d'honneur    : mention « Bien »

Dépendance : pip install reportlab
"""
import math
from datetime import date
from io import BytesIO

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = landscape(A4)

INK = HexColor('#0d1117')
MUTED = HexColor('#5b6573')
CREAM = HexColor('#fbf7ee')

TYPES = {
    'excellence': {
        'titre': "CERTIFICAT D'EXCELLENCE",
        'accent': HexColor('#b8923a'),
        'clair': HexColor('#e8d5a3'),
        'texte': "pour l'excellence de ses résultats scolaires",
    },
    'honneur': {
        'titre': "CERTIFICAT D'HONNEUR",
        'accent': HexColor('#4f6178'),
        'clair': HexColor('#c9d3df'),
        'texte': "pour la qualité de ses résultats scolaires",
    },
}


def _centre(c, y, texte, police, taille, couleur=INK, largeur_max=None):
    """Écrit un texte centré ; réduit la taille si le texte dépasse largeur_max."""
    if largeur_max:
        while stringWidth(texte, police, taille) > largeur_max and taille > 10:
            taille -= 1
    c.setFont(police, taille)
    c.setFillColor(couleur)
    c.drawCentredString(PAGE_W / 2, y, texte)


def _cadre(c, accent, clair):
    c.setFillColor(CREAM)
    c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)

    # Double bordure
    c.setStrokeColor(accent)
    c.setLineWidth(3)
    c.rect(10 * mm, 10 * mm, PAGE_W - 20 * mm, PAGE_H - 20 * mm, stroke=1, fill=0)
    c.setLineWidth(0.8)
    c.rect(14 * mm, 14 * mm, PAGE_W - 28 * mm, PAGE_H - 28 * mm, stroke=1, fill=0)

    # Angles pleins
    c.setFillColor(accent)
    t = 9 * mm
    for x, y in ((10 * mm, 10 * mm), (PAGE_W - 10 * mm, 10 * mm),
                 (10 * mm, PAGE_H - 10 * mm), (PAGE_W - 10 * mm, PAGE_H - 10 * mm)):
        c.rect(x - t / 2, y - t / 2, t, t, stroke=0, fill=1)
    c.setFillColor(CREAM)
    t2 = 4 * mm
    for x, y in ((10 * mm, 10 * mm), (PAGE_W - 10 * mm, 10 * mm),
                 (10 * mm, PAGE_H - 10 * mm), (PAGE_W - 10 * mm, PAGE_H - 10 * mm)):
        c.rect(x - t2 / 2, y - t2 / 2, t2, t2, stroke=0, fill=1)


def _filet(c, y, accent, largeur=70 * mm):
    c.setStrokeColor(accent)
    c.setLineWidth(1)
    c.line(PAGE_W / 2 - largeur, y, PAGE_W / 2 - 4 * mm, y)
    c.line(PAGE_W / 2 + 4 * mm, y, PAGE_W / 2 + largeur, y)
    c.setFillColor(accent)
    c.circle(PAGE_W / 2, y, 1.4 * mm, stroke=0, fill=1)


def _sceau(c, cx, cy, accent, clair):
    """Sceau rond avec une étoile."""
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


def _page(c, ecole, classe, laureat, date_txt):
    cfg = TYPES[laureat['type']]
    accent, clair = cfg['accent'], cfg['clair']

    _cadre(c, accent, clair)

    # En-tête : école
    _centre(c, PAGE_H - 33 * mm, (ecole.nom or '').upper(), 'Helvetica-Bold', 13, MUTED, PAGE_W - 80 * mm)

    # Titre
    _centre(c, PAGE_H - 58 * mm, cfg['titre'], 'Times-Bold', 40, accent, PAGE_W - 70 * mm)
    _filet(c, PAGE_H - 66 * mm, accent)

    # Corps
    _centre(c, PAGE_H - 83 * mm, 'est décerné à', 'Times-Italic', 16, MUTED)
    _centre(c, PAGE_H - 106 * mm, laureat['nom'], 'Times-BoldItalic', 38, INK, PAGE_W - 70 * mm)
    c.setStrokeColor(clair)
    c.setLineWidth(1.2)
    c.line(PAGE_W / 2 - 85 * mm, PAGE_H - 111 * mm, PAGE_W / 2 + 85 * mm, PAGE_H - 111 * mm)

    _centre(c, PAGE_H - 124 * mm, cfg['texte'], 'Times-Roman', 16, INK)
    _centre(c, PAGE_H - 134 * mm,
            "Classe de %s  ·  Année scolaire %s" % (classe.nom, classe.annee_scolaire),
            'Times-Roman', 14, INK, PAGE_W - 70 * mm)
    _centre(c, PAGE_H - 145 * mm,
            "Mention %s  ·  Moyenne annuelle : %.2f / 20" % (laureat['mention'], laureat['moyenne']),
            'Times-Bold', 15, accent)

    # Pied : date, sceau, signature
    base = 32 * mm
    c.setFillColor(MUTED)
    c.setFont('Times-Roman', 12)
    c.drawString(34 * mm, base + 8 * mm, 'Fait le %s' % date_txt)

    _sceau(c, PAGE_W / 2, base + 6 * mm, accent, clair)

    sx = PAGE_W - 34 * mm
    c.setFillColor(MUTED)
    c.setFont('Times-Italic', 12)
    c.drawRightString(sx, base + 8 * mm, 'Le Directeur')
    c.setStrokeColor(MUTED)
    c.setLineWidth(0.7)
    c.line(sx - 60 * mm, base - 2 * mm, sx, base - 2 * mm)
    if getattr(ecole, 'directeur', None):
        c.setFont('Times-Bold', 12)
        c.setFillColor(INK)
        c.drawRightString(sx, base - 8 * mm, ecole.directeur)

    c.showPage()


def generer_certificats(ecole, classe, laureats):
    """
    laureats : liste de dicts
        {'nom': 'Prénom NOM', 'moyenne': 16.45, 'mention': 'Très bien',
         'type': 'excellence' | 'honneur'}
    Retourne un BytesIO contenant le PDF (une page par certificat).
    """
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=landscape(A4))
    c.setTitle('Certificats - %s' % classe.nom)
    c.setAuthor(ecole.nom or 'EduBulletin')
    date_txt = date.today().strftime('%d/%m/%Y')
    for laureat in laureats:
        _page(c, ecole, classe, laureat, date_txt)
    c.save()
    buf.seek(0)
    return buf