"""
login_guard.py  (à placer à côté de utils.py / security.py)

Protection des connexions PAR ADRESSE IP.

1) Blocage automatique : après MAX_ECHECS mots de passe erronés depuis une même IP
   (tous formulaires confondus : école, professeur, admin), les connexions depuis cette IP
   sont refusées pendant 1 heure. Une connexion réussie NE remet PAS le compteur à zéro
   (sinon un attaquant possédant un compte valide pourrait contourner la limite).

2) Journal des connexions (ConnexionLog, 30 jours) : qui s'est connecté / a échoué, depuis quelle IP.

3) Bannissement manuel par l'admin (IpBannie) : l'IP bannie n'a plus accès à AUCUNE page du site
   (hook init_ip_ban). Durée au choix : 1 h, 24 h, 7 jours ou permanent.

IPv6 : la clé est le préfixe /64. Derrière un proxy, configurez ProxyFix (security.py),
sinon tous les visiteurs auraient l'IP du proxy.

Nécessite les modèles LoginAttempt, ConnexionLog, IpBannie (models_login_attempt.py).
"""
import ipaddress
import math
import random
import time
from datetime import datetime, timedelta

from flask import abort, request
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from models import ConnexionLog, IpBannie, LoginAttempt, db
from security import security_log

MAX_ECHECS = 3
DUREE_BLOCAGE = timedelta(hours=1)
CONSERVATION_JOURNAL = timedelta(days=30)
CACHE_BANNIES_SECONDES = 30


# ════════════════════════════════════════════════════════════════
#  Adresse IP
# ════════════════════════════════════════════════════════════════

def _cle_depuis_adresse(adresse):
    if adresse.version == 6:
        return str(ipaddress.ip_network(f"{adresse}/64", strict=False).network_address) + '/64'
    return str(adresse)


def ip_client():
    """
    IP du visiteur (IPv6 ramenée à son préfixe /64).
    Utilise request.remote_addr, que ProxyFix corrige derrière un proxy.
    On ne lit JAMAIS X-Forwarded-For à la main : il est falsifiable.
    """
    brut = (request.remote_addr or '').strip()
    try:
        return _cle_depuis_adresse(ipaddress.ip_address(brut))
    except ValueError:
        return (brut or 'inconnue')[:45]


def normaliser_ip(texte):
    """Texte saisi -> clé d'IP normalisée, ou None si invalide.
    Accepte une IPv4, une IPv6 (ramenée à son /64) ou une clé « xxxx::/64 »."""
    texte = (texte or '').strip()
    if not texte or len(texte) > 64:
        return None
    try:
        if '/' in texte:
            reseau = ipaddress.ip_network(texte, strict=False)
            if reseau.version == 6 and reseau.prefixlen == 64:
                return f"{reseau.network_address}/64"
            if reseau.version == 4 and reseau.prefixlen == 32:
                return str(reseau.network_address)
            return None
        return _cle_depuis_adresse(ipaddress.ip_address(texte))
    except ValueError:
        return None


def _minutes(fin, maintenant):
    return max(1, math.ceil((fin - maintenant).total_seconds() / 60))


# ════════════════════════════════════════════════════════════════
#  1) Blocage automatique après 3 échecs
# ════════════════════════════════════════════════════════════════

def _fiche(ip):
    return LoginAttempt.query.filter_by(ip=ip).first()


def minutes_restantes():
    """0 si la connexion est permise depuis cette IP, sinon le nombre de minutes à attendre."""
    fiche = _fiche(ip_client())
    maintenant = datetime.utcnow()
    if fiche and fiche.bloque_jusqua and fiche.bloque_jusqua > maintenant:
        return _minutes(fiche.bloque_jusqua, maintenant)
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
        if random.random() < 0.05:      # ménage occasionnel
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
    fiches = (LoginAttempt.query.filter(LoginAttempt.bloque_jusqua > maintenant)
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
    n = (LoginAttempt.query.filter(LoginAttempt.bloque_jusqua > datetime.utcnow())
         .delete(synchronize_session=False))
    db.session.commit()
    return n


# ════════════════════════════════════════════════════════════════
#  2) Journal des connexions
# ════════════════════════════════════════════════════════════════

def journaliser(role, email, resultat):
    """
    Note une tentative de connexion.
    role : 'ecole' | 'prof' | 'admin'      resultat : 'ok' | 'echec' | 'bloque'
    Ne fait jamais échouer la connexion si la base a un souci.
    """
    try:
        db.session.add(ConnexionLog(ip=ip_client(), role=role,
                                    email=(email or '').strip().lower()[:254],
                                    resultat=resultat))
        db.session.commit()
    except Exception:
        db.session.rollback()


def connexions_recentes(limite=60):
    lignes = ConnexionLog.query.order_by(ConnexionLog.id.desc()).limit(limite).all()
    return [{'date': l.date, 'ip': l.ip, 'role': l.role, 'email': l.email,
             'resultat': l.resultat} for l in lignes]


def ips_suspectes(heures=24, seuil=5, limite=20):
    """IP qui cumulent au moins `seuil` échecs / blocages sur les dernières `heures`."""
    depuis = datetime.utcnow() - timedelta(hours=heures)
    lignes = (db.session.query(ConnexionLog.ip,
                               func.count(ConnexionLog.id),
                               func.count(func.distinct(ConnexionLog.email)),
                               func.max(ConnexionLog.date))
              .filter(ConnexionLog.date > depuis, ConnexionLog.resultat != 'ok')
              .group_by(ConnexionLog.ip)
              .having(func.count(ConnexionLog.id) >= seuil)
              .order_by(func.count(ConnexionLog.id).desc())
              .limit(limite).all())
    bannies = {b['ip'] for b in ips_bannies()}
    return [{'ip': ip, 'tentatives': n, 'emails': e, 'derniere': d}
            for ip, n, e, d in lignes if ip not in bannies]


# ════════════════════════════════════════════════════════════════
#  3) Bannissement manuel
# ════════════════════════════════════════════════════════════════

_cache = {'t': 0.0, 'ips': frozenset()}


def _actives():
    maintenant = datetime.utcnow()
    return IpBannie.query.filter(or_(IpBannie.expire_le.is_(None),
                                     IpBannie.expire_le > maintenant))


def ip_est_bannie(ip):
    """Vérification rapide : la liste est relue en base toutes les 30 s (cache par worker)."""
    if time.monotonic() - _cache['t'] > CACHE_BANNIES_SECONDES:
        try:
            _cache['ips'] = frozenset(b.ip for b in _actives().all())
            _cache['t'] = time.monotonic()
        except Exception:
            db.session.rollback()        # base indisponible : on ne bloque personne
            return False
    return ip in _cache['ips']


def bannir_ip(texte, raison='', heures=None):
    """
    Bannit une IP (heures=None -> permanent). Retourne la clé d'IP enregistrée.
    Lève ValueError (message affichable) si l'adresse est invalide ou si c'est la vôtre.
    """
    cle = normaliser_ip(texte)
    if not cle:
        raise ValueError("Adresse IP invalide.")
    if cle == ip_client():
        raise ValueError("Vous ne pouvez pas bannir votre propre adresse IP.")

    expire = datetime.utcnow() + timedelta(hours=heures) if heures else None
    fiche = IpBannie.query.filter_by(ip=cle).first()
    if fiche:
        fiche.raison, fiche.expire_le = (raison or '')[:200], expire
    else:
        db.session.add(IpBannie(ip=cle, raison=(raison or '')[:200], expire_le=expire))
    db.session.commit()
    _cache['t'] = 0.0                    # prise en compte immédiate sur ce worker
    return cle


def debannir_ip(texte):
    """Retire un bannissement. Retourne True si l'IP était bannie."""
    cle = normaliser_ip(texte)
    fiche = IpBannie.query.filter_by(ip=cle).first() if cle else None
    if fiche:
        db.session.delete(fiche)
        db.session.commit()
        _cache['t'] = 0.0
        return True
    return False


def ips_bannies():
    """Bannissements actifs (le plus récent en premier)."""
    maintenant = datetime.utcnow()
    liste = []
    for b in _actives().order_by(IpBannie.cree_le.desc()).all():
        liste.append({'ip': b.ip, 'raison': b.raison, 'depuis': b.cree_le,
                      'permanent': b.expire_le is None,
                      'minutes': 0 if b.expire_le is None else _minutes(b.expire_le, maintenant)})
    return liste


def init_ip_ban(app):
    """À appeler dans create_app(), AVANT init_security : refuse tout le site aux IP bannies."""
    @app.before_request
    def _refuser_ip_bannie():
        if request.path == '/health' or request.endpoint == 'static':
            return None
        ip = ip_client()
        if ip_est_bannie(ip):
            security_log('ip_bannie_refusee', chemin=request.path[:80])
            abort(403)
        return None


# ════════════════════════════════════════════════════════════════
#  Entretien
# ════════════════════════════════════════════════════════════════

def nettoyer():
    """Supprime : fiches de blocage inactives > 24 h, bannissements expirés, journal > 30 jours."""
    maintenant = datetime.utcnow()
    (LoginAttempt.query
     .filter(LoginAttempt.derniere_tentative < maintenant - timedelta(days=1),
             or_(LoginAttempt.bloque_jusqua.is_(None), LoginAttempt.bloque_jusqua <= maintenant))
     .delete(synchronize_session=False))
    (IpBannie.query
     .filter(IpBannie.expire_le.isnot(None), IpBannie.expire_le <= maintenant)
     .delete(synchronize_session=False))
    (ConnexionLog.query
     .filter(ConnexionLog.date < maintenant - CONSERVATION_JOURNAL)
     .delete(synchronize_session=False))
    db.session.commit()