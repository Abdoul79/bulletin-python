"""
login_guard.py  (à placer à côté de utils.py / security.py)

Blocage des connexions PAR ADRESSE IP : après MAX_ECHECS mots de passe erronés
depuis une même IP (quel que soit l'e-mail saisi, et quel que soit le formulaire :
école, professeur ou admin), toute connexion depuis cette IP est refusée pendant 1 heure.

Règles :
  - un attaquant ne peut plus bloquer le compte d'une école : seul SON adresse IP est bloquée ;
  - pendant le blocage, les nouvelles tentatives ne prolongent pas la durée ;
  - un échec vieux de plus d'1 heure n'est plus compté ;
  - une connexion réussie ne remet PAS le compteur à zéro (sinon un attaquant possédant
    un compte valide pourrait alterner échecs et succès pour contourner la limite) ;
  - IPv6 : la clé est le préfixe /64 (un attaquant IPv6 possède des milliards d'adresses
    dans son /64 et pourrait sinon changer d'adresse à chaque essai).

⚠️ Derrière un proxy (Render, Railway, Heroku, nginx...), configurez ProxyFix dans app.py,
   sinon TOUS les visiteurs auront l'IP du proxy et seront bloqués ensemble.
   Voir la note d'installation.

Nécessite le modèle LoginAttempt (voir models_login_attempt.py).
"""
import ipaddress
import math
import random
from datetime import datetime, timedelta

from flask import request
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from models import db, LoginAttempt

MAX_ECHECS = 3
DUREE_BLOCAGE = timedelta(hours=1)


def ip_client():
    """
    IP du visiteur (IPv6 ramenée à son préfixe /64).
    Utilise request.remote_addr, que ProxyFix corrige derrière un proxy.
    On ne lit JAMAIS X-Forwarded-For à la main : il est falsifiable.
    """
    brut = (request.remote_addr or '').strip()
    try:
        adresse = ipaddress.ip_address(brut)
    except ValueError:
        return (brut or 'inconnue')[:45]
    if adresse.version == 6:
        return str(ipaddress.ip_network(f"{adresse}/64", strict=False).network_address) + '/64'
    return str(adresse)


def _fiche(ip):
    return LoginAttempt.query.filter_by(ip=ip).first()


def minutes_restantes():
    """0 si la connexion est permise depuis cette IP, sinon le nombre de minutes à attendre."""
    fiche = _fiche(ip_client())
    maintenant = datetime.utcnow()
    if fiche and fiche.bloque_jusqua and fiche.bloque_jusqua > maintenant:
        secondes = (fiche.bloque_jusqua - maintenant).total_seconds()
        return max(1, math.ceil(secondes / 60))
    return 0


def enregistrer_echec(_deja_reessaye=False):
    """
    Compte un mot de passe erroné pour l'IP courante.
    Retourne le nombre de tentatives restantes (0 = l'IP vient d'être bloquée).
    """
    ip = ip_client()
    maintenant = datetime.utcnow()
    fiche = _fiche(ip)

    if fiche is None:
        if random.random() < 0.05:      # ménage occasionnel de la table
            nettoyer()
        fiche = LoginAttempt(ip=ip, echecs=0)
        db.session.add(fiche)
    else:
        blocage_fini = fiche.bloque_jusqua is not None and fiche.bloque_jusqua <= maintenant
        trop_ancien = maintenant - fiche.derniere_tentative > DUREE_BLOCAGE
        if blocage_fini or trop_ancien:
            fiche.echecs = 0
            fiche.bloque_jusqua = None

    fiche.echecs += 1
    fiche.derniere_tentative = maintenant
    if fiche.echecs >= MAX_ECHECS:
        fiche.bloque_jusqua = maintenant + DUREE_BLOCAGE

    try:
        db.session.commit()
    except IntegrityError:
        # Deux requêtes simultanées ont créé la même fiche : on réessaie une fois.
        db.session.rollback()
        if not _deja_reessaye:
            return enregistrer_echec(_deja_reessaye=True)
        raise

    return max(0, MAX_ECHECS - fiche.echecs)


# ── Administration : voir et débloquer les IP ───────────────────────────────

def _minutes(fin, maintenant):
    return max(1, math.ceil((fin - maintenant).total_seconds() / 60))


def _vue(fiche, maintenant):
    bloquee = bool(fiche.bloque_jusqua and fiche.bloque_jusqua > maintenant)
    return {
        'ip': fiche.ip,
        'echecs': fiche.echecs,
        'derniere': fiche.derniere_tentative,
        'fin': fiche.bloque_jusqua if bloquee else None,
        'minutes': _minutes(fiche.bloque_jusqua, maintenant) if bloquee else 0,
    }


def ips_bloquees():
    """IP actuellement bloquées (la plus récente en premier)."""
    maintenant = datetime.utcnow()
    fiches = (LoginAttempt.query
              .filter(LoginAttempt.bloque_jusqua > maintenant)
              .order_by(LoginAttempt.bloque_jusqua.desc()).all())
    return [_vue(f, maintenant) for f in fiches]


def ips_surveillees():
    """IP avec des échecs récents (moins d'1 h) mais pas encore bloquées."""
    maintenant = datetime.utcnow()
    fiches = (LoginAttempt.query
              .filter(LoginAttempt.echecs > 0,
                      LoginAttempt.derniere_tentative > maintenant - DUREE_BLOCAGE,
                      or_(LoginAttempt.bloque_jusqua.is_(None),
                          LoginAttempt.bloque_jusqua <= maintenant))
              .order_by(LoginAttempt.derniere_tentative.desc()).all())
    return [_vue(f, maintenant) for f in fiches]


def debloquer_ip(ip):
    """Débloque une IP et remet son compteur à zéro. Retourne True si elle existait."""
    fiche = _fiche((ip or '').strip()[:64])
    if fiche:
        db.session.delete(fiche)
        db.session.commit()
        return True
    return False


def debloquer_tout():
    """Débloque toutes les IP actuellement bloquées. Retourne leur nombre."""
    n = (LoginAttempt.query
         .filter(LoginAttempt.bloque_jusqua > datetime.utcnow())
         .delete(synchronize_session=False))
    db.session.commit()
    return n


def nettoyer():
    """Supprime les fiches inactives depuis plus de 24 h (la table reste petite)."""
    maintenant = datetime.utcnow()
    (LoginAttempt.query
     .filter(LoginAttempt.derniere_tentative < maintenant - timedelta(days=1),
             or_(LoginAttempt.bloque_jusqua.is_(None),
                 LoginAttempt.bloque_jusqua <= maintenant))
     .delete(synchronize_session=False))
    db.session.commit()